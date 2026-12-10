"""Track changes to the public OpenCode Go model catalog."""

import datetime as dt
import http.client
import json
import sqlite3
import urllib.request
from decimal import Decimal, DecimalException, ROUND_HALF_UP

PROVIDER = "opencode-go"
CATALOG_URL = "https://opencode.ai/inference/go/v1/models"
REFRESH_INTERVAL = dt.timedelta(days=1)
STARTUP_MAX_AGE = dt.timedelta(hours=20)
CATALOG_TIMEOUT_S = 15
MICROS_PER_USD = 1_000_000
LIMIT_FIELD = "monthly_usage_usd_micros"
PRICE_FIELDS = ("input_price_usd_micros", "output_price_usd_micros", "multipliers_json")


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _micros(value) -> int:
    if type(value) not in (int, float):
        raise ValueError("Invalid catalog price or limit.")
    amount = Decimal(str(value)) * MICROS_PER_USD
    if not amount.is_finite() or not 0 <= amount <= 2**63 - 1:
        raise ValueError("Invalid catalog price or limit.")
    return int(amount.to_integral_value(rounding=ROUND_HALF_UP))


def _parse(payload: dict) -> dict[str, dict]:
    models = payload["data"]
    if not isinstance(models, list):
        raise ValueError("Invalid model catalog.")
    rows = {}
    for model in models:
        ident, name, release = model["id"], model["name"], model.get("release_date")
        go, cost = model["go"], model["cost"]
        monthly, training = go["monthly_usage"], go["training"]
        multipliers = cost.get("multipliers", [])
        if (not isinstance(ident, str) or not ident or ident in rows
                or not isinstance(name, str) or not name
                or (release is not None and not isinstance(release, str))
                or type(training) is not bool or not isinstance(multipliers, list)):
            raise ValueError("Invalid catalog model.")
        if any(not isinstance(rule, dict) or not isinstance(rule.get("when"), dict)
               or type(rule.get("factor")) not in (int, float) or rule["factor"] <= 0
               for rule in multipliers):
            raise ValueError("Invalid catalog multiplier.")
        rows[ident] = {
            "model": ident, "name": name, "release_date": release, "training": int(training),
            LIMIT_FIELD: None if monthly is None else _micros(monthly["go"]),
            "input_price_usd_micros": _micros(cost["text"]["input"]["price"]),
            "output_price_usd_micros": _micros(cost["text"]["output"]["price"]),
            "multipliers_json": _json(multipliers),
        }
    return rows


def _due(conn: sqlite3.Connection, now: dt.datetime, interval: dt.timedelta) -> bool:
    last = conn.execute("SELECT fetched_at FROM model_catalog_fetch WHERE provider = ?",
                        (PROVIDER,)).fetchone()
    return last is None or now - dt.datetime.fromisoformat(last[0]) >= interval


def refresh(conn: sqlite3.Connection, now: dt.datetime, *, startup: bool = False) -> bool:
    """Fetch and store one complete snapshot if the interval elapsed."""
    interval = STARTUP_MAX_AGE if startup else REFRESH_INTERVAL
    if not _due(conn, now, interval):
        return False
    try:
        request = urllib.request.Request(CATALOG_URL, headers={
            "Accept": "application/json", "User-Agent": "Andvari",
        })
        with urllib.request.urlopen(request, timeout=CATALOG_TIMEOUT_S) as response:
            models = _parse(json.load(response))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError,
            DecimalException, http.client.HTTPException):
        return False

    seen = now.astimezone(dt.UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if not _due(conn, now, interval):
            return False
        baseline = conn.execute("SELECT 1 FROM model_catalog_fetch WHERE provider = ?",
                                (PROVIDER,)).fetchone() is None
        previous = {row["model"]: dict(row) for row in conn.execute(
            "SELECT * FROM model_catalog WHERE provider = ? AND removed_at IS NULL", (PROVIDER,))}
        changes = []
        for ident, model in models.items():
            old = previous.pop(ident, None)
            if old is None:
                if not baseline:
                    changes.append((seen, ident, "added", None, _json(model)))
                continue
            if old[LIMIT_FIELD] != model[LIMIT_FIELD]:
                changes.append((seen, ident, "limit_changed", _json(old[LIMIT_FIELD]),
                                _json(model[LIMIT_FIELD])))
            before, after = ({field: row[field] for field in PRICE_FIELDS} for row in (old, model))
            if before != after:
                changes.append((seen, ident, "price_changed", _json(before), _json(after)))
        for ident, old in previous.items():
            changes.append((seen, ident, "removed", _json({"name": old["name"]}), None))
        conn.executemany("UPDATE model_catalog SET removed_at = ? WHERE provider = ? AND model = ?",
                         ((seen, PROVIDER, ident) for ident in previous))
        conn.executemany("""
            INSERT INTO model_catalog
                (provider, model, name, release_date, monthly_usage_usd_micros, training,
                 input_price_usd_micros, output_price_usd_micros, multipliers_json, first_seen, last_seen)
            VALUES (:provider, :model, :name, :release_date, :monthly_usage_usd_micros, :training,
                    :input_price_usd_micros, :output_price_usd_micros, :multipliers_json, :seen, :seen)
            ON CONFLICT (provider, model) DO UPDATE SET
                name = excluded.name, release_date = excluded.release_date,
                monthly_usage_usd_micros = excluded.monthly_usage_usd_micros,
                training = excluded.training, input_price_usd_micros = excluded.input_price_usd_micros,
                output_price_usd_micros = excluded.output_price_usd_micros,
                multipliers_json = excluded.multipliers_json, last_seen = excluded.last_seen, removed_at = NULL
        """, ({**model, "provider": PROVIDER, "seen": seen} for model in models.values()))
        conn.executemany("INSERT INTO model_catalog_change (seen_at, model, kind, before, after)"
                         " VALUES (?, ?, ?, ?, ?)", changes)
        conn.execute("""
            INSERT INTO model_catalog_fetch (provider, fetched_at) VALUES (?, ?)
            ON CONFLICT (provider) DO UPDATE SET fetched_at = excluded.fetched_at
        """, (PROVIDER, seen))
    return True
