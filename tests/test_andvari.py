import datetime as dt
import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from andvari import db, ingest, report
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


@pytest.mark.parametrize("source,model,mode", [
    ("antigravity", "gemini-4-neon", "subscription"),
    ("antigravity", "claude-sonnet-5-5", "subscription"),
    ("antigravity", "gpt-6.2-sol", "subscription"),
    ("opencode", "gemini-4-neon", "credit"),
])
def test_google_billing_route(conn, source, model, mode):
    r = Row(TODAY.isoformat(), source, model, 1, 2, 3, 4, None, 0)
    upsert(conn, [r], TODAY, "m", "p")
    actual = stored(conn, r.day, model)
    assert (actual["provider"], actual["billing_mode"]) == ("google", mode)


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


def test_parse_antigravity(conn):
    rows = {r.model: r for r in load("antigravity")}
    assert rows["gemini-4-neon"] == Row(
        "2026-11-05", "antigravity", "gemini-4-neon", 200, 30, 700, 40, None, 12345)
    upsert(conn, list(rows.values()), TODAY, "m", "p")
    assert stored(conn, "2026-11-05", "claude-sonnet-5-5")["cost_usd_micros"] is None
    assert stored(conn, "2026-11-05", "gpt-6.2-sol")["cost_usd_micros"] is None
    assert all(r.reasoning is None for r in rows.values())


def test_ingest_backfills_each_machine_person_and_source(conn, tmp_path, monkeypatch):
    for machine, person, sources in (
        ("m", "p", ("claude", "codex", "opencode")),
        ("m", "other", ("antigravity",)),
        ("other", "p", ("antigravity",)),
    ):
        upsert(conn, [r for s in sources for r in load(s)], TODAY, machine, person)

    calls = []

    def ccusage(source, since, env):
        calls.append((source, since))
        return json.loads((FIX / f"{source}.json").read_text())

    monkeypatch.setattr(ingest, "run_ccusage", ccusage)
    options = dict(today=TODAY, machine_="m", person_="p",
                   env={"ANTIGRAVITY_DATA_DIR": str(tmp_path)})
    runs = ingest.ingest(conn, **options)
    assert calls == [("claude", "2026-11-18"), ("codex", "2026-11-18"),
                     ("opencode", "2026-11-18"), ("antigravity", None)]
    assert runs["antigravity"].stats.inserted == len(load("antigravity"))
    assert conn.execute(
        "SELECT COUNT(*) FROM usage_daily WHERE day='2026-11-05'"
        " AND machine='m' AND person='p' AND source='antigravity'").fetchone()[0] == 3
    assert ingest.ingest(conn, **options)["antigravity"].since == "2026-11-18"
    assert ingest.ingest(conn, backfill=True, **options)["antigravity"].since is None
    assert ingest.ingest(conn, since="2026-11-12", **options)["antigravity"].since == "2026-11-12"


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
    assert fees["anthropic"] == report.PlanFee(round(20_000_000 * 7 * 12 / 365), None)
    assert fees["opencode-go"] == report.PlanFee(round(10_000_000 * 7 * 12 / 365), None)
    assert "google" not in fees
    # No plan before valid_from.
    assert report.plan_fees(conn, dt.date(2026, 10, 1), dt.date(2026, 10, 7)) == {}


@pytest.mark.parametrize("start,end,list_days,paid_days", [
    ("2026-11-24", "2026-11-25", 1, 1),
    ("2026-11-25", "2026-12-01", 7, 7),
    ("2026-11-25", "2027-11-24", 365, 365),
    ("2027-11-24", "2027-11-25", 2, 1),
    ("2027-11-25", "2027-11-26", 2, 0),
])
def test_google_promo_fee_is_prorated(conn, start, end, list_days, paid_days):
    plan = report.plan_fees(conn, dt.date.fromisoformat(start), dt.date.fromisoformat(end))["google"]
    assert plan.fee_usd_micros == round(19_990_000 * list_days * 12 / 365)
    paid = 9_764_000 * paid_days + 19_990_000 * (list_days - paid_days)
    assert plan.paid_usd_micros == (round(paid * 12 / 365) if paid_days else None)


