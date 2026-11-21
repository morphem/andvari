"""SQLite schema and connection."""

import os
import sqlite3
from pathlib import Path

DEFAULT_DB = Path.home() / ".local/share/andvari/andvari.sqlite"

SCHEMA = """
-- One row per local day (Europe/Warsaw), machine, person, source and model.
-- Token kinds stay apart: their prices differ by about 10x.
-- reasoning: Codex only; it is a part of output, not added to it. NULL = not reported.
-- cost_usd_micros: ccusage's value at API list price, in micro-dollars.
--   NULL = ccusage has no price for the model.
-- priced_at: the day the cost was computed (ccusage's price list of that day).
-- source: claude, codex, opencode from ccusage; other names (huginn, brokkr, ...)
--   come through POST /api/ingest. The app checks the name (SOURCE_RE).
CREATE TABLE IF NOT EXISTS usage_daily (
    day             TEXT    NOT NULL,
    machine         TEXT    NOT NULL,
    person          TEXT    NOT NULL,
    source          TEXT    NOT NULL,
    provider        TEXT    NOT NULL,
    model           TEXT    NOT NULL,
    billing_mode    TEXT    NOT NULL,
    input           INTEGER NOT NULL,
    cache_write     INTEGER NOT NULL,
    cache_read      INTEGER NOT NULL,
    output          INTEGER NOT NULL,
    reasoning       INTEGER,
    cost_usd_micros INTEGER,
    priced_at       TEXT    NOT NULL,
    ingested_at     TEXT    NOT NULL,
    PRIMARY KEY (day, machine, person, source, model)
);

-- Future override of ccusage's prices: per 1M tokens, integer micro-dollars.
-- Empty in step 1. The price valid on a day is the row with the latest
-- valid_from <= day.
CREATE TABLE IF NOT EXISTS price (
    provider          TEXT    NOT NULL,
    model             TEXT    NOT NULL,
    valid_from        TEXT    NOT NULL,
    input_micros      INTEGER NOT NULL,
    cache_write_micros INTEGER NOT NULL,
    cache_read_micros INTEGER NOT NULL,
    output_micros     INTEGER NOT NULL,
    PRIMARY KEY (provider, model, valid_from)
);

-- Subscription plans: monthly fee in micro-dollars, valid from a day.
CREATE TABLE IF NOT EXISTS plan (
    provider        TEXT    NOT NULL,
    name            TEXT    NOT NULL,
    fee_usd_micros  INTEGER NOT NULL,
    valid_from      TEXT    NOT NULL,
    note            TEXT,
    PRIMARY KEY (provider, name, valid_from)
);
"""

# Owner's plans, 2026-11-21. The ChatGPT Plus fee is not confirmed ("chyba").
PLAN_SEED = [
    ("openai", "ChatGPT Plus", 20_000_000, "2026-11-01", "covers Codex; fee not confirmed"),
    ("anthropic", "Claude Pro", 20_000_000, "2026-11-01", "covers Claude Code"),
    ("opencode-go", "OpenCode Go", 10_000_000, "2026-11-01", "covers opencode-go models (glm-*)"),
]


def db_path() -> Path:
    return Path(os.environ.get("ANDVARI_DB") or DEFAULT_DB)


def _drop_source_check(conn: sqlite3.Connection) -> None:
    """Step 1 limited source to the three ccusage sources. The ingest API takes
    other sources, so rebuild the table once without that CHECK."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='usage_daily'").fetchone()
    if not row or "CHECK (source IN" not in row[0]:
        return
    conn.executescript("""
        BEGIN;
        ALTER TABLE usage_daily RENAME TO usage_daily_old;
        """ + SCHEMA.split("-- Future override")[0] + """
        INSERT INTO usage_daily SELECT * FROM usage_daily_old;
        DROP TABLE usage_daily_old;
        COMMIT;
    """)


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(path) if path else db_path()
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL")  # the server reads while the scheduler writes
    _drop_source_check(conn)
    conn.executescript(SCHEMA)
    conn.executemany("INSERT OR IGNORE INTO plan VALUES (?, ?, ?, ?, ?)", PLAN_SEED)
    conn.commit()
    return conn
