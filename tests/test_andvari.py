import datetime as dt
import json
from dataclasses import replace
from pathlib import Path

import pytest

from andvari import db, report
from andvari.ingest import Row, parse, upsert
from andvari.mapping import billing_mode_for, provider_for

FIX = Path(__file__).parent / "fixtures"
TODAY = dt.date(2026, 11, 21)


def load(source):
    return parse(source, json.loads((FIX / f"{source}.json").read_text()))


@pytest.fixture
def conn():
    return db.connect(":memory:")


def stored(conn, day, model):
    return conn.execute(
        "SELECT * FROM usage_daily WHERE day=? AND model=?", (day, model)).fetchone()


# --- mapping ---------------------------------------------------------------

@pytest.mark.parametrize("model,provider", [
    ("claude-opus-5-5", "anthropic"),
    ("gpt-6.2-sol", "openai"),
    ("glm-5.3-flash", "opencode-go"),
    ("gemini-4-neon", "google"),
    ("llama-9", "unknown"),
])
def test_provider_for(model, provider):
    assert provider_for(model) == provider


@pytest.mark.parametrize("source,provider,mode", [
    ("claude", "anthropic", "subscription"),
    ("codex", "openai", "subscription"),
    ("opencode", "opencode-go", "subscription"),
    ("opencode", "google", "credit"),
    ("opencode", "openai", "unknown"),
])
def test_billing_mode_for(source, provider, mode):
    assert billing_mode_for(source, provider) == mode


# --- parsing ---------------------------------------------------------------

def test_parse_claude_keeps_token_kinds_apart():
    rows = {(r.day, r.model): r for r in load("claude")}
    r = rows[("2026-11-20", "claude-opus-5-5")]
    assert (r.input, r.cache_write, r.cache_read, r.output) == (468, 670991, 31968314, 193024)
    assert r.reasoning is None
    assert r.cost_usd_micros == round(15.623942800000004 * 1e6)


def test_parse_codex_reasoning_and_missing_price():
    rows = {(r.day, r.model): r for r in load("codex")}
    sol = rows[("2026-11-20", "gpt-6.2-sol")]
    assert sol.reasoning == 123764
    assert sol.cost_usd_micros is None  # ccusage has no price
    terra = rows[("2026-11-21", "gpt-6.1-terra")]
    assert terra.cost_usd_micros == 36843  # the only priced model gets the day cost


def test_parse_opencode():
    models = {r.model for r in load("opencode")}
    assert {"glm-5.3", "gemini-4-neon"} <= models


# --- upsert and the frozen-price rule ---------------------------------------

def test_upsert_is_idempotent(conn):
    rows = load("claude") + load("codex") + load("opencode")
    s1 = upsert(conn, rows, TODAY, "m", "p")
    assert s1.inserted == len(rows)
    s2 = upsert(conn, rows, TODAY, "m", "p")
    assert s2.inserted == s2.updated == 0
    assert conn.execute("SELECT COUNT(*) FROM usage_daily").fetchone()[0] == len(rows)


def make(day, cost, output=100):
    return Row(day, "claude", "claude-opus-5-5", 1, 2, 3, output, None, cost)


def test_past_day_keeps_its_price_when_tokens_unchanged(conn):
    upsert(conn, [make("2026-11-10", 1000)], dt.date(2026, 11, 10), "m", "p")
    s = upsert(conn, [make("2026-11-10", 9999)], TODAY, "m", "p")
    assert s.frozen == 1
    row = stored(conn, "2026-11-10", "claude-opus-5-5")
    assert row["cost_usd_micros"] == 1000
    assert row["priced_at"] == "2026-11-10"


def test_past_day_is_repriced_when_tokens_change(conn):
    upsert(conn, [make("2026-11-10", 1000)], dt.date(2026, 11, 10), "m", "p")
    s = upsert(conn, [make("2026-11-10", 2000, output=200)], TODAY, "m", "p")
    assert s.updated == 1
    row = stored(conn, "2026-11-10", "claude-opus-5-5")
    assert (row["output"], row["cost_usd_micros"], row["priced_at"]) == (200, 2000, "2026-11-21")


@pytest.mark.parametrize("day", ["2026-11-20", "2026-11-21"])
def test_today_and_yesterday_are_always_refreshed(conn, day):
    upsert(conn, [make(day, 1000)], dt.date(2026, 11, 20), "m", "p")
    s = upsert(conn, [make(day, 1500)], TODAY, "m", "p")
    assert s.updated == 1
    row = stored(conn, day, "claude-opus-5-5")
    assert (row["cost_usd_micros"], row["priced_at"]) == (1500, "2026-11-21")


def test_rows_are_split_by_machine_and_person(conn):
    upsert(conn, [make("2026-11-10", 1)], TODAY, "m1", "p")
    upsert(conn, [make("2026-11-10", 1)], TODAY, "m2", "p")
    assert conn.execute("SELECT COUNT(*) FROM usage_daily").fetchone()[0] == 2


# --- report ------------------------------------------------------------------

def test_plan_fee_is_prorated(conn):
    fees = report.plan_fees(conn, dt.date(2026, 11, 15), dt.date(2026, 11, 21))
    assert fees["anthropic"] == round(20_000_000 * 7 * 12 / 365)
    assert fees["opencode-go"] == round(10_000_000 * 7 * 12 / 365)
    # No plan before valid_from.
    assert report.plan_fees(conn, dt.date(2026, 10, 1), dt.date(2026, 10, 7)) == {}


def test_report_renders(conn):
    upsert(conn, load("claude") + load("codex"), TODAY, "m", "p")
    text = report.render(conn, dt.date(2026, 11, 20), TODAY)
    assert "TOTAL" in text and "gpt-6.2-sol" in text and "n/a" in text
    assert "anthropic" in text and "fee" in text


def test_past_day_without_price_is_filled_later(conn):
    upsert(conn, [make("2026-11-10", None)], dt.date(2026, 11, 10), "m", "p")
    s = upsert(conn, [make("2026-11-10", 1500)], TODAY, "m", "p")
    assert s.updated == 1
    assert stored(conn, "2026-11-10", "claude-opus-5-5")["cost_usd_micros"] == 1500
