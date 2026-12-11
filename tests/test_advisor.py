import datetime as dt
import json

import pytest

from andvari import advisor

NOW = dt.datetime(2026, 12, 10, 2, 30, tzinfo=dt.UTC)


def window(provider, pool, used, *, minutes=10080, reset_in=8, age=0, status=None):
    return {"provider": provider, "pool": pool, "window_min": minutes, "used_pct": used,
            "observed_at": (NOW - dt.timedelta(hours=age)).isoformat(), "status": status,
            "resets_at": (NOW + dt.timedelta(hours=reset_in)).isoformat() if reset_in is not None else None}


def credit(available, age=0):
    return {"provider": "openai", "pool": "codex", "available": available, "applicable": 0,
            "observed_at": (NOW - dt.timedelta(hours=age)).isoformat()}


def model(ident="model", *, removed_at=None, rules=None):
    if rules is None:
        rules = [{"factor": 2, "when": {
            "utc_days": {"in": ["mon", "tue", "wed", "thu", "fri"]},
            "any": [{"all": [{"utc_hours": {"gte": start}}, {"utc_hours": {"lt": end}}]}
                    for start, end in [("01:00", "04:00"), ("06:00", "10:00")]],
        }}]
    return {"provider": "opencode-go", "model": ident, "name": ident.upper(),
            "removed_at": removed_at, "multipliers_json": json.dumps(rules)}


def grant(grant_id="codex", **overrides):
    return {"machine": "lab-host", "person": "owner", "provider": "openai", "pool": "codex",
            "grant_id": grant_id, "kind": "full", "model": None, "title": "Full reset",
            "status": "available", "granted_at": "2026-11-26T05:11:36Z",
            "expires_at": "2026-12-26T05:11:36Z", "expires_precision": "datetime",
            "redeemed_at": None, "source": "api", "observed_at": NOW.isoformat(), **overrides}


def test_codex_reset_value_moves_the_window_from_december_12_to_18_in_warsaw():
    now = dt.datetime.fromisoformat("2026-12-10T23:27:00Z")
    weekly = window("openai", "codex", 94, status="rate-limited") | {
        "observed_at": now.isoformat(), "resets_at": "2026-12-12T08:37:00Z"}
    result = advisor.advise([weekly], [], [], now, [grant()])
    pool, = result["pools"]
    value = pool["reset_value"]
    assert value["kind"] == "restart"
    assert round(value["saves_hours"]) == 33 and value["lost_pct"] == 6
    before = dt.datetime.fromisoformat(value["next_reset_before"]).astimezone(advisor.WARSAW)
    after = dt.datetime.fromisoformat(value["next_reset_after"]).astimezone(advisor.WARSAW)
    assert before.strftime("%d.%m %H:%M") == "12.12 09:37"
    assert after.strftime("%d.%m %H:%M") == "18.12 00:27"
    assert result["ranking"][0]["reason_code"] == "blocked_weekly"
    plan, = pool["reset_grants"]
    assert plan["days_left"] == 15 and plan["advice_code"] == "use_when_blocked_early"
    assert plan["scheduled_weekly_resets"] == [
        "2026-12-12T08:37:00.000000Z", "2026-12-19T08:37:00.000000Z"]
    assert plan["planned_after"] == plan["scheduled_weekly_resets"][0]


def test_claude_reset_keeps_the_weekly_boundary_and_is_worth_it_at_a_block():
    weekly = window("anthropic", "claude", 94, reset_in=48, status="rate-limited")
    manual = grant("claude", provider="anthropic", pool="claude", source="manual",
                   kind="weekly", expires_precision="date", expires_at="2026-12-23")
    result = advisor.advise([weekly], [], [], NOW, [manual])
    pool, = result["pools"]
    assert pool["reset_value"] == {"kind": "keep", "regains_pct": 94, "usable_until": weekly["resets_at"]}
    assert result["ranking"][0]["reason_code"] == "reset_worth_it"
    plan, = pool["reset_grants"]
    assert plan["expires_at"] == "2026-12-22T23:00:00.000000Z"
    assert plan["expiry_assumption"] == "start_of_day_europe_warsaw"
    assert plan["planned_cycle_ends_at"] == "2026-12-12T02:30:00.000000Z"

    scoped = {**manual, "model": "fable"}
    result = advisor.advise([weekly], [], [], NOW, [scoped])
    assert result["pools"][0]["reset_value"] is None
    assert result["pools"][0]["reset_grants"][0]["model"] == "fable"
    assert result["ranking"][0]["reason_code"] == "blocked_weekly"


def test_plan_prioritizes_expiry_and_assigns_each_cycle_once():
    short = grant("next-block", expires_at="2026-12-11T03:00:00Z")
    urgent = grant("urgent", expires_at="2026-12-11T02:30:00Z")
    future = grant("future", expires_at="2026-12-17T02:30:00Z")
    expired = grant("expired", expires_at=NOW.isoformat())
    redeemed = grant("used", status="redeemed")
    weekly = window("openai", "codex", 100, reset_in=33)
    pool, = advisor.advise([weekly], [], [], NOW, [short, future, urgent, expired, redeemed])["pools"]
    first, second, third = pool["reset_grants"]
    assert first["grant_id"] == "urgent" and first["advice_code"] == "use_now_or_lose"
    assert second["grant_id"] == "next-block" and second["advice_code"] == "use_at_next_block"
    assert second["cycle_conflict"] and second["planned_cycle_ends_at"] is None
    assert third["advice_code"] == "use_when_blocked_early"
    assert first["planned_cycle_ends_at"] == third["planned_after"]
    assert first["planned_cycle_ends_at"] != third["planned_cycle_ends_at"]


