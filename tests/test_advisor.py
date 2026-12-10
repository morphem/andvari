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


def test_rank_uses_newest_windows_and_spends_reset_credits_as_extra_room():
    windows = [window("openai", "codex", 90), window("openai", "codex", 1, age=1),
               window("anthropic", "claude", 60), window("google", "gemini", 20, reset_in=20, age=3),
               window("google", "partner", 15, reset_in=1),
               window("google", "partner", 100, minutes=300, reset_in=2),
               window("opencode-go", "go", 70)]
    result = advisor.advise(windows, [credit(0, age=1), credit(1)], [model()], NOW)
    ranking = result["ranking"]
    assert [(r["pool"], r["reason_code"]) for r in ranking] == [
        ("codex", "credits_available"), ("claude", "expires_soon"), ("gemini", "stale"),
        ("go", "peak_multiplier"), ("partner", "blocked_5h"),
    ]
    assert ranking[0]["params"]["effective_burn_pct_per_hour"] == 13.75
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
