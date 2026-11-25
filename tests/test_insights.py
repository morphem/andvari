import datetime as dt

import pytest

from andvari import db, insights as ins
from andvari.ingest import Row, upsert

TODAY = dt.date(2026, 11, 19)  # a Thursday; the week started on Monday 2026-11-16
USD = 1_000_000


def opus(day, usd):
    return Row(day, "claude", "claude-opus-5-5", 100, 1000, 9000, 500, None, usd * USD)


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    lab = [
        opus("2026-10-20", 100),                     # the all-time record day
        Row("2026-11-05", "claude", "claude-fable-5-2", 50, 500, 4000, 200, None, 8 * USD),
        opus("2026-11-09", 10), opus("2026-11-10", 20),   # last week
        opus("2026-11-16", 30), opus("2026-11-17", 40),   # this week
        Row("2026-11-17", "codex", "gpt-6.2-sol", 1000, 0, 4000, 100, 20, 5 * USD),
        Row("2026-11-18", "opencode", "glm-5.3", 200, 0, 800, 50, None, 1 * USD),
    ]
    upsert(c, lab, dt.date(2026, 11, 30), "lab-host", "krzysztof")
    x1 = [Row("2026-09-01", "opencode", "glm-5.3-flash", 300, 0, 700, 30, None, USD // 2)]
    upsert(c, x1, dt.date(2026, 11, 30), "mini-pc", "krzysztof")
    return c


def rows(conn):
    return ins._load(conn, TODAY)


# --- formatting -------------------------------------------------------------------

@pytest.mark.parametrize("v,text", [
    (348_000_000, "348 USD"), (3_450_000, "3,45 USD"), (12_345_000_000, "12 345 USD"),
    (6014_000_000, "6014 USD"),
])
def test_usd(v, text):
    assert ins.usd(v) == text


@pytest.mark.parametrize("v,text", [
    (1_234_000_000, "1,2 mld"), (345_000_000, "345 mln"), (3_400_000, "3,4 mln"),
    (12_300, "12 tys."), (999, "999"),
])
def test_tok(v, text):
    assert ins.tok(v) == text


@pytest.mark.parametrize("x,text", [(0.42, "42%"), (0.074, "7,4%"), (0.999, "99,9%"),
                                    (1.0, "100%"), (0.002, "0,2%"), (1.5333, "153%")])
def test_pct(x, text):
    assert ins.pct(x) == text


@pytest.mark.parametrize("model,name", [
    ("claude-opus-5-5", "Claude Opus 5.5"), ("gpt-6.2-sol", "GPT 6.2 Sol"),
    ("glm-5.3-flash", "GLM 5.3 Flash"), ("big-pickle", "Big Pickle"),
])
def test_model_name(model, name):
    assert ins.model_name(model) == name


# --- rules ------------------------------------------------------------------------

def test_week_vs_week_compares_the_same_weekdays(conn):
    i = ins.week_vs_week(rows(conn), TODAY)
    # now: 30 + 40 + 5 + 1 = 76; the week before (Mon-Thu): 10 + 20 = 30
    assert i["headline"] == ("Od poniedziałku: 76 USD wartości API — 153% więcej "
                             "niż tydzień wcześniej")
    assert [b["value"] for b in i["figure"]["bars"]] == [30 * USD, 76 * USD]
    assert "(pon–czw)" in i["detail"]
    assert i["focus"]["grain"] == "week"


def test_week_vs_week_skips_without_last_week(conn):
    assert ins.week_vs_week(rows(conn), dt.date(2026, 9, 3)) is None


def test_record_day(conn):
    i = ins.record_day(rows(conn), TODAY)
    assert i["headline"] == "Najdroższy dzień w historii: 20 października, 100 USD"
    # 8 active days, 214.5 USD in all: average 26.81 USD; 100 / 26.81 = 3.7
    assert i["detail"] == ("Cały ten dzień to Claude Opus 5.5 (Claude Code). To ×3,7 średniego "
                           "dnia z użyciem (27 USD, 8 dni).")
    assert i["focus"] == {"period": "all", "grain": "day", "split": "model",
                          "chart": "calendar", "day": "2026-10-20"}
    spark = i["figure"]["spark"]
    assert spark["series"][spark["mark"]] == 100 * USD


def test_month_record_differs_from_the_all_time_record(conn):
    i = ins.month_record(rows(conn), TODAY)
    assert i["headline"] == "Najdroższy dzień listopada: 17 listopada, 45 USD"
    assert i["detail"].startswith("89% tej kwoty to Claude Opus 5.5 (Claude Code).")


def test_model_share(conn):
    i = ins.model_share(rows(conn), TODAY)
    # last 30 days: opus 100, fable 8, gpt 5, glm 1 = 114
    assert i["headline"] == "Claude Opus 5.5 to 88% wartości API z ostatnich 30 dni"
    assert "Drugi jest Claude Fable 5.2: 8,00 USD (7%)" in i["detail"]
    assert [b["label"] for b in i["figure"]["bars"]] == [
        "Claude Opus 5.5", "Claude Fable 5.2", "GPT 6.2 Sol"]


def test_cache_savings_is_an_estimate(conn):
    r = rows(conn)
    i = ins.cache_savings(r, TODAY)
    recent = ins._between(r, TODAY - dt.timedelta(days=29), TODAY)
    cr = sum(x["cache_read"] for x in recent)
    all_in = sum(x["input"] + x["cache_write"] + x["cache_read"] for x in recent)
    assert i["figure"]["value"] == ins.pct(cr / all_in)
    fresh, actual = (b["value"] for b in i["figure"]["bars"])
    assert actual == pytest.approx(fresh * 0.1)
    assert "Szacunek" in i["detail"] and "szac." in i["figure"]["bars"][0]["label"]


def test_input_price_matches_ccusage_cost_level(conn):
    p = ins._input_price(rows(conn))["claude-opus-5-5"]
    # 5 rows of 100 in, 1000 cw, 9000 cr, 500 out; ratio-weighted 4750 per row
    assert p == pytest.approx(200 * USD / (5 * 4750))


def test_input_price_uses_model_family_for_antigravity_partner(conn):
    partner = Row(TODAY.isoformat(), "antigravity", "claude-partner", 1, 4, 10, 1, None, 12)
    upsert(conn, [partner], TODAY, "m", "p")
    assert ins._input_price(rows(conn))["claude-partner"] == 1


def test_subscription_value(conn):
    i = ins.subscription_value(conn, TODAY)
    # 108 USD of Claude Pro value. The fee is 20 USD monthly, pro-rated for 19 days.
    assert i["headline"] == "Claude Pro: 108 USD wartości API w listopadzie — ×8,6"
    assert "Opłata cennikowa (okres): 12,49 USD (×8,6)" in i["detail"]
    assert "ChatGPT Plus: 5,00 USD wartości API, opłata cennikowa (okres): 12,49 USD (×0,4)" in i["detail"]


def test_subscription_insight_uses_both_google_fees_and_excludes_vertex():
    c = db.connect(":memory:")
    t = dt.date(2026, 11, 26)
    use = Row(t.isoformat(), "antigravity", "gemini-4-neon", 1, 0, 0, 1, None, 2 * USD)
    vertex = Row(t.isoformat(), "opencode", "gemini-4-neon", 1, 0, 0, 1, None, 100 * USD)
    upsert(c, [use, vertex], t, "m", "p")
    i = ins.subscription_value(c, t)
    assert i["headline"] == "Google AI Pro: 2,00 USD wartości API w listopadzie — ×1,5 (×3,1 zapł.)"
    assert "Opłata cennikowa (okres): 1,31 USD (×1,5)" in i["detail"]
    assert "Zapłacono (okres): 0,64 USD (×3,1)" in i["detail"]
    assert i["figure"]["bars"][0]["value"] == round(19_990_000 * 2 * 12 / 365)


def test_new_source(conn):
    i = ins.new_source(rows(conn), TODAY)
    assert i["headline"] == "Codex działa od 17 listopada i ma już 5,00 USD wartości API"
    assert i["focus"]["filter"] == {"source": "codex"}


def test_new_models_leaves_out_models_of_a_new_source(conn):
    i = ins.new_models(rows(conn), TODAY)
    assert i["headline"] == "Nowy model: GLM 5.3, pierwszy raz 18 listopada"
    assert "GPT" not in i["detail"].split(".")[0]


def test_stopped_model(conn):
    i = ins.stopped_model(rows(conn), TODAY)
    assert i["headline"] == "Claude Fable 5.2 ucichł: ostatnio 5 listopada, 14 dni temu"


def test_machine_shift(conn):
    i = ins.machine_split(rows(conn), TODAY)
    assert i["headline"] == "lab-host: 100% tokenów w listopadzie, a we wrześniu tylko 0%"
    assert i["figure"]["spark"]["series"] == [0.0, 100.0, 100.0]


def test_machine_split_needs_two_machines():
    c = db.connect(":memory:")
    upsert(c, [opus("2026-11-17", 1)], TODAY, "lab-host", "krzysztof")
    assert ins.machine_split(ins._load(c, TODAY), TODAY) is None


# --- ranking ----------------------------------------------------------------------

def test_ranking_sorts_by_score_and_limits(conn):
    out = ins.insights(conn, TODAY)
    assert len(out) == ins.MAX_INSIGHTS
    scores = [i["score"] for i in out]
    assert scores == sorted(scores, reverse=True)
    assert len({i["id"] for i in out}) == len(out)
    every = ins.insights(conn, TODAY, limit=99)
    assert {i["id"] for i in every} == {
        "week", "record_day", "month_record", "model_share", "cache", "subscription",
        "new_source", "new_models", "stopped_model", "machines"}
    assert every[0]["id"] == "week"  # +153% is the most surprising fact here


def test_empty_db_gives_no_insights():
    assert ins.insights(db.connect(":memory:"), TODAY) == []


def test_future_rows_are_ignored(conn):
    upsert(conn, [opus("2026-11-25", 999)], dt.date(2026, 11, 30), "lab-host", "krzysztof")
    i = ins.record_day(rows(conn), TODAY)
    assert "100 USD" in i["headline"]
