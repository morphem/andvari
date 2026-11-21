"""Read daily usage from ccusage and upsert it into usage_daily.

ccusage (https://github.com/ryoppippi/ccusage, MIT) reads the Claude Code,
Codex and OpenCode logs. Andvari does not parse those logs itself.
"""

import datetime as dt
import json
import os
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass

from .mapping import billing_mode_for, provider_for

SOURCES = ("claude", "codex", "opencode")
TIMEZONE = "Europe/Warsaw"
TOKEN_FIELDS = ("input", "cache_write", "cache_read", "output", "reasoning")


def machine() -> str:
    return os.environ.get("ANDVARI_MACHINE", "lab-host")


def person() -> str:
    return os.environ.get("ANDVARI_PERSON", "krzysztof")


@dataclass
class Row:
    day: str
    source: str
    model: str
    input: int
    cache_write: int
    cache_read: int
    output: int
    reasoning: int | None
    cost_usd_micros: int | None


def _micros(usd: float | None) -> int | None:
    return None if usd is None else round(usd * 1_000_000)


def _day(entry: dict) -> str:
    return entry.get("date") or entry["period"]


def parse(source: str, data: dict) -> list[Row]:
    """Turn one `ccusage <source> daily --json` document into rows."""
    rows: list[Row] = []
    for entry in data.get("daily", []):
        day = _day(entry)
        if "modelBreakdowns" in entry:  # claude, opencode
            for m in entry["modelBreakdowns"]:
                rows.append(Row(
                    day, source, m["modelName"],
                    m.get("inputTokens", 0), m.get("cacheCreationTokens", 0),
                    m.get("cacheReadTokens", 0), m.get("outputTokens", 0),
                    m.get("reasoningOutputTokens"), _micros(m.get("cost")),
                ))
        else:  # codex: per-model tokens, one cost for the whole day
            models = entry.get("models", {})
            priced = {k: v for k, v in models.items() if not v.get("missingPricing")}
            priced_total = sum(v.get("totalTokens", 0) for v in priced.values())
            day_cost = entry.get("costUSD") or 0.0
            for name, m in models.items():
                cost = None
                if name in priced:
                    # Exact when one model is priced; otherwise split by tokens.
                    share = m.get("totalTokens", 0) / priced_total if priced_total else 0
                    cost = day_cost * share if len(priced) > 1 else day_cost
                rows.append(Row(
                    day, source, name,
                    m.get("inputTokens", 0), m.get("cacheCreationTokens", 0),
                    m.get("cacheReadTokens", 0), m.get("outputTokens", 0),
                    m.get("reasoningOutputTokens"), _micros(cost),
                ))
    return rows


def run_ccusage(source: str, since: str | None, env: dict[str, str] | None = None) -> dict:
    """Run ccusage for one source. `env` adds variables that point ccusage at other
    log folders (CLAUDE_CONFIG_DIR, CODEX_HOME, OPENCODE_DATA_DIR)."""
    exe = shutil.which("ccusage") or os.path.expanduser("~/.local/bin/ccusage")
    # Online pricing: the cached (--offline) list lacks new models (gpt-6.2-*, 2026-11-21).
    cmd = [exe, source, "daily", "--json", "-z", TIMEZONE]
    if since:
        cmd += ["--since", since]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=600,
                         env={**os.environ, **(env or {})})
    return json.loads(out.stdout)


@dataclass
class Stats:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    frozen: int = 0  # past rows kept because tokens did not change


def upsert(conn: sqlite3.Connection, rows: list[Row], today: dt.date,
           machine_: str, person_: str) -> Stats:
    """Insert or update rows.

    Frozen-price rule: a stored row for a day before yesterday keeps its cost
    and priced_at unless its tokens changed. Rows for today and yesterday are
    always refreshed. A stored row with no cost (NULL) is never frozen.
    """
    stats = Stats()
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    priced_at = today.isoformat()
    refresh_from = (today - dt.timedelta(days=1)).isoformat()
    for r in rows:
        key = (r.day, machine_, person_, r.source, r.model)
        old = conn.execute(
            "SELECT * FROM usage_daily WHERE day=? AND machine=? AND person=?"
            " AND source=? AND model=?", key).fetchone()
        provider = provider_for(r.model)
        values = dict(
            day=r.day, machine=machine_, person=person_, source=r.source,
            provider=provider, model=r.model,
            billing_mode=billing_mode_for(r.source, provider),
            input=r.input, cache_write=r.cache_write, cache_read=r.cache_read,
            output=r.output, reasoning=r.reasoning,
            cost_usd_micros=r.cost_usd_micros, priced_at=priced_at, ingested_at=now,
        )
        if old is None:
            cols = ", ".join(values)
            marks = ", ".join("?" for _ in values)
            conn.execute(f"INSERT INTO usage_daily ({cols}) VALUES ({marks})",
                         list(values.values()))
            stats.inserted += 1
            continue
        same_tokens = all(old[f] == values[f] for f in TOKEN_FIELDS)
        # A row with no price is never frozen: a later price list may fill it.
        if r.day < refresh_from and same_tokens and old["cost_usd_micros"] is not None:
            stats.frozen += 1
            continue
        same_all = same_tokens and all(
            old[f] == values[f] for f in ("provider", "billing_mode", "cost_usd_micros"))
        if same_all:
            stats.unchanged += 1
            continue
        sets = ", ".join(f"{k}=?" for k in values)
        conn.execute(
            f"UPDATE usage_daily SET {sets} WHERE day=? AND machine=? AND person=?"
            " AND source=? AND model=?", [*values.values(), *key])
        stats.updated += 1
    conn.commit()
    return stats


def ingest(conn: sqlite3.Connection, since: str | None, today: dt.date | None = None,
           machine_: str | None = None, person_: str | None = None,
           env: dict[str, str] | None = None) -> dict[str, Stats]:
    today = today or dt.date.today()
    result = {}
    for source in SOURCES:  # in sequence: a full ccusage run can be slow
        rows = parse(source, run_ccusage(source, since, env))
        result[source] = upsert(conn, rows, today, machine_ or machine(), person_ or person())
    return result
