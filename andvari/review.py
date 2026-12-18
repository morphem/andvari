"""Year in Review aggregation for the one-slider infographic API."""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections import defaultdict

from . import queries

MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
DOW_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
SOURCE_LABELS = {
    "claude": "Claude Code",
    "codex": "Codex",
    "opencode": "OpenCode",
    "antigravity": "Antigravity",
}


def _family(model: str) -> str:
    low = model.lower()
    if low.startswith("claude-"):
        return "Claude"
    if low.startswith("gpt-") or low.startswith("o1") or low.startswith("o3") or low.startswith("o4"):
        return "GPT"
    if low.startswith("gemini-"):
        return "Gemini"
    if low.startswith("glm-"):
        return "GLM"
    return "Other"


def _best_streak(active_days: list[str]) -> int:
    if not active_days:
        return 0
    dates = sorted(dt.date.fromisoformat(d) for d in set(active_days))
    best = cur = 1
    for prev, nxt in zip(dates, dates[1:]):
        if (nxt - prev).days == 1:
            cur += 1
            best = max(best, cur)
        else:
            cur = 1
    return best


def _build_eras(monthly: list[dict]) -> list[dict]:
    """Group consecutive months by their leading model, splitting out the peak month."""
    if not monthly:
        return []
    peak_month = max(monthly, key=lambda m: m["total_tokens"])["month"]
    groups: list[list[dict]] = []
    for m in monthly:
        top = m["top_model"]
        is_peak = m["month"] == peak_month and len(monthly) >= 3
        if groups:
            prev_group = groups[-1]
            prev_is_peak = prev_group[0]["month"] == peak_month and len(monthly) >= 3
            if not is_peak and not prev_is_peak and prev_group[0]["top_model"] == top:
                prev_group.append(m)
                continue
        groups.append([m])

    # Cap to at most 5 era cards by keeping the last 5 or merging smallest adjacent non-peak
    while len(groups) > 5:
        merged = False
        for i in range(len(groups) - 1):
            if groups[i][0]["month"] != peak_month and groups[i + 1][0]["month"] != peak_month:
                groups[i] = groups[i] + groups[i + 1]
                del groups[i + 1]
                merged = True
                break
        if not merged:
            break

    eras = []
    for g in groups:
        is_peak = any(m["month"] == peak_month for m in g) and len(monthly) >= 3
        label = g[0]["label"].upper() if len(g) == 1 else f"{g[0]['label'].upper()}–{g[-1]['label'].upper()}"
        if is_peak:
            label = f"{label} · PEAK"
        tok_by_model: dict[str, int] = defaultdict(int)
        for m in g:
            for model, tok in m["by_model"].items():
                tok_by_model[model] += tok
        top_model = max(tok_by_model.items(), key=lambda kv: kv[1])[0] if tok_by_model else ""
        eras.append({
            "label": label,
            "top_model": top_model,
            "tokens": sum(m["total_tokens"] for m in g),
            "is_peak": is_peak,
        })
    return eras


