"""The synthetic ledger the harness runs on. Never the owner's real database.

Built relative to today (Europe/Warsaw), through Andvari's own write path
(`ingest.upsert`), so provider, billing mode and the frozen-price rule are the
real ones. Deterministic: a fixed seed, so two builds on the same day are equal.

What it holds (the stories the cases rely on):
- about five months of history on two machines (`lab-host`, `mini-pc`);
- four sources (claude, codex, opencode, antigravity);
- a record day 3 days ago, driven by claude-opus-5-5;
- a new model last week: gpt-6.3-sol, first used 4 days ago;
- a model that went quiet: gemini-3-pro, last used 20 days ago (a filter insight);
- some unpriced rows (gpt-6.2-astra, cost NULL);
- days with no use at all;
- the seeded plans and a Google AI Pro discount active on the day of the test;
- ranked quota pools, reset credits and grants, a peak multiplier, and reset history.
"""

import datetime as dt
import json
import random
import sqlite3

from andvari import activity, db
from andvari.advisor import WEEKDAYS
from andvari.ingest import Row, upsert

HISTORY_DAYS = 150
RECORD_AGO = 3
NEW_MODEL, NEW_MODEL_AGO = "gpt-6.3-sol", 4
QUIET_MODEL, QUIET_AGO = "gemini-3-pro", 20
GOOGLE_MODEL = "gemini-4-neon"

# model -> (source, list price per 1M tokens in USD: input, cache write, cache read, output)
MODELS = {
    "claude-opus-5-5": ("claude", (5, 6.25, 0.5, 25)),
    "claude-sonnet-5-5": ("claude", (3, 3.75, 0.3, 15)),
    "claude-haiku-5": ("claude", (1, 1.25, 0.1, 5)),
    "gpt-6.1-terra": ("codex", (1.25, 0, 0.125, 10)),
    "gpt-6.2-sol": ("codex", (2, 0, 0.2, 16)),
    "gpt-6.2-astra": ("codex", None),  # never priced: NULL cost
    NEW_MODEL: ("codex", (2.5, 0, 0.25, 20)),
    "glm-5.3": ("opencode", (0.6, 0, 0.11, 2.2)),
    QUIET_MODEL: ("opencode", (2, 0, 0.2, 12)),
}


def _active(model: str, ago: int, machine: str) -> bool:
    """Which model runs on which day (ago = days before today)."""
    if machine == "mini-pc":
        return model in ("claude-opus-5-5", "glm-5.3") and ago <= 100
    return {
        "gpt-6.1-terra": 30 <= ago <= HISTORY_DAYS,
        "gpt-6.2-sol": ago <= 60,
        "gpt-6.2-astra": ago <= 25,
        NEW_MODEL: ago <= NEW_MODEL_AGO,
        "glm-5.3": ago <= 90,
        QUIET_MODEL: QUIET_AGO <= ago <= 120,
    }.get(model, True)


def _row(rng: random.Random, day: str, model: str, scale: float) -> Row:
    source, price = MODELS[model]
    cache_read = int(rng.uniform(8e6, 30e6) * scale)
    cache_write = int(cache_read * rng.uniform(0.04, 0.09)) if source == "claude" else 0
    fresh = int(rng.uniform(20e3, 400e3) * scale)
    output = int(rng.uniform(80e3, 400e3) * scale)
    reasoning = int(output * rng.uniform(0.1, 0.4)) if source == "codex" else None
    cost = None
    if price:
        p_in, p_cw, p_cr, p_out = price  # USD per 1M tokens = micro-USD per token
        cost = round(fresh * p_in + cache_write * p_cw + cache_read * p_cr + output * p_out)
    return Row(day, source, model, fresh, cache_write, cache_read, output, reasoning, cost)