def test_plan_migration_preserves_fees_and_seeds_once(tmp_path):
    path = tmp_path / "legacy.sqlite"
    legacy = sqlite3.connect(path)
    legacy.executescript("""
        CREATE TABLE plan (provider TEXT, name TEXT, fee_usd_micros INTEGER,
                           valid_from TEXT, note TEXT, PRIMARY KEY (provider, name, valid_from));
        INSERT INTO plan VALUES ('openai', 'ChatGPT Plus', 21, '2026-11-01', 'custom fee');
    """)
    legacy.close()
    for _ in range(2):
        migrated = db.connect(path)
        assert tuple(migrated.execute(
            "SELECT fee_usd_micros, paid_usd_micros, note FROM plan WHERE provider='openai'"
        ).fetchone()) == (21, None, "custom fee")
        assert [tuple(r) for r in migrated.execute(
            "SELECT name, valid_from, fee_usd_micros, paid_usd_micros"
            " FROM plan WHERE provider='google' ORDER BY valid_from"
        )] == [("Google AI Pro", "2026-11-25", 19_990_000, 9_764_000),
               ("Google AI Pro", "2027-11-25", 19_990_000, None)]
        migrated.close()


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


# --- credits -----------------------------------------------------------------

def test_credit_balance_counts_only_credit_rows_in_window_and_converts_pln(conn):
    rows = [
        Row("2026-11-19", "opencode", "gemini-4-neon", 1, 0, 0, 1, None, 5_000_000),   # before start
        Row("2026-11-20", "opencode", "gemini-4-neon", 1, 0, 0, 1, None, 12_500_000),  # inside
        Row("2026-11-25", "opencode", "gemini-4-neon", 1, 0, 0, 1, None, 100_042_508), # inside
        Row("2026-11-25", "antigravity", "gemini-4-neon", 1, 0, 0, 1, None, 9_000_000), # subscription
        Row("2026-11-25", "opencode", "gemini-4-pro", 1, 0, 0, 1, None, None),         # unpriced credit
        Row("2027-02-19", "opencode", "gemini-4-neon", 1, 0, 0, 1, None, 7_000_000),   # after expiry
    ]
    upsert(conn, rows, dt.date(2026, 11, 25), "lab-host", "krzysztof")
    (cred,) = report.credit_balances(conn, dt.date(2026, 11, 25))
    assert cred["provider"] == "google"
    assert cred["name"] == "Google Cloud Free Trial"
    assert cred["total_usd_micros"] == 300_000_000
    assert cred["ledger_used_usd_micros"] == 112_542_508
    assert cred["used_usd_micros"] == 112_542_508
    assert cred["remaining_usd_micros"] == 187_457_492
    assert cred["used_pct"] == 37.51
    assert cred["remaining_pct"] == 62.49
    assert cred["days_total"] == 90 and cred["days_left"] == 85 and not cred["expired"]
    assert cred["unpriced_rows"] == 1
    assert cred["total_pln_grosze"] == 122_898
    assert cred["used_pln_grosze"] == 46_104
    assert cred["remaining_pln_grosze"] == 76_794


def test_credit_balance_adjustment_clamping_and_expiry(conn):
    upsert(conn, [
        Row("2026-11-25", "opencode", "gemini-4-neon", 1, 0, 0, 1, None, 290_000_000),
    ], dt.date(2026, 11, 25), "lab-host", "krzysztof")
    conn.execute("UPDATE credit_pool SET adjustment_usd_micros = 25000000 WHERE provider = 'google'")
    conn.commit()
    (over,) = report.credit_balances(conn, dt.date(2027, 2, 18))
    assert over["used_usd_micros"] == 315_000_000
    assert over["remaining_usd_micros"] == 0
    assert over["used_pct"] == 100.0 and over["remaining_pct"] == 0.0
    assert over["days_left"] == 0 and not over["expired"]
    (expired,) = report.credit_balances(conn, dt.date(2027, 2, 19))
    assert expired["days_left"] == 0 and expired["expired"]
    assert report.credit_balances(conn, dt.date(2026, 11, 19)) == []


def test_report_includes_credits_section(conn):
    upsert(conn, [
        Row("2026-11-25", "opencode", "gemini-4-neon", 1, 0, 0, 1, None, 50_000_000),
    ], dt.date(2026, 11, 25), "lab-host", "krzysztof")
    text = report.render(conn, dt.date(2026, 11, 20), dt.date(2026, 11, 25))
    assert "Credits: cumulative spend in credit period vs pool" in text
    assert "Google Cloud Free Trial" in text
    assert "$250.00" in text and "1,024.15 PLN" in text and "85d left" in text
