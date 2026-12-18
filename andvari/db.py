"""SQLite schema and connection."""

import datetime as dt
import os
import sqlite3
from collections.abc import Iterable
from decimal import Decimal
from pathlib import Path

DEFAULT_DB = Path.home() / ".local/share/andvari/andvari.sqlite"
QUOTA_RESET_DROP_PCT = 10
QUOTA_RESET_JITTER_S = 60
QUOTA_CREDIT_MATCH = dt.timedelta(minutes=5)

SCHEMA = """
-- One row per local day (Europe/Warsaw), machine, person, source and model.
-- Token kinds stay apart: their prices differ by about 10x.
-- reasoning: Codex only; it is a part of output, not added to it. NULL = not reported.
-- cost_usd_micros: ccusage's value at API list price, in micro-dollars.
--   NULL = ccusage has no price for the model.
-- priced_at: the day the cost was computed (ccusage's price list of that day).
-- source: claude, codex, opencode, antigravity from ccusage. Other names (huginn, brokkr, ...)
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

-- Subscription plans: monthly list and optional paid fees in micro-dollars.
CREATE TABLE IF NOT EXISTS plan (
    provider        TEXT    NOT NULL,
    name            TEXT    NOT NULL,
    fee_usd_micros  INTEGER NOT NULL,
    valid_from      TEXT    NOT NULL,
    note            TEXT,
    paid_usd_micros INTEGER,
    PRIMARY KEY (provider, name, valid_from)
);

-- Latest quota observation per machine, person, provider, pool and window length.
CREATE TABLE IF NOT EXISTS quota_window (
    machine    TEXT    NOT NULL,
    person     TEXT    NOT NULL,
    provider   TEXT    NOT NULL,
    pool       TEXT    NOT NULL,
    window_min INTEGER NOT NULL,
    used_pct   REAL    NOT NULL,
    resets_at  TEXT,
    observed_at TEXT   NOT NULL,
    source     TEXT    NOT NULL,
    plan_label TEXT,
    status     TEXT CHECK (status IN ('ok', 'rate-limited')),
    PRIMARY KEY (machine, person, provider, pool, window_min)
);

CREATE TABLE IF NOT EXISTS quota_observation (
    machine     TEXT    NOT NULL,
    person      TEXT    NOT NULL,
    provider    TEXT    NOT NULL,
    pool        TEXT    NOT NULL,
    window_min  INTEGER NOT NULL,
    used_pct    REAL    NOT NULL,
    resets_at   TEXT,
    observed_at TEXT    NOT NULL,
    source      TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS quota_observation_window
    ON quota_observation (machine, person, provider, pool, window_min);

CREATE TABLE IF NOT EXISTS quota_reset (
    machine     TEXT    NOT NULL,
    person      TEXT    NOT NULL,
    provider    TEXT    NOT NULL,
    pool        TEXT    NOT NULL,
    window_min  INTEGER NOT NULL,
    detected_at TEXT    NOT NULL,
    before_pct  REAL    NOT NULL,
    after_pct   REAL    NOT NULL,
    kind        TEXT    NOT NULL CHECK (kind IN ('manual', 'natural')),
    credit_used INTEGER NOT NULL DEFAULT 0 CHECK (credit_used IN (0, 1))
);
CREATE INDEX IF NOT EXISTS quota_reset_detected_at ON quota_reset (detected_at);

CREATE TABLE IF NOT EXISTS quota_credit (
    machine     TEXT    NOT NULL,
    person      TEXT    NOT NULL,
    provider    TEXT    NOT NULL,
    pool        TEXT    NOT NULL,
    available   INTEGER NOT NULL,
    applicable  INTEGER NOT NULL,
    observed_at TEXT    NOT NULL,
    source      TEXT    NOT NULL,
    PRIMARY KEY (machine, person, provider, pool)
);

CREATE TABLE IF NOT EXISTS reset_grant (
    machine           TEXT NOT NULL,
    person            TEXT NOT NULL,
    provider          TEXT NOT NULL,
    pool              TEXT NOT NULL,
    grant_id          TEXT NOT NULL,
    kind              TEXT NOT NULL CHECK (kind IN ('full', 'weekly', '5h')),
    model             TEXT,
    title             TEXT NOT NULL,
    status            TEXT NOT NULL,
    granted_at        TEXT,
    expires_at        TEXT NOT NULL,
    expires_precision TEXT NOT NULL CHECK (expires_precision IN ('datetime', 'date')),
    redeemed_at       TEXT,
    source            TEXT NOT NULL CHECK (source IN ('api', 'manual')),
    observed_at       TEXT NOT NULL,
    PRIMARY KEY (machine, person, provider, grant_id)
);

-- A successful Codex list can be empty, so keep its time independently of its rows.
CREATE TABLE IF NOT EXISTS codex_grant_snapshot (
    machine     TEXT NOT NULL,
    person      TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    PRIMARY KEY (machine, person)
);

CREATE TABLE IF NOT EXISTS quota_signal (
    machine    TEXT NOT NULL,
    person     TEXT NOT NULL,
    provider   TEXT NOT NULL,
    name       TEXT NOT NULL,
    value_json TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL,
    PRIMARY KEY (machine, person, provider, name)
);

CREATE TABLE IF NOT EXISTS model_catalog (
    provider                   TEXT    NOT NULL,
    model                      TEXT    NOT NULL,
    name                       TEXT    NOT NULL,
    release_date               TEXT,
    monthly_usage_usd_micros   INTEGER,
    training                   INTEGER NOT NULL,
    input_price_usd_micros     INTEGER NOT NULL,
    output_price_usd_micros    INTEGER NOT NULL,
    multipliers_json           TEXT    NOT NULL,
    first_seen                 TEXT    NOT NULL,
    last_seen                  TEXT    NOT NULL,
    removed_at                 TEXT,
    PRIMARY KEY (provider, model)
);

CREATE TABLE IF NOT EXISTS model_catalog_fetch (
    provider   TEXT PRIMARY KEY,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_catalog_change (
    seen_at TEXT NOT NULL,
    model   TEXT NOT NULL,
    kind    TEXT NOT NULL CHECK (kind IN ('added', 'removed', 'limit_changed', 'price_changed')),
    before  TEXT,
    after   TEXT
);
CREATE INDEX IF NOT EXISTS model_catalog_change_seen_at ON model_catalog_change (seen_at);

-- Credit pools (for example Google Cloud Free Trial): amounts in integer micro-dollars.
-- adjustment_usd_micros shifts spent credit for spend outside usage_daily (positive = more spent).
CREATE TABLE IF NOT EXISTS credit_pool (
    provider              TEXT    NOT NULL,
    name                  TEXT    NOT NULL,
    total_usd_micros      INTEGER NOT NULL,
    adjustment_usd_micros INTEGER NOT NULL DEFAULT 0,
    started_on            TEXT    NOT NULL,
    expires_on            TEXT    NOT NULL,
    pln_per_usd_micros    INTEGER,
    note                  TEXT,
    PRIMARY KEY (provider, name, started_on)
);

-- Daily activity metrics (sessions, prompts, agent steps, tool calls) per space and source.
-- No prompt text is stored. Tokens and cost stay in usage_daily (ccusage).
CREATE TABLE IF NOT EXISTS activity_daily (
    day           TEXT    NOT NULL,
    machine       TEXT    NOT NULL,
    person        TEXT    NOT NULL,
    source        TEXT    NOT NULL,
    sessions_main INTEGER NOT NULL DEFAULT 0,
    sessions_sub  INTEGER NOT NULL DEFAULT 0,
    prompts       INTEGER NOT NULL DEFAULT 0,
    steps         INTEGER NOT NULL DEFAULT 0,
    tool_calls    INTEGER NOT NULL DEFAULT 0,
    tool_errors   INTEGER NOT NULL DEFAULT 0,
    ingested_at   TEXT    NOT NULL,
    PRIMARY KEY (day, machine, person, source)
);

-- Daily tool call counts per space, source and normalized tool name.
CREATE TABLE IF NOT EXISTS activity_tool (
    day         TEXT    NOT NULL,
    machine     TEXT    NOT NULL,
    person      TEXT    NOT NULL,
    source      TEXT    NOT NULL,
    tool        TEXT    NOT NULL,
    calls       INTEGER NOT NULL DEFAULT 0,
    errors      INTEGER NOT NULL DEFAULT 0,
    ingested_at TEXT    NOT NULL,
    PRIMARY KEY (day, machine, person, source, tool)
);
"""