def _quota(conn: sqlite3.Connection, today: dt.date) -> None:
    now = dt.datetime.now(dt.UTC)
    entries = [
        ("anthropic", "claude", 300, 9, 270, 2, "claude", "Claude Pro"),
        ("anthropic", "claude", 10080, 94, 4240, 2, "claude", "Claude Pro"),
        ("openai", "codex", 300, 86, -20, 25, "codex", "ChatGPT Plus"),
        ("openai", "codex", 10080, 94, 1990, 25, "codex", "ChatGPT Plus"),
        ("google", "gemini", 300, 0.10, 269, 183, "antigravity", "Google AI Pro"),
        ("google", "gemini", 10080, 0.03, 7900, 183, "antigravity", "Google AI Pro"),
        ("google", "3p", 300, 100, 139, 3, "antigravity", "Google AI Pro"),
        ("opencode-go", "go", 300, 5, 230, 1, "opencode", "OpenCode Go"),
        ("opencode-go", "go", 10080, 87, 1900, 1, "opencode", "OpenCode Go"),
        ("opencode-go", "go", 43200, 13, 25000, 1, "opencode", "OpenCode Go"),
    ]

    def at(minutes: int) -> str:
        return (now + dt.timedelta(minutes=minutes)).isoformat(timespec="microseconds").replace("+00:00", "Z")

    windows = [
        dict(provider=provider, pool=pool, window_min=window, used_pct=used, resets_at=at(reset),
             observed_at=at(-age), source=source, plan_label=plan)
        for provider, pool, window, used, reset, age, source, plan in entries
    ]
    windows[1]["status"] = "rate-limited"
    weekly = windows[1]
    eight_days = 8 * 1440
    history = [
        dict(weekly, used_pct=80, resets_at=at(-eight_days - 5), observed_at=at(-eight_days - 15), status=None),
        dict(weekly, used_pct=0, resets_at=at(-eight_days + 10075), observed_at=at(-eight_days), status=None),
        dict(weekly, used_pct=86, observed_at=at(-60), status=None),
        dict(weekly, used_pct=43, observed_at=at(-40), status=None),
        dict(provider="opencode-go", pool="go", window_min=300, used_pct=70,
             resets_at=at(-50), observed_at=at(-70), source="opencode",
             plan_label="OpenCode Go", status=None),
        dict(provider="opencode-go", pool="go", window_min=300, used_pct=4,
             resets_at=at(230), observed_at=at(-20), source="opencode",
             plan_label="OpenCode Go", status=None),
    ]
    credits = [dict(provider="openai", pool="codex", available=1, applicable=0,
                    observed_at=at(-1), source="codex")]
    grant = dict(grant_id="synthetic-codex", provider="openai", pool="codex", kind="full",
                 model=None, title="Full reset (Weekly + 5 hr)", status="available",
                 granted_at=at(-1440), expires_at=at(15 * 1440 + 365), expires_precision="datetime",
                 redeemed_at=None)
    db.upsert_quota(conn, "lab-host", "owner", history + windows, credits,
                    grants=[grant], grants_observed_at=at(0))

    active_days = [WEEKDAYS[now.weekday()], WEEKDAYS[(now.weekday() + 1) % 7]]
    rules = [{"factor": 2, "when": {"utc_days": {"in": active_days}}}]
    with conn:
        db.save_grant(conn, {**grant, "grant_id": "synthetic-claude", "provider": "anthropic",
                            "pool": "claude", "kind": "weekly", "title": "Weekly reset",
                            "expires_at": (today + dt.timedelta(days=12)).isoformat(),
                            "expires_precision": "date", "machine": "lab-host", "person": "owner",
                            "source": "manual", "observed_at": at(0)})
        conn.execute("""
            INSERT INTO model_catalog
                (provider, model, name, training, input_price_usd_micros, output_price_usd_micros,
                 multipliers_json, first_seen, last_seen)
            VALUES ('opencode-go', 'deepseek-v4.1-flash', 'DeepSeek V4.1 Flash', 0, 100000, 200000,
                    ?, ?, ?)
        """, (json.dumps(rules), at(0), at(0)))


