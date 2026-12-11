"""Rank quota pools from stored observations."""

import datetime as dt
import json
from zoneinfo import ZoneInfo

from .mapping import RESET_BEHAVIOUR
from .model_catalog import PROVIDER as OPENCODE_GO

FULL_PCT = 100
ROLLING_MIN = 300
WEEKLY_MIN = 10080
MONTHLY_MIN = 43200
WEEKLY_DURATION = dt.timedelta(minutes=WEEKLY_MIN)
HOUR = dt.timedelta(hours=1)
STALE_AFTER_HOURS = 2
EXPIRES_SOON_HOURS = 24
MIN_SAVED_HOURS = 48
GRANT_URGENT_HOURS = 24
WARSAW = ZoneInfo("Europe/Warsaw")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
BASE_FACTOR = 1
BLOCK_REASONS = {ROLLING_MIN: "blocked_5h", WEEKLY_MIN: "blocked_weekly", MONTHLY_MIN: "blocked_monthly"}


def _utc_text(stamp: dt.datetime) -> str:
    return stamp.astimezone(dt.UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _newest(rows, fields):
    newest = {}
    for row in rows:
        key = tuple(row[field] for field in fields)
        stamp = dt.datetime.fromisoformat(row["observed_at"])
        if key not in newest or stamp > dt.datetime.fromisoformat(newest[key]["observed_at"]):
            newest[key] = row
    return newest


def _age(row, now: dt.datetime) -> float:
    return max(0.0, (now - dt.datetime.fromisoformat(row["observed_at"])) / HOUR)


def _window(row, now: dt.datetime) -> dict:
    reset = row["resets_at"]
    hours = (dt.datetime.fromisoformat(reset) - now) / HOUR if reset else None
    age = _age(row, now)
    return {"window_min": row["window_min"], "used_pct": row["used_pct"],
            "observed_at": row["observed_at"], "resets_at": reset, "status": row.get("status"),
            "hours_to_reset": max(0.0, hours) if hours is not None else None,
            "age_hours": age, "stale": age > STALE_AFTER_HOURS,
            "expired": hours is not None and hours <= 0}


def _matches(when, weekday: str, hour: str) -> bool:
    for key, value in when.items():
        if key == "utc_days" and set(value) == {"in"}:
            if weekday not in value["in"]:
                return False
        elif key == "utc_hours" and value and set(value) <= {"gte", "lt"}:
            if ("gte" in value and hour < value["gte"]) or ("lt" in value and hour >= value["lt"]):
                return False
        elif key == "all":
            if not all(_matches(child, weekday, hour) for child in value):
                return False
        elif key == "any":
            if not any(_matches(child, weekday, hour) for child in value):
                return False
        else:
            return False
    return True


def _schedule_times(when):
    for key, value in when.items():
        if key == "utc_hours":
            for hour in value.values():
                # Midnight already accounts for an exclusive end at 24:00.
                yield dt.time() if hour == "24:00" else dt.time.fromisoformat(hour)
        elif key in ("all", "any"):
            for child in value:
                yield from _schedule_times(child)


def active_multipliers(models, now: dt.datetime) -> list[dict]:
    now = now.astimezone(dt.UTC)
    active = []
    for model in models:
        if model["provider"] != OPENCODE_GO or model["removed_at"] is not None:
            continue
        try:
            rules = json.loads(model["multipliers_json"])

            def factor_at(at: dt.datetime):
                weekday, hour = WEEKDAYS[at.weekday()], at.strftime("%H:%M")
                return max((rule["factor"] for rule in rules if _matches(rule["when"], weekday, hour)),
                           default=None)

            factor = factor_at(now)
            if factor is None:
                continue
            times = {dt.time()}
            for rule in rules:
                times.update(_schedule_times(rule["when"]))
            ordered_times = sorted(times)
            until = None
            for offset in range(len(WEEKDAYS) + 1):
                day = now.date() + dt.timedelta(days=offset)
                for hour in ordered_times:
                    boundary = dt.datetime.combine(day, hour, dt.UTC)
                    if boundary > now and factor_at(boundary) != factor:
                        until = _utc_text(boundary)
                        break
                if until is not None:
                    break
            active.append({"model": model["model"], "name": model["name"],
                           "factor": factor, "until": until})
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            continue
    return sorted(active, key=lambda model: model["model"])


def _blocked_windows(windows: dict) -> list[dict]:
    weekly = windows.get(WEEKLY_MIN)
    blocked = []
    for minutes in BLOCK_REASONS:
        window = windows.get(minutes)
        if not window or window["expired"]:
            continue
        explicit = window["status"] == "rate-limited"
        if minutes == ROLLING_MIN and weekly and explicit:
            explicit = (dt.datetime.fromisoformat(window["observed_at"])
                        >= dt.datetime.fromisoformat(weekly["observed_at"]))
        if explicit or window["used_pct"] >= FULL_PCT:
            blocked.append(window)
    # An unknown reset time prevents an estimate. Otherwise wait for the last reset.
    return sorted(blocked, key=lambda w: (w["hours_to_reset"] is None, w["hours_to_reset"] or 0),
                  reverse=True)


def _grant_expiry(grant: dict) -> dt.datetime:
    if grant["expires_precision"] == "date":
        day = dt.date.fromisoformat(grant["expires_at"])
        return dt.datetime.combine(day, dt.time(), WARSAW).astimezone(dt.UTC)
    return dt.datetime.fromisoformat(grant["expires_at"]).astimezone(dt.UTC)


def _covers(grant: dict, minutes: int) -> bool:
    if grant["model"] is not None:
        return False
    kinds = {ROLLING_MIN: ("full", "5h"), WEEKLY_MIN: ("full", "weekly")}
    return grant["kind"] in kinds.get(minutes, ())


def reset_value(kind, weekly, grants, now: dt.datetime) -> dict | None:
    """Estimate the effect of a pool-wide weekly reset now."""
    if not weekly or not weekly["hours_to_reset"] or not any(_covers(g, WEEKLY_MIN) for g in grants):
        return None
    if kind == "restart":
        return {"kind": kind, "saves_hours": weekly["hours_to_reset"],
                "next_reset_after": _utc_text(now + WEEKLY_DURATION),
                "next_reset_before": weekly["resets_at"], "lost_pct": FULL_PCT - weekly["used_pct"]}
    if kind == "keep":
        return {"kind": kind, "regains_pct": weekly["used_pct"], "usable_until": weekly["resets_at"]}
    return None


def reset_plan(grants, schedule_kind, resets_at, now: dt.datetime) -> list[dict]:
    """Assign available grants to weekly cycles in expiry order."""
    next_reset = dt.datetime.fromisoformat(resets_at) if resets_at else None
    if next_reset is not None and next_reset <= now:
        if schedule_kind == "fixed":
            next_reset += ((now - next_reset) // WEEKLY_DURATION + 1) * WEEKLY_DURATION
        else:
            next_reset = None

    ordered = sorted(((_grant_expiry(grant), grant) for grant in grants),
                     key=lambda item: (item[0], item[1]["grant_id"]))
    used_cycles = set()
    plan = []
    for expiry, grant in ordered:
        remaining = expiry - now
        urgent = remaining <= GRANT_URGENT_HOURS * HOUR
        cycles, scheduled = [], []
        if next_reset is not None:
            start, end = now, next_reset
            while start < expiry:
                if end < expiry:
                    scheduled.append(_utc_text(end))
                if end not in used_cycles:
                    cycles.append((start, end))
                if end >= expiry:
                    break
                start, end = end, end + WEEKLY_DURATION

        early = next((cycle for cycle in cycles if cycle[1] - cycle[0] >= MIN_SAVED_HOURS * HOUR), None)
        chosen = (early if not urgent else None) or (cycles[0] if cycles else None)
        if chosen:
            used_cycles.add(chosen[1])
        code = "use_now_or_lose" if urgent else "use_when_blocked_early" if early else "use_at_next_block"
        plan.append({**grant, "expires_at": _utc_text(expiry), "days_left": remaining.days,
                     "expiry_assumption": "start_of_day_europe_warsaw" if grant["expires_precision"] == "date" else None,
                     "scheduled_weekly_resets": scheduled,
                     "planned_cycle_ends_at": _utc_text(chosen[1]) if chosen else None,
                     "planned_after": _utc_text(chosen[0]) if chosen and chosen[0] > now else None,
                     "cycle_conflict": next_reset is not None and chosen is None,
                     "advice_code": code})
    return plan


def _pool(provider, pool, windows, credit, multipliers, grants, now):
    current = {row["window_min"]: _window(row, now) for row in windows}
    weekly = current.get(WEEKLY_MIN)
    hours = weekly["hours_to_reset"] if weekly else None
    elapsed = None if hours is None else FULL_PCT * max(0, 1 - hours / (WEEKLY_DURATION / HOUR))
    left = FULL_PCT - weekly["used_pct"] if weekly else None
    burn = left / hours if hours else None
    available = credit["available"] if credit else 0
    credit_age = _age(credit, now) if credit else None
    credit_stale = credit_age is not None and credit_age > STALE_AFTER_HOURS
    blocked = _blocked_windows(current)
    reset_kind, schedule_kind = RESET_BEHAVIOUR.get(provider, (None, None))
    plan = reset_plan(grants, schedule_kind, weekly["resets_at"] if weekly else None, now)
    value = reset_value(reset_kind, weekly, grants, now)
    worth_it = (bool(value and blocked) and not weekly["stale"] and hours >= MIN_SAVED_HOURS
                and value.get("regains_pct", 1) > 0 and not any(w["stale"] for w in blocked)
                and any(all(_covers(g, w["window_min"]) for w in blocked) for g in grants))
    return {"provider": provider, "pool": pool,
            "windows": [current[key] for key in sorted(current)],
            "elapsed_pct": elapsed, "burn_pct_per_hour": burn,
            "blocked": bool(blocked), "blocked_until": blocked[0]["resets_at"] if blocked else None,
            "blocked_window_min": blocked[0]["window_min"] if blocked else None,
            "reset_credits": {"available": available, "observed_at": credit["observed_at"],
                              "age_hours": credit_age, "stale": credit_stale} if credit else None,
            "reset_grants": plan, "reset_value": value, "reset_worth_it": worth_it,
            "safe_to_exhaust": available > 0,
            "active_multipliers": multipliers if provider == OPENCODE_GO else [],
            "stale": credit_stale or any(w["stale"] for w in current.values())}


def _rank_entry(pool: dict) -> dict:
    weekly = next((w for w in pool["windows"] if w["window_min"] == WEEKLY_MIN), None)
    hours = weekly["hours_to_reset"] if weekly else None
    credits = pool["reset_credits"]
    available = max(len(pool["reset_grants"]), credits["available"] if credits else 0)
    peaks = [model for model in pool["active_multipliers"] if model["factor"] > BASE_FACTOR]
    if pool["reset_worth_it"]:
        code = "reset_worth_it"
    elif pool["blocked"]:
        code = BLOCK_REASONS[pool["blocked_window_min"]]
    elif pool["stale"]:
        code = "stale"
    elif available:
        code = "credits_available"
    elif peaks:
        code = "peak_multiplier"
    elif not hours:
        code = "weekly_unknown"
    elif hours <= EXPIRES_SOON_HOURS:
        code = "expires_soon"
    else:
        code = "plenty_left"
    params = {"weekly_hours_to_reset": hours, "burn_pct_per_hour": pool["burn_pct_per_hour"],
              "credits_available": available, "blocked_until": pool["blocked_until"],
              "peak_models": peaks}
    return {"provider": pool["provider"], "pool": pool["pool"], "reason_code": code, "params": params}


def advise(windows, credits, models, now: dt.datetime, grants=()) -> dict:
    """Return the state and rank of each observed quota pool."""
    identity = ("provider", "pool")
    grouped = {}
    for (provider, pool, _), row in _newest(windows, (*identity, "window_min")).items():
        grouped.setdefault((provider, pool), []).append(row)
    credit_rows = _newest(credits, identity)
    grant_rows = {}
    for grant in _newest(grants, ("person", "provider", "grant_id")).values():
        if grant["status"] == "available" and not grant["redeemed_at"] and _grant_expiry(grant) > now:
            grant_rows.setdefault((grant["provider"], grant["pool"]), []).append(grant)
    multipliers = active_multipliers(models, now)
    pools = [_pool(*key, grouped.get(key, []), credit_rows.get(key), multipliers, grant_rows.get(key, []), now)
             for key in sorted(grouped.keys() | grant_rows.keys())]
    ranked = []
    for pool in pools:
        entry = _rank_entry(pool)
        # Reset credits are a reserve, not capacity that expires, so they do not raise the score.
        score = entry["params"]["burn_pct_per_hour"]
        ranked.append(((pool["blocked"], score is None, -(score or 0)), entry))
    ranked.sort(key=lambda pair: pair[0])
    return {"generated_at": _utc_text(now), "pools": pools, "ranking": [entry for _, entry in ranked]}