def test_rank_uses_newest_windows_and_does_not_count_reset_credits_as_room():
    windows = [window("openai", "codex", 90), window("openai", "codex", 1, age=1),
               window("anthropic", "claude", 60), window("google", "gemini", 20, reset_in=20, age=3),
               window("google", "partner", 15, reset_in=1),
               window("google", "partner", 100, minutes=300, reset_in=2),
               window("opencode-go", "go", 70)]
    result = advisor.advise(windows, [credit(0, age=1), credit(1)], [model()], NOW)
    ranking = result["ranking"]
    assert [(r["pool"], r["reason_code"]) for r in ranking] == [
        ("claude", "expires_soon"), ("gemini", "stale"), ("go", "peak_multiplier"),
        ("codex", "credits_available"), ("partner", "blocked_5h"),
    ]
    assert ranking[0]["params"]["burn_pct_per_hour"] == 5
    pools = {p["pool"]: p for p in result["pools"]}
    codex = pools["codex"]
    assert codex["burn_pct_per_hour"] == 1.25 and codex["safe_to_exhaust"]
    assert codex["elapsed_pct"] == pytest.approx((168 - 8) * 100 / 168)
    assert codex["windows"][0]["used_pct"] == 90
    assert pools["gemini"]["windows"][0]["age_hours"] == 3
    assert pools["partner"]["blocked_until"] == (NOW + dt.timedelta(hours=2)).isoformat()


@pytest.mark.parametrize("short_age, weekly_age, status, used, reset_in, blocked", [
    (0, 0, "rate-limited", 97, 1, True),
    (0, 1, "rate-limited", 97, 1, True),
    (1, 0, "rate-limited", 97, 1, False),
    (1, 0, "ok", 100, 1, True),
    (1, 0, "rate-limited", 100, 0, False),
    (1, 0, "ok", 100, None, True),
])
def test_rolling_block_uses_status_age_and_active_window(short_age, weekly_age, status, used, reset_in, blocked):
    rows = [window("opencode-go", "go", 30, age=weekly_age),
            window("opencode-go", "go", used, minutes=300, reset_in=reset_in, age=short_age, status=status)]
    pool, = advisor.advise(rows, [], [], NOW)["pools"]
    assert pool["blocked"] is blocked
    assert pool["blocked_until"] == (rows[1]["resets_at"] if blocked else None)


def test_missing_or_expired_weekly_window_has_no_burn_rate():
    rows = [window("google", "unknown", 15, minutes=300, age=2),
            window("anthropic", "expired", 100, reset_in=-1),
            window("openai", "active", 20, reset_in=60)]
    result = advisor.advise(rows, [], [], NOW)
    pools = {p["pool"]: p for p in result["pools"]}
    assert not pools["unknown"]["stale"]
    assert pools["unknown"]["elapsed_pct"] is None
    assert pools["expired"]["burn_pct_per_hour"] is None
    assert pools["expired"]["windows"][0]["expired"]
    assert [r["reason_code"] for r in result["ranking"]] == ["plenty_left", "weekly_unknown", "weekly_unknown"]


def test_multiple_blocks_use_the_last_reset():
    rows = [window("opencode-go", "go", 100, minutes=10080, reset_in=8),
            window("opencode-go", "go", 100, minutes=43200, reset_in=28),
            window("opencode-go", "go", 100, minutes=300, reset_in=3)]
    result = advisor.advise(rows, [], [], NOW)
    assert result["pools"][0]["blocked_until"] == rows[1]["resets_at"]
    assert result["ranking"][0]["reason_code"] == "blocked_monthly"


def test_multipliers_follow_utc_hours_and_weekdays():
    models = [model(), model("removed", removed_at=NOW.isoformat())]
    first, = advisor.active_multipliers(models, NOW)
    assert first == {"model": "model", "name": "MODEL", "factor": 2, "until": "2026-12-10T04:00:00.000000Z"}
    assert advisor.active_multipliers(models, NOW.replace(hour=4, minute=0)) == []
    second, = advisor.active_multipliers(models, NOW.replace(hour=6, minute=0))
    assert second["until"] == "2026-12-10T10:00:00.000000Z"
    assert advisor.active_multipliers(models, NOW + dt.timedelta(days=2)) == []


def test_multipliers_merge_adjacent_periods_with_the_same_factor():
    rules = [{"factor": 2, "when": {"utc_hours": {"lt": "04:00"}}},
             {"factor": 2, "when": {"utc_hours": {"gte": "04:00", "lt": "05:00"}}},
             {"factor": 3, "when": {"utc_hours": {"gte": "05:00", "lt": "06:00"}}}]
    active, = advisor.active_multipliers([model(rules=rules)], NOW)
    assert (active["factor"], active["until"]) == (2, "2026-12-10T05:00:00.000000Z")