def build(path: str, today: dt.date, empty: bool = False) -> dict:
    """Write the synthetic ledger to `path` and say what it holds."""
    conn = db.connect(path)
    if not empty:
        rng = random.Random(4195)
        for machine in ("lab-host", "mini-pc"):
            rows = []
            for ago in range(HISTORY_DAYS, -1, -1):
                day = today - dt.timedelta(days=ago)
                if ago > 1 and rng.random() < 0.12:  # a day off
                    continue
                trend = 0.4 + 0.6 * (HISTORY_DAYS - ago) / HISTORY_DAYS
                weekend = 0.5 if day.weekday() >= 5 else 1.0
                for model in MODELS:
                    if not _active(model, ago, machine):
                        continue
                    scale = trend * weekend * (0.35 if machine == "mini-pc" else 1.0)
                    if model == "claude-haiku-5":
                        scale *= 0.3
                    if model == "claude-opus-5-5" and ago == RECORD_AGO and machine == "lab-host":
                        scale *= 7  # the record day
                    rows.append(_row(rng, day.isoformat(), model, scale))
            upsert(conn, rows, today, machine, "owner")
        day = today.isoformat()
        upsert(conn, [
            Row(day, "opencode", GOOGLE_MODEL, 1000, 0, 10000, 500, None, 10_000_000),
            Row(day, "antigravity", GOOGLE_MODEL, 500, 0, 2000, 100, None, 2_000_000),
        ], today, "lab-host", "owner")
        # Keep the discount active for tests before or after the real promotion.
        conn.execute(
            "INSERT OR REPLACE INTO plan"
            " (provider, name, fee_usd_micros, valid_from, note, paid_usd_micros)"
            " VALUES ('google', 'Google AI Pro', 19990000, ?, 'Synthetic discount', 9764000)",
            (day,))
        # Keep one active credit pool relative to today regardless of calendar date.
        # Reuse the seeded row's key: db.connect() runs INSERT OR IGNORE on every request,
        # so a different started_on would add a second pool next to this one.
        seeded = conn.execute(
            "SELECT provider, name, started_on FROM credit_pool"
            " WHERE provider = 'google' AND name = 'Google Cloud Free Trial'").fetchone()
        provider, name, started_on = (
            tuple(seeded) if seeded
            else ("google", "Google Cloud Free Trial", (today - dt.timedelta(days=5)).isoformat()))
        conn.execute("DELETE FROM credit_pool")
        conn.execute(
            "INSERT INTO credit_pool"
            " (provider, name, total_usd_micros, adjustment_usd_micros,"
            "  started_on, expires_on, pln_per_usd_micros, note)"
            " VALUES (?, ?, 300000000, 0, ?, ?, 4096600, 'Synthetic free trial')",
            (provider, name, started_on, (today + dt.timedelta(days=85)).isoformat()))
        conn.commit()
        _quota(conn, today)
        _activity(conn, today)
    summary = _summary(conn, today)
    conn.close()
    return summary


def _activity(conn: sqlite3.Connection, today: dt.date) -> None:
    days = []
    tools = []
    for ago in (0, 1, 3, 7, 14):
        d = (today - dt.timedelta(days=ago)).isoformat()
        days.append(activity.ActivityDay(d, "claude", 2, 3, 18, 120, 65, 2))
        days.append(activity.ActivityDay(d, "codex", 1, 1, 8, 45, 30, 1))
        tools.append(activity.ActivityTool(d, "claude", "bash", 40, 2))
        tools.append(activity.ActivityTool(d, "claude", "read", 25, 0))
        tools.append(activity.ActivityTool(d, "codex", "shell", 30, 1))
    activity.upsert(conn, days, tools, "lab-host", "owner")


def _summary(conn: sqlite3.Connection, today: dt.date) -> dict:
    one = conn.execute("SELECT COUNT(*), MIN(day), MAX(day) FROM usage_daily").fetchone()
    return {"rows": one[0], "first_day": one[1], "last_day": one[2], "today": today.isoformat(),
            "record_day": (today - dt.timedelta(days=RECORD_AGO)).isoformat(),
            "new_model": NEW_MODEL, "quiet_model": QUIET_MODEL,
            "plans": conn.execute("SELECT COUNT(*) FROM plan").fetchone()[0]}
