"""Read daily usage from ccusage and upsert it into usage_daily.

ccusage (https://github.com/ryoppippi/ccusage, MIT) reads the Claude Code,
Codex, OpenCode and Antigravity logs.
"""

import datetime as dt
import json
import os
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .mapping import billing_mode_for, provider_for

SOURCES = ("claude", "codex", "opencode", "antigravity")
OPTIONAL_DIRS = {
    "antigravity": ("ANTIGRAVITY_DATA_DIR", "~/.gemini/antigravity-cli/conversations"),
}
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
        if "modelBreakdowns" in entry:  # claude, opencode, antigravity
            for m in entry["modelBreakdowns"]:
                cost = None if m.get("missingPricing") else m.get("cost")
                reasoning = None if source == "antigravity" else m.get("reasoningOutputTokens")
                rows.append(Row(
                    day, source, m["modelName"],
                    m.get("inputTokens", 0), m.get("cacheCreationTokens", 0),
                    m.get("cacheReadTokens", 0), m.get("outputTokens", 0),
                    reasoning, _micros(cost),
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
    """Run ccusage for one source. Use `env` to override the log paths."""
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


@dataclass
class SourceRun:
    since: str | None
    stats: Stats | None = None
    error: str | None = None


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
        provider = provider_for(r.model, r.source)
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


def ingest(conn: sqlite3.Connection, since: str | None = None, today: dt.date | None = None,
           machine_: str | None = None, person_: str | None = None,
           env: dict[str, str] | None = None, *, backfill: bool = False) -> dict[str, SourceRun]:
    """Read all history on the first import of each source unless `since` is set."""
    today = today or dt.date.today()
    machine_, person_ = machine_ or machine(), person_ or person()
    env = env or {}
    result = {}
    for source in SOURCES:  # in sequence: a full ccusage run can be slow
        optional = OPTIONAL_DIRS.get(source)
        cutoff = since
        if cutoff is None and not backfill:
            have = conn.execute(
                "SELECT 1 FROM usage_daily WHERE machine=? AND person=? AND source=? LIMIT 1",
                (machine_, person_, source)).fetchone()
            if have:
                cutoff = (today - dt.timedelta(days=3)).isoformat()
        try:
            source_env = env
            if optional:
                var, default = optional
                folder = Path(env.get(var, os.environ.get(var) or default)).expanduser()
                if not folder.is_dir():
                    continue
                source_env = {**env, var: str(folder)}
            rows = parse(source, run_ccusage(source, cutoff, source_env))
        except Exception as e:  # isolate a failed reader, not a failed database write
            if not optional:
                raise
            result[source] = SourceRun(cutoff, error=(str(e) or type(e).__name__)[:500])
            continue
        result[source] = SourceRun(cutoff, stats=upsert(conn, rows, today, machine_, person_))
    return result