# The owner did not confirm the ChatGPT Plus fee.
PLAN_SEED = [
    ("openai", "ChatGPT Plus", 20_000_000, "2026-11-01", "covers Codex", None),
    ("anthropic", "Claude Pro", 20_000_000, "2026-11-01", "covers Claude Code", None),
    ("opencode-go", "OpenCode Go", 10_000_000, "2026-11-01", "covers opencode-go models (glm-*)", None),
    ("google", "Google AI Pro", 19_990_000, "2026-11-25",
     "covers Antigravity; annual promo price until renewal",
     9_764_000),
    ("google", "Google AI Pro", 19_990_000, "2027-11-25",
     "covers Antigravity; standard renewal rate", None),
]

CREDIT_SEED = [
    ("google", "Google Cloud Free Trial", 300_000_000, 0,
     "2026-11-20", "2027-02-18", 4_096_600,
     "Vertex AI free trial (300 USD / 90 days; NBP 4.0966)"),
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


def _add_paid_plan_fee(conn: sqlite3.Connection) -> None:
    query = "SELECT 1 FROM pragma_table_info('plan') WHERE name='paid_usd_micros'"
    if conn.execute(query).fetchone():
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute(query).fetchone():
            conn.execute("ALTER TABLE plan ADD COLUMN paid_usd_micros INTEGER")


def _add_quota_status(conn: sqlite3.Connection) -> None:
    query = "SELECT 1 FROM pragma_table_info('quota_window') WHERE name='status'"
    if conn.execute(query).fetchone():
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute(query).fetchone():
            conn.execute("ALTER TABLE quota_window ADD COLUMN status TEXT"
                         " CHECK (status IN ('ok', 'rate-limited'))")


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
    _add_paid_plan_fee(conn)
    _add_quota_status(conn)
    conn.executemany(
        "INSERT OR IGNORE INTO plan"
        " (provider, name, fee_usd_micros, valid_from, note, paid_usd_micros)"
        " VALUES (?, ?, ?, ?, ?, ?)", PLAN_SEED)
    conn.executemany(
        "INSERT OR IGNORE INTO credit_pool"
        " (provider, name, total_usd_micros, adjustment_usd_micros,"
        "  started_on, expires_on, pln_per_usd_micros, note)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", CREDIT_SEED)
    conn.execute(
        "UPDATE plan SET note = 'covers Codex'"
        " WHERE provider = 'openai' AND name = 'ChatGPT Plus' AND valid_from = '2026-11-01'"
        " AND note = 'covers Codex; fee not confirmed'")
    conn.commit()
    return conn


def _same_reset(before: str | None, after: str | None) -> bool:
    if before == after:
        return True
    if before is None or after is None:
        return False
    seconds = (dt.datetime.fromisoformat(after) - dt.datetime.fromisoformat(before)).total_seconds()
    return abs(seconds) < QUOTA_RESET_JITTER_S


def _append_quota_observation(conn: sqlite3.Connection, row: dict) -> None:
    previous = conn.execute("""
        SELECT used_pct, resets_at FROM quota_observation
        WHERE machine = :machine AND person = :person AND provider = :provider
          AND pool = :pool AND window_min = :window_min
        ORDER BY rowid DESC LIMIT 1
    """, row).fetchone()
    if previous and previous["used_pct"] == row["used_pct"] and _same_reset(
            previous["resets_at"], row["resets_at"]):
        return
    conn.execute("""
        INSERT INTO quota_observation
            (machine, person, provider, pool, window_min, used_pct, resets_at, observed_at, source)
        VALUES (:machine, :person, :provider, :pool, :window_min, :used_pct, :resets_at,
                :observed_at, :source)
    """, row)
    if previous:
        drop = Decimal(str(previous["used_pct"])) - Decimal(str(row["used_pct"]))
        if drop >= QUOTA_RESET_DROP_PCT:
            reset = previous["resets_at"]
            kind = "manual" if reset and row["observed_at"] < reset else "natural"
            conn.execute("""
                INSERT INTO quota_reset
                    (machine, person, provider, pool, window_min, detected_at, before_pct, after_pct, kind)
                VALUES (:machine, :person, :provider, :pool, :window_min, :observed_at,
                        :before_pct, :used_pct, :kind)
            """, {**row, "before_pct": previous["used_pct"], "kind": kind})


def _upsert_quota_credit(conn: sqlite3.Connection, row: dict) -> None:
    previous = conn.execute("""
        SELECT available, observed_at FROM quota_credit
        WHERE machine = :machine AND person = :person AND provider = :provider AND pool = :pool
    """, row).fetchone()
    if previous and row["observed_at"] < previous["observed_at"]:
        return
    conn.execute("""
        INSERT INTO quota_credit (machine, person, provider, pool, available, applicable, observed_at, source)
        VALUES (:machine, :person, :provider, :pool, :available, :applicable, :observed_at, :source)
        ON CONFLICT (machine, person, provider, pool) DO UPDATE SET
            available = excluded.available, applicable = excluded.applicable,
            observed_at = excluded.observed_at, source = excluded.source
    """, row)
    if previous and previous["available"] > row["available"]:
        observed = dt.datetime.fromisoformat(row["observed_at"])
        elapsed = observed - dt.datetime.fromisoformat(previous["observed_at"])
        cutoff = observed - min(QUOTA_CREDIT_MATCH, elapsed)
        cutoff = cutoff.isoformat(timespec="microseconds").replace("+00:00", "Z")
        conn.execute("""
            UPDATE quota_reset SET credit_used = 1
            WHERE machine = :machine AND person = :person AND provider = :provider AND pool = :pool
              AND kind = 'manual' AND detected_at BETWEEN :cutoff AND :observed_at
        """, {**row, "cutoff": cutoff})


def save_grant(conn: sqlite3.Connection, row: dict) -> None:
    conn.execute("""
        INSERT INTO reset_grant
            (machine, person, provider, pool, grant_id, kind, model, title, status,
             granted_at, expires_at, expires_precision, redeemed_at, source, observed_at)
        VALUES (:machine, :person, :provider, :pool, :grant_id, :kind, :model, :title, :status,
                :granted_at, :expires_at, :expires_precision, :redeemed_at, :source, :observed_at)
        ON CONFLICT (machine, person, provider, grant_id) DO UPDATE SET
            pool = excluded.pool, kind = excluded.kind, model = excluded.model, title = excluded.title,
            status = excluded.status, granted_at = excluded.granted_at, expires_at = excluded.expires_at,
            expires_precision = excluded.expires_precision, observed_at = excluded.observed_at,
            redeemed_at = CASE WHEN excluded.status = 'redeemed'
                               THEN coalesce(excluded.redeemed_at, reset_grant.redeemed_at)
                               ELSE excluded.redeemed_at END
        WHERE reset_grant.source = 'api' AND excluded.source = 'api'
        """, row)


def _save_codex_grants(conn: sqlite3.Connection, identity: dict, grants: Iterable[dict], observed_at: str):
    snapshot = {**identity, "observed_at": observed_at}
    cursor = conn.execute("""
        INSERT INTO codex_grant_snapshot (machine, person, observed_at)
        VALUES (:machine, :person, :observed_at)
        ON CONFLICT (machine, person) DO UPDATE SET observed_at = excluded.observed_at
        WHERE excluded.observed_at > codex_grant_snapshot.observed_at
        """, snapshot)
    if not cursor.rowcount:
        return
    for grant in grants:
        save_grant(conn, {**grant, **snapshot, "source": "api"})
    conn.execute("""
        UPDATE reset_grant
        SET status = 'redeemed', redeemed_at = coalesce(redeemed_at, :observed_at),
            observed_at = :observed_at
        WHERE machine = :machine AND person = :person AND provider = 'openai' AND pool = 'codex'
          AND source = 'api' AND observed_at < :observed_at
          AND (status <> 'redeemed' OR redeemed_at IS NULL)
        """, snapshot)


def upsert_quota(conn: sqlite3.Connection, machine: str, person: str, windows: list[dict],
                 credits: Iterable[dict] = (), signals: Iterable[dict] = (),
                 grants: Iterable[dict] = (), grants_observed_at: str | None = None) -> int:
    """Store observations with UTC timestamps in fixed-width ISO format."""
    accepted = 0
    identity = {"machine": machine, "person": person}
    with conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        for window in windows:
            row = {"status": None, **window, **identity}
            cursor = conn.execute("""
            INSERT INTO quota_window
                (machine, person, provider, pool, window_min, used_pct,
                 resets_at, observed_at, source, plan_label, status)
            VALUES (:machine, :person, :provider, :pool, :window_min, :used_pct,
                    :resets_at, :observed_at, :source, :plan_label, :status)
            ON CONFLICT (machine, person, provider, pool, window_min) DO UPDATE SET
                used_pct = excluded.used_pct, resets_at = excluded.resets_at,
                observed_at = excluded.observed_at, source = excluded.source,
                plan_label = excluded.plan_label, status = excluded.status
            WHERE excluded.observed_at >= quota_window.observed_at
            """, row)
            if cursor.rowcount:
                accepted += 1
                _append_quota_observation(conn, row)
        for credit in credits:
            _upsert_quota_credit(conn, {**credit, **identity})
        conn.executemany("""
            INSERT INTO quota_signal (machine, person, provider, name, value_json, first_seen, last_seen)
            VALUES (:machine, :person, :provider, :name, :value_json, :observed_at, :observed_at)
            ON CONFLICT (machine, person, provider, name) DO UPDATE SET
                first_seen = min(quota_signal.first_seen, excluded.first_seen),
                last_seen = max(quota_signal.last_seen, excluded.last_seen),
                value_json = CASE WHEN excluded.last_seen >= quota_signal.last_seen
                                  THEN excluded.value_json ELSE quota_signal.value_json END
        """, ({**signal, **identity} for signal in signals))
        if grants_observed_at is not None:
            _save_codex_grants(conn, identity, grants, grants_observed_at)
    return accepted