def year_review(conn: sqlite3.Connection, today: dt.date, year: str | None = None) -> dict:
    """Compute the full Year in Review payload from usage_daily + activity tables."""
    years_rows = conn.execute(
        "SELECT DISTINCT substr(day, 1, 4) y FROM usage_daily ORDER BY y"
    ).fetchall()
    available_years = [r["y"] for r in years_rows if r["y"]]

    if year and year != "all":
        span_start = f"{year}-01-01"
        span_end = f"{year}-12-31"
        chosen_year = year
    elif available_years:
        chosen_year = "all"
        span_start = "0000-01-01"
        span_end = "9999-12-31"
    else:
        chosen_year = str(today.year)
        span_start = f"{today.year}-01-01"
        span_end = f"{today.year}-12-31"

    rows = [dict(r) for r in conn.execute(
        """SELECT day, machine, person, source, provider, model, billing_mode,
                  input, cache_write, cache_read, output, reasoning, cost_usd_micros
           FROM usage_daily
           WHERE day BETWEEN ? AND ?
           ORDER BY day, source, model""",
        (span_start, span_end),
    )]

    act_rows = [dict(r) for r in conn.execute(
        """SELECT day, machine, person, source,
                  sessions_main, sessions_sub, prompts, steps, tool_calls, tool_errors
           FROM activity_daily
           WHERE day BETWEEN ? AND ?""",
        (span_start, span_end),
    )]

    tool_rows = [dict(r) for r in conn.execute(
        """SELECT tool, SUM(calls) calls, SUM(errors) errors
           FROM activity_tool
           WHERE day BETWEEN ? AND ?
           GROUP BY tool
           ORDER BY calls DESC, tool ASC
           LIMIT 8""",
        (span_start, span_end),
    )]

    if not rows:
        return {
            "empty": True,
            "year": chosen_year,
            "available_years": available_years,
            "generated_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "start": None,
            "end": None,
        }

    start_iso = rows[0]["day"]
    end_iso = rows[-1]["day"]
    start_date = dt.date.fromisoformat(start_iso)
    end_date = dt.date.fromisoformat(end_iso)

    act_days_only = [a["day"] for a in act_rows if (a["sessions_main"] + a["sessions_sub"] + a["prompts"] + a["steps"]) > 0]
    timeline_start_iso = min([start_iso, *act_days_only]) if act_days_only else start_iso

    total_input = sum(r["input"] for r in rows)
    total_cw = sum(r["cache_write"] for r in rows)
    total_cr = sum(r["cache_read"] for r in rows)
    total_out = sum(r["output"] for r in rows)
    total_reason = sum(r["reasoning"] or 0 for r in rows)
    tokens_total = total_input + total_cw + total_cr + total_out
    api_value_micros = sum(r["cost_usd_micros"] or 0 for r in rows)
    denom_in = total_input + total_cw + total_cr
    cache_hit_pct = round(100.0 * total_cr / denom_in, 1) if denom_in > 0 else 0.0

    # Subscriptions vs API value
    subs_raw = queries.subscriptions(conn, start_date, end_date)
    subs = []
    sub_paid_total = 0
    sub_list_total = 0
    sub_value_total = 0
    for s in subs_raw:
        list_fee = s["fee_usd_micros"] or 0
        paid_fee = s["paid_usd_micros"] if s["paid_usd_micros"] is not None else list_fee
        val = s["value_usd_micros"] or 0
        sub_list_total += list_fee
        sub_paid_total += paid_fee
        sub_value_total += val
        mult = round(val / paid_fee, 1) if paid_fee > 0 else None
        subs.append({
            "provider": s["provider"],
            "plan": s["plan"] or s["provider"],
            "api_value_usd_micros": val,
            "list_fee_usd_micros": list_fee,
            "paid_fee_usd_micros": paid_fee,
            "multiple": mult,
            "value_is_lower_bound": s["value_is_lower_bound"],
        })
    subs.sort(key=lambda x: x["api_value_usd_micros"], reverse=True)
    roi_multiple = round(sub_value_total / sub_paid_total, 1) if sub_paid_total > 0 else None
    savings_micros = max(0, sub_value_total - sub_paid_total)

    # Activity totals
    sessions_main = sum(r["sessions_main"] for r in act_rows)
    sessions_sub = sum(r["sessions_sub"] for r in act_rows)
    sessions_total = sessions_main + sessions_sub
    prompts_total = sum(r["prompts"] for r in act_rows)
    steps_total = sum(r["steps"] for r in act_rows)
    tool_calls_total = sum(r["tool_calls"] for r in act_rows)
    tool_errors_total = sum(r["tool_errors"] for r in act_rows)
    tool_success_pct = (
        round(100.0 * (tool_calls_total - tool_errors_total) / tool_calls_total, 1)
        if tool_calls_total > 0 else None
    )

    steps_by_day: dict[str, int] = defaultdict(int)
    prompts_by_day: dict[str, int] = defaultdict(int)
    sessions_by_day: dict[str, int] = defaultdict(int)
    act_by_source: dict[str, dict[str, int]] = defaultdict(lambda: {"sessions_main": 0, "sessions_sub": 0, "steps": 0})
    for a in act_rows:
        steps_by_day[a["day"]] += a["steps"]
        prompts_by_day[a["day"]] += a["prompts"]
        sessions_by_day[a["day"]] += a["sessions_main"] + a["sessions_sub"]
        act_by_source[a["source"]]["sessions_main"] += a["sessions_main"]
        act_by_source[a["source"]]["sessions_sub"] += a["sessions_sub"]
        act_by_source[a["source"]]["steps"] += a["steps"]

    # Aggregations by day, month, model, family, source
    day_tokens: dict[str, int] = defaultdict(int)
    day_cost: dict[str, int] = defaultdict(int)
    day_model_tok: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    month_model_tok: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    month_cost: dict[str, int] = defaultdict(int)
    model_tok: dict[str, int] = defaultdict(int)
    model_cost: dict[str, int] = defaultdict(int)
    fam_tok: dict[str, int] = defaultdict(int)
    fam_cost: dict[str, int] = defaultdict(int)
    src_tok: dict[str, int] = defaultdict(int)
    src_cost: dict[str, int] = defaultdict(int)
    machines: set[str] = set()
    sources: set[str] = set()

    for r in rows:
        tok = r["input"] + r["cache_write"] + r["cache_read"] + r["output"]
        cost = r["cost_usd_micros"] or 0
        d = r["day"]
        m = d[:7]
        model = r["model"]
        fam = _family(model)
        src = r["source"]
        machines.add(r["machine"])
        sources.add(src)

        day_tokens[d] += tok
        day_cost[d] += cost
        day_model_tok[d][model] += tok
        month_model_tok[m][model] += tok
        month_cost[m] += cost
        model_tok[model] += tok
        model_cost[model] += cost
        fam_tok[fam] += tok
        fam_cost[fam] += cost
        src_tok[src] += tok
        src_cost[src] += cost

    # Monthly series (contiguous months from start_date to end_date)
    monthly = []
    cur_y, cur_m = start_date.year, start_date.month
    end_y, end_m = end_date.year, end_date.month
    while (cur_y, cur_m) <= (end_y, end_m):
        mk = f"{cur_y:04d}-{cur_m:02d}"
        by_m = dict(sorted(month_model_tok.get(mk, {}).items(), key=lambda kv: kv[1], reverse=True))
        tot = sum(by_m.values())
        top = next(iter(by_m), "")
        monthly.append({
            "month": mk,
            "label": MONTH_NAMES[cur_m - 1],
            "total_tokens": tot,
            "cost_usd_micros": month_cost.get(mk, 0),
            "top_model": top,
            "by_model": by_m,
        })
        cur_m += 1
        if cur_m > 12:
            cur_m = 1
            cur_y += 1

    eras = _build_eras([m for m in monthly if m["total_tokens"] > 0])

    # Models leaderboard (top 8)
    models_sorted = sorted(model_tok.items(), key=lambda kv: kv[1], reverse=True)
    models_top = [
        {
            "model": m,
            "family": _family(m),
            "tokens": tok,
            "pct": round(100.0 * tok / tokens_total, 1) if tokens_total > 0 else 0.0,
            "cost_usd_micros": model_cost[m],
        }
        for m, tok in models_sorted[:8]
    ]

    families = [
        {
            "family": fam,
            "tokens": tok,
            "pct": round(100.0 * tok / tokens_total, 1) if tokens_total > 0 else 0.0,
            "cost_usd_micros": fam_cost[fam],
        }
        for fam, tok in sorted(fam_tok.items(), key=lambda kv: kv[1], reverse=True)
    ]

    sources_breakdown = [
        {
            "source": src,
            "label": SOURCE_LABELS.get(src, src),
            "tokens": tok,
            "pct": round(100.0 * tok / tokens_total, 1) if tokens_total > 0 else 0.0,
            "cost_usd_micros": src_cost[src],
            "sessions_main": act_by_source[src]["sessions_main"],
            "sessions_sub": act_by_source[src]["sessions_sub"],
            "steps": act_by_source[src]["steps"],
        }
        for src, tok in sorted(src_tok.items(), key=lambda kv: kv[1], reverse=True)
    ]

    # Calendar & weekly rhythm (union of token days and activity-only days)
    calendar = []
    dow_tok = [0] * 7
    dow_steps = [0] * 7
    dow_days = [0] * 7
    all_active_days = sorted(set(day_tokens.keys()) | set(act_days_only))
    for d in all_active_days:
        tok = day_tokens.get(d, 0)
        st = steps_by_day.get(d, 0)
        pr = prompts_by_day.get(d, 0)
        se = sessions_by_day.get(d, 0)
        top_m = max(day_model_tok[d].items(), key=lambda kv: kv[1])[0] if d in day_model_tok else ""
        calendar.append({
            "day": d,
            "tokens": tok,
            "cost_usd_micros": day_cost.get(d, 0),
            "steps": st,
            "prompts": pr,
            "sessions": se,
            "top_model": top_m,
        })
        dow = dt.date.fromisoformat(d).weekday()
        dow_tok[dow] += tok
        dow_steps[dow] += st or pr
        dow_days[dow] += 1

    weekly_rhythm = [
        {"dow": i, "label": DOW_NAMES[i], "tokens": dow_tok[i], "steps": dow_steps[i], "days": dow_days[i]}
        for i in range(7)
    ]

    token_cal = [c for c in calendar if c["tokens"] > 0]
    peak = max(token_cal, key=lambda c: c["tokens"]) if token_cal else None

    return {
        "empty": False,
        "year": chosen_year,
        "available_years": available_years,
        "generated_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "start": timeline_start_iso,
        "token_start": start_iso,
        "end": end_iso,
        "kpis": {
            "tokens_total": tokens_total,
            "cache_hit_pct": cache_hit_pct,
            "input": total_input,
            "cache_write": total_cw,
            "cache_read": total_cr,
            "output": total_out,
            "reasoning": total_reason,
            "api_value_usd_micros": api_value_micros,
            "sub_value_usd_micros": sub_value_total,
            "sub_list_usd_micros": sub_list_total,
            "sub_paid_usd_micros": sub_paid_total,
            "roi_multiple": roi_multiple,
            "savings_usd_micros": savings_micros,
            "sessions_total": sessions_total,
            "sessions_main": sessions_main,
            "sessions_sub": sessions_sub,
            "prompts_total": prompts_total,
            "steps_total": steps_total,
            "tool_calls_total": tool_calls_total,
            "tool_success_pct": tool_success_pct,
            "active_days": len(all_active_days),
            "best_streak": _best_streak(all_active_days),
            "distinct_models": len(model_tok),
            "machines": sorted(machines),
            "sources": sorted(sources),
        },
        "monthly": monthly,
        "eras": eras,
        "families": families,
        "models_top": models_top,
        "sources_breakdown": sources_breakdown,
        "subscriptions": subs,
        "calendar": calendar,
        "weekly_rhythm": weekly_rhythm,
        "peak_day": peak,
        "top_tools": [dict(r) for r in tool_rows],
    }
