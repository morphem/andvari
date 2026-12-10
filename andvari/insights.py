"""Insights for the page intro: a few true, short facts about the usage data.

Deterministic, computed from the ledger (no LLM call). Each rule returns
one insight or None when its data is missing. `insights()` ranks them by score
and returns the top ones. Text is Polish (the page reader reads Polish);
numbers use pl-PL formatting.

Data is daily, so there is no hour, weekday-of-use or streak insight.
"""

import datetime as dt
import json
import math
import sqlite3
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from .ingest import TIMEZONE
from .mapping import provider_for
from .model_catalog import MICROS_PER_USD, PROVIDER as CATALOG_PROVIDER
from .queries import subscriptions

MAX_INSIGHTS = 7
NBSP = " "

# Per-kind price ratios relative to fresh input, by model family. Used only for the
# cache estimate: ccusage stores one cost per row, not per token kind, and a
# per-kind regression on daily rows is not stable (fresh input is tiny for
# Claude; Codex splits one daily cost over its models). The ratios are the
# usual list-price structure; ccusage costs set the price level per model.
KIND_RATIO = {
    "anthropic": {"input": 1.0, "cache_write": 1.25, "cache_read": 0.1, "output": 5.0},
    "openai": {"input": 1.0, "cache_write": 0.0, "cache_read": 0.1, "output": 8.0},
    "google": {"input": 1.0, "cache_write": 0.0, "cache_read": 0.1, "output": 8.0},
}
DEFAULT_RATIO = {"input": 1.0, "cache_write": 1.25, "cache_read": 0.1, "output": 4.0}

SOURCE_NAME = {
    "claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode",
    "antigravity": "Antigravity",
}
MONTHS_GEN = ["stycznia", "lutego", "marca", "kwietnia", "maja", "czerwca", "lipca",
              "sierpnia", "września", "października", "listopada", "grudnia"]
MONTHS_LOC = ["styczniu", "lutym", "marcu", "kwietniu", "maju", "czerwcu", "lipcu",
              "sierpniu", "wrześniu", "październiku", "listopadzie", "grudniu"]
MONTHS_SHORT = ["sty", "lut", "mar", "kwi", "maj", "cze", "lip", "sie", "wrz", "paź",
                "lis", "gru"]
WEEKDAYS_SHORT = ["pon", "wt", "śr", "czw", "pt", "sob", "nd"]


# --- pl-PL formatting -----------------------------------------------------------

def num(v: float, decimals: int = 0) -> str:
    """pl-PL number: NBSP groups (only from 10 000, as CLDR does), comma decimal."""
    q = Decimal(repr(abs(v))).quantize(Decimal(1).scaleb(-decimals), ROUND_HALF_UP)
    s = f"{q:,.{decimals}f}"
    whole, _, frac = s.partition(".")
    if len(whole.replace(",", "")) <= 4:
        whole = whole.replace(",", "")
    whole = whole.replace(",", NBSP)
    out = whole + ("," + frac if frac else "")
    return ("-" if v < 0 and float(s.replace(",", "")) != 0 else "") + out


def tok(n: int) -> str:
    """Token count: 1,2 mld / 345 mln / 3,4 mln / 12 tys."""
    for limit, unit in ((1e9, "mld"), (1e6, "mln"), (1e3, "tys.")):
        if abs(n) >= limit:
            v = n / limit
            return f"{num(v, 1 if abs(v) < 10 else 0)}{NBSP}{unit}"
    return num(n)


def usd(micros: int | float) -> str:
    """348 USD; below 10 USD with two decimals (3,45 USD)."""
    v = micros / 1e6
    return f"{num(v, 0 if abs(v) >= 10 else 2)}{NBSP}USD"


def pct(x: float) -> str:
    """Share or change as a percent; one decimal only below 10% and not whole."""
    v = x * 100
    if 99.5 <= abs(v) < 100 or 0 < abs(v) < 0.5:
        return f"{num(v, 1)}%"
    if abs(v) < 10 and round(v, 1) != round(v):
        return f"{num(v, 1)}%"
    return f"{num(round(v))}%"


def in_month(month: int) -> str:
    """Locative with its preposition: w listopadzie, we wrześniu."""
    name = MONTHS_LOC[month - 1]
    return ("we " if name.startswith("wrz") else "w ") + name


def day_pl(iso: str) -> str:
    d = dt.date.fromisoformat(iso)
    return f"{d.day} {MONTHS_GEN[d.month - 1]}"


def day_short(iso: str) -> str:
    d = dt.date.fromisoformat(iso)
    return f"{d.day} {MONTHS_SHORT[d.month - 1]}"


def model_name(model: str) -> str:
    """claude-opus-5-5 -> Claude Opus 5.5; gpt-6.2-sol -> GPT 6.2 Sol."""
    words: list[str] = []
    for part in model.split("-"):
        if part.replace(".", "").isdigit() and words and words[-1][-1].isdigit():
            words[-1] += "." + part
        elif part.lower() in {"gpt", "glm"}:
            words.append(part.upper())
        else:
            words.append(part[:1].upper() + part[1:])
    return " ".join(words)


def plural(n: int, one: str, few: str, many: str) -> str:
    if n == 1:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


# --- data -----------------------------------------------------------------------

def _tokens(r) -> int:
    return r["input"] + r["cache_write"] + r["cache_read"] + r["output"]


def _cost(r) -> int:
    return r["cost_usd_micros"] or 0


def _load(conn: sqlite3.Connection, today: dt.date) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT day, machine, source, provider, model, billing_mode, input, cache_write,"
        " cache_read, output, cost_usd_micros FROM usage_daily WHERE day <= ?"
        " ORDER BY day", (today.isoformat(),))]


def _between(rows, start: dt.date, end: dt.date) -> list[dict]:
    a, b = start.isoformat(), end.isoformat()
    return [r for r in rows if a <= r["day"] <= b]


def _sum_by(rows, key, value=_cost) -> dict:
    out: dict = defaultdict(int)
    for r in rows:
        out[key(r)] += value(r)
    return dict(out)


def _days(start: dt.date, end: dt.date) -> list[str]:
    return [(start + dt.timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]


def _insight(id_, score, headline, detail, figure, focus) -> dict:
    return {"id": id_, "score": round(score, 1), "headline": headline, "detail": detail,
            "figure": figure, "focus": focus}


def _bars(*items) -> list[dict]:
    """Figure bars: (label, value, text, highlight)."""
    return [{"label": l, "value": v, "text": t, "hl": h} for l, v, t, h in items]


# --- rules ----------------------------------------------------------------------

def week_vs_week(rows, today: dt.date):
    """This week (Monday to today) vs the same weekdays one week earlier."""
    start = today - dt.timedelta(days=today.weekday())
    prev_start, prev_end = start - dt.timedelta(days=7), today - dt.timedelta(days=7)
    now, before = _between(rows, start, today), _between(rows, prev_start, prev_end)
    c_now, c_before = sum(map(_cost, now)), sum(map(_cost, before))
    t_now, t_before = sum(map(_tokens, now)), sum(map(_tokens, before))
    if c_before <= 0 or c_now <= 0:
        return None
    change = (c_now - c_before) / c_before
    t_change = (t_now - t_before) / t_before if t_before else None
    full = today.weekday() == 6
    span = "pon–nd" if full else f"pon–{WEEKDAYS_SHORT[today.weekday()]}"
    if abs(change) < 0.05:
        trend = "prawie tyle samo co"
    elif change > 0:
        trend = f"{pct(change)} więcej niż"
    else:
        trend = f"{pct(-change)} mniej niż"
    when = "Ten tydzień" if full else "Od poniedziałku"
    headline = f"{when}: {usd(c_now)} wartości API — {trend} tydzień wcześniej"
    tokens = (f"Tokeny: {tok(t_now)} wobec {tok(t_before)}"
              + (f" ({'+' if t_change >= 0 else '−'}{pct(abs(t_change))})." if t_change is not None else "."))
    detail = (f"Porównuję te same dni ({span}) obu tygodni"
              + ("" if full else ", więc niepełny tydzień nie zaniża wyniku") + f". {tokens}")
    figure = {"value": ("+" if change >= 0 else "−") + pct(abs(change)),
              "bars": _bars(("tydzień wcześniej", c_before, usd(c_before), False),
                            ("ten tydzień", c_now, usd(c_now), True))}
    score = 40 + min(45, abs(change) * 50)
    return _insight("week", score, headline, detail, figure,
                    {"period": "30", "grain": "week", "split": "provider", "chart": "cost"})


def _daily_cost(rows) -> dict[str, int]:
    return _sum_by(rows, lambda r: r["day"])


def _driver(rows, day: str) -> tuple[str, float, str]:
    """Top model of a day by cost, its share of the day, and its source."""
    on_day = [r for r in rows if r["day"] == day]
    by_model = _sum_by(on_day, lambda r: (r["model"], r["source"]))
    total = sum(by_model.values())
    (model, source), cost = max(by_model.items(), key=lambda kv: (kv[1], kv[0]))
    return model, cost / total if total else 0, source


def _driver_text(model: str, share: float, source: str) -> str:
    who = f"{model_name(model)} ({SOURCE_NAME.get(source, source)})"
    if share >= 0.995:
        return f"Cały ten dzień to {who}."
    return f"{pct(share)} tej kwoty to {who}."


def _spark(daily: dict[str, int], start: dt.date, end: dt.date, mark: str | None) -> dict:
    days = _days(start, end)
    return {"series": [daily.get(d, 0) for d in days], "labels": [day_short(d) for d in days],
            "mark": days.index(mark) if mark in days else None}


def record_day(rows, today: dt.date):
    """The most expensive day ever, and what drove it."""
    daily = _daily_cost(rows)
    if not daily or max(daily.values()) <= 0:
        return None
    day, cost = max(daily.items(), key=lambda kv: (kv[1], kv[0]))
    model, share, source = _driver(rows, day)
    active = [v for d, v in daily.items() if v > 0]
    avg = sum(active) / len(active)
    age = (today - dt.date.fromisoformat(day)).days
    headline = f"Najdroższy dzień w historii: {day_pl(day)}, {usd(cost)}"
    detail = (f"{_driver_text(model, share, source)} To ×{num(cost / avg, 1)} "
              f"średniego dnia z użyciem ({usd(avg)}, {len(active)} dni).")
    d = dt.date.fromisoformat(day)
    start = min(d - dt.timedelta(days=7), today - dt.timedelta(days=29))
    figure = {"value": usd(cost), "spark": _spark(daily, start, today, day)}
    score = 75 if age <= 7 else 55 if age <= 30 else 45
    return _insight("record_day", score, headline, detail, figure,
                    {"period": "30" if age <= 29 else "all", "grain": "day",
                     "split": "model", "chart": "calendar", "day": day})


def month_record(rows, today: dt.date):
    """The most expensive day of this month, when it is not the all-time record."""
    daily = _daily_cost(rows)
    month = {d: v for d, v in daily.items() if d[:7] == today.isoformat()[:7] and v > 0}
    if not month or len(month) < 3:
        return None
    best = max(daily.items(), key=lambda kv: (kv[1], kv[0]))[0]
    day, cost = max(month.items(), key=lambda kv: (kv[1], kv[0]))
    if day == best:
        return None
    model, share, source = _driver(rows, day)
    avg = sum(month.values()) / len(month)
    headline = f"Najdroższy dzień {MONTHS_GEN[today.month - 1]}: {day_pl(day)}, {usd(cost)}"
    detail = (f"{_driver_text(model, share, source)} Średni dzień z użyciem w tym "
              f"miesiącu: {usd(avg)}.")
    figure = {"value": usd(cost), "spark": _spark(daily, today.replace(day=1), today, day)}
    return _insight("month_record", 40, headline, detail, figure,
                    {"period": "30", "grain": "day", "split": "model", "chart": "calendar",
                     "day": day})


def model_share(rows, today: dt.date):
    """Share of the last 30 days' API-price value by model."""
    recent = _between(rows, today - dt.timedelta(days=29), today)
    by_model = _sum_by(recent, lambda r: r["model"])
    total = sum(by_model.values())
    if total <= 0 or len(by_model) < 2:
        return None
    ranked = sorted(by_model.items(), key=lambda kv: (-kv[1], kv[0]))
    (top, c_top), (second, c_second) = ranked[0], ranked[1]
    share = c_top / total
    headline = f"{model_name(top)} to {pct(share)} wartości API z ostatnich 30 dni"
    detail = (f"{usd(c_top)} z {usd(total)}. Drugi jest {model_name(second)}: "
              f"{usd(c_second)} ({pct(c_second / total)}). Wartość = tokeny po cenie "
              f"listowej API (ccusage), nie to, co płacisz.")
    figure = {"value": pct(share), "bars": _bars(
        *[(model_name(m), c, f"{usd(c)} · {pct(c / total)}", i == 0)
          for i, (m, c) in enumerate(ranked[:3])])}
    return _insight("model_share", 35 + share * 30, headline, detail, figure,
                    {"period": "30", "grain": "day", "split": "model", "chart": "treemap",
                     "name": top})


def _input_price(rows) -> dict[str, float]:
    """Estimated fresh-input price per model (micro-USD per token).

    price level = all ccusage cost of the model / tokens weighted by KIND_RATIO."""
    out = {}
    by_model = defaultdict(list)
    for r in rows:
        if r["cost_usd_micros"]:
            by_model[r["model"]].append(r)
    for model, rs in by_model.items():
        ratio = KIND_RATIO.get(provider_for(model), DEFAULT_RATIO)
        weighted = sum(r[k] * ratio[k] for r in rs for k in ratio)
        if weighted > 0:
            out[model] = sum(r["cost_usd_micros"] for r in rs) / weighted
    return out


def cache_savings(rows, today: dt.date):
    """Share of input served from cache in the last 30 days and what it saved."""
    recent = _between(rows, today - dt.timedelta(days=29), today)
    cr = sum(r["cache_read"] for r in recent)
    all_in = sum(r["input"] + r["cache_write"] + r["cache_read"] for r in recent)
    if cr <= 0 or all_in <= 0:
        return None
    price = _input_price(rows)
    fresh = actual = 0.0
    for r in recent:
        p = price.get(r["model"])
        if p and r["cache_read"]:
            ratio = KIND_RATIO.get(provider_for(r["model"]), DEFAULT_RATIO)["cache_read"]
            fresh += r["cache_read"] * p
            actual += r["cache_read"] * p * ratio
    share = cr / all_in
    if fresh <= 0:
        return None
    saved = fresh - actual
    headline = f"{pct(share)} wejścia przyszło z cache — ok. {usd(saved)} oszczędności w 30 dni"
    detail = (f"Szacunek: {tok(cr)} tokenów z cache po cenie świeżego wejścia "
              f"kosztowałoby ok. {usd(fresh)} zamiast {usd(actual)}. Przyjmuję, że odczyt "
              f"z cache to 10% ceny wejścia; poziom cen per model wynika z kosztów ccusage.")
    figure = {"value": pct(share), "bars": _bars(("bez cache (szac.)", fresh, usd(fresh), False),
                                                 ("z cache (szac.)", actual, usd(actual), True))}
    return _insight("cache", 50 + min(20, share * 20), headline, detail, figure,
                    {"period": "30", "grain": "day", "split": "provider", "chart": "kinds"})


def _times(ratio: float) -> str:
    return num(ratio, 0 if ratio >= 9.95 else 1)


def _plan_amount(micros: int, value: int) -> str:
    amount = f"{num(micros / 1e6, 2)}{NBSP}USD"
    return amount + (f" (×{_times(value / micros)})" if micros else "")


def _paid_detail(plan: dict) -> str:
    paid = plan["paid_usd_micros"]
    if paid is None or paid == plan["fee_usd_micros"]:
        return ""
    return f" Zapłacono (okres): {_plan_amount(paid, plan['value_usd_micros'])}."


def subscription_value(conn: sqlite3.Connection, today: dt.date):
    """Compare this month's API-price value with the fees to date."""
    start = today.replace(day=1)
    items = [s for s in subscriptions(conn, start, today)
             if s["fee_usd_micros"] and s["value_usd_micros"] > 0]
    if not items:
        return None
    items.sort(key=lambda s: (-s["value_usd_micros"], s["provider"]))
    top = items[0]
    fee, paid, v = top["fee_usd_micros"], top["paid_usd_micros"], top["value_usd_micros"]
    ratio = v / fee
    multiple = f"×{_times(ratio)}"
    paid_multiple = f" (×{_times(v / paid)} zapł.)" if paid and paid != fee else ""
    headline = (f"{top['plan']}: {usd(v)} wartości API {in_month(today.month)} — "
                f"{multiple}{paid_multiple}")
    detail = (f"Od 1 {MONTHS_GEN[today.month - 1]} do dziś, po cenie listowej API (ccusage). "
              f"Opłata cennikowa (okres): {_plan_amount(fee, v)}.{_paid_detail(top)}")
    for s in items[1:]:
        val = s["value_usd_micros"]
        detail += (f" {s['plan']}: {usd(val)} wartości API, opłata cennikowa (okres): "
                   f"{_plan_amount(s['fee_usd_micros'], val)}.{_paid_detail(s)}")
    figure = {"value": multiple, "bars": _bars(
        ("opłata cennikowa", fee, f"{num(fee / 1e6, 2)}{NBSP}USD", False),
        ("wartość API", v, usd(v), True))}
    score = 45 + min(35, 15 * math.log10(max(ratio, 1)))
    return _insight("subscription", score, headline, detail, figure,
                    {"period": "30", "grain": "day", "split": "provider", "chart": "subs"})


def _first_last(rows, key) -> dict:
    out = {}
    for r in rows:
        k = key(r)
        first, last = out.get(k, (r["day"], r["day"]))
        out[k] = (min(first, r["day"]), max(last, r["day"]))
    return out


def _new_sources(rows, today: dt.date) -> set[str]:
    """Sources first seen in the last 14 days (not when every source is new)."""
    span = _first_last(rows, lambda r: r["source"])
    cutoff = (today - dt.timedelta(days=13)).isoformat()
    new = {s for s, (f, _) in span.items() if f >= cutoff}
    return set() if len(new) == len(span) else new


def new_source(rows, today: dt.date):
    """A source (Claude Code, Codex, ...) seen for the first time in the last 14 days."""
    span = _first_last(rows, lambda r: r["source"])
    new = [(s, span[s][0]) for s in _new_sources(rows, today)]
    if not new:
        return None
    week = _between(rows, today - dt.timedelta(days=6), today)
    total = sum(map(_cost, week))
    s, first = max(new, key=lambda x: (sum(_cost(r) for r in week if r["source"] == x[0]), x[0]))
    since = [r for r in rows if r["source"] == s]
    c_all = sum(map(_cost, since))
    c_week = sum(_cost(r) for r in week if r["source"] == s)
    name = SOURCE_NAME.get(s, s)
    headline = f"{name} działa od {day_pl(first)} i ma już {usd(c_all)} wartości API"
    detail = (f"To {pct(c_week / total) if total else '0%'} wartości API z ostatnich 7 dni. "
              f"Modele: "
              + ", ".join(sorted({model_name(r['model']) for r in since})) + ".")
    daily = _sum_by(since, lambda r: r["day"])
    figure = {"value": usd(c_all), "spark": _spark(daily, dt.date.fromisoformat(first), today, None)}
    return _insight("new_source", 60, headline, detail, figure,
                    {"period": "7", "grain": "day", "split": "model", "chart": "sankey",
                     "filter": {"source": s}})


def new_models(rows, today: dt.date):
    """Models used for the first time in the last 7 days."""
    span = _first_last(rows, lambda r: r["model"])
    cutoff = (today - dt.timedelta(days=6)).isoformat()
    fresh_sources = _new_sources(rows, today)  # their models have their own card
    old_source_models = {r["model"] for r in rows if r["source"] not in fresh_sources}
    new = [m for m, (f, _) in span.items() if f >= cutoff and m in old_source_models]
    if not new or len(new) == len(span):
        return None
    week = _between(rows, today - dt.timedelta(days=6), today)
    cost = {m: sum(_cost(r) for r in week if r["model"] == m) for m in new}
    ranked = sorted(new, key=lambda m: (-cost[m], m))
    top = ranked[0]
    n = len(new)
    if n == 1:
        headline = f"Nowy model: {model_name(top)}, pierwszy raz {day_pl(span[top][0])}"
    else:
        headline = (f"{n} {plural(n, 'nowy model', 'nowe modele', 'nowych modeli')} "
                    f"w ostatnich 7 dniach; najwięcej wartości: {model_name(top)} "
                    f"({usd(cost[top])})")
    detail = ("Pierwszy dzień użycia: " + ", ".join(
        f"{model_name(m)} {day_short(span[m][0])}" for m in ranked) + "."
        + (" Modele nowego źródła (" + ", ".join(SOURCE_NAME.get(s, s) for s in sorted(fresh_sources))
           + ") są na osobnej karcie." if fresh_sources else ""))
    figure = {"value": str(n), "bars": _bars(
        *[(model_name(m), cost[m], usd(cost[m]), i == 0) for i, m in enumerate(ranked[:3])])}
    week_total = sum(map(_cost, week))
    weight = sum(cost.values()) / week_total if week_total else 0
    return _insight("new_models", 45 + min(10, 2 * n) + min(20, weight * 40), headline, detail, figure,
                    {"period": "7", "grain": "day", "split": "model", "chart": "cost",
                     "name": top})


def stopped_model(rows, today: dt.date):
    """A model with a real share that has not been used for 10 to 60 days."""
    recent = _between(rows, today - dt.timedelta(days=89), today)
    total = sum(map(_cost, recent))
    if total <= 0:
        return None
    span = _first_last(recent, lambda r: r["model"])
    cands = []
    for m, (first, last) in span.items():
        idle = (today - dt.date.fromisoformat(last)).days
        c = sum(_cost(r) for r in recent if r["model"] == m)
        if 10 <= idle <= 60 and c / total >= 0.01:
            cands.append((c, m, first, last, idle))
    if not cands:
        return None
    c, m, first, last, idle = max(cands)
    days_used = len({r["day"] for r in recent if r["model"] == m})
    headline = f"{model_name(m)} ucichł: ostatnio {day_pl(last)}, {idle} dni temu"
    detail = (f"Wcześniej {days_used} {plural(days_used, 'dzień', 'dni', 'dni')} użycia "
              f"od {day_pl(first)}, razem {usd(c)} ({pct(c / total)} wartości z 90 dni).")
    daily = _sum_by([r for r in rows if r["model"] == m], lambda r: r["day"])
    start = dt.date.fromisoformat(first) - dt.timedelta(days=3)
    figure = {"value": f"{idle} dni", "spark": _spark(daily, start, today, last)}
    return _insight("stopped_model", 30, headline, detail, figure,
                    {"period": "30" if idle <= 25 else "all", "grain": "day",
                     "split": "model", "chart": "calendar", "day": last,
                     "filter": {"model": m}})


def machine_split(rows, today: dt.date):
    """Token share per machine this month, and the shift between months."""
    machines = {r["machine"] for r in rows}
    if len(machines) < 2:
        return None
    by_month: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        by_month[r["day"][:7]][r["machine"]] += _tokens(r)
    this = today.isoformat()[:7]
    if this not in by_month:
        return None
    cur = by_month[this]
    total = sum(cur.values())
    if total <= 0:
        return None
    top = max(cur, key=lambda m: (cur[m], m))
    share = cur[top] / total
    months = sorted(by_month)[-6:]
    series = [by_month[mo][top] / max(1, sum(by_month[mo].values())) for mo in months]
    # The latest month in which this machine had under half of the tokens.
    low = [i for i in range(len(months)) if series[i] < 0.5]
    others = sorted((m for m in cur if m != top), key=lambda m: -cur[m])
    rest = ", ".join(f"{m}: {tok(cur[m])} ({pct(cur[m] / total)})" for m in others)
    mon = in_month(today.month)
    if low:
        i = low[-1]
        mo = int(months[i][5:])
        headline = (f"{top}: {pct(share)} tokenów {mon}, a {in_month(mo)} "
                    f"tylko {pct(series[i])}")
        score = 25 + (share - series[i]) * 15
    else:
        headline = f"{top}: {pct(share)} tokenów {mon}"
        score = 20
    detail = ((f"Reszta: {rest}." if rest else "Inne maszyny: brak w tym miesiącu.")
              + " Udział liczę z sumy wszystkich czterech rodzajów tokenów.")
    figure = {"value": pct(share), "spark": {
        "series": [round(s * 1000) / 10 for s in series],
        "labels": [MONTHS_SHORT[int(mo[5:]) - 1] for mo in months],
        "mark": len(months) - 1, "unit": "%"}}
    return _insight("machines", score, headline, detail, figure,
                    {"period": "30", "grain": "day", "split": "machine", "chart": "sankey",
                     "metric": "tokens"})


def _catalog_limit(value: int | None) -> str:
    if value is None:
        return "model bezpłatny"
    amount = (Decimal(value) / MICROS_PER_USD).normalize()
    return f"{amount:f}".replace(".", ",") + NBSP + "USD"


def catalog_changes(conn: sqlite3.Connection, today: dt.date):
    def midnight(day: dt.date) -> str:
        timestamp = dt.datetime.combine(day, dt.time(), ZoneInfo(TIMEZONE)).astimezone(dt.UTC)
        return timestamp.isoformat(timespec="microseconds").replace("+00:00", "Z")

    changes = conn.execute("""
        SELECT c.*, m.name FROM model_catalog_change AS c
        JOIN model_catalog AS m ON m.model = c.model AND m.provider = ?
        WHERE c.seen_at >= ? AND c.seen_at < ?
        ORDER BY c.seen_at DESC, c.model, c.rowid
    """, (CATALOG_PROVIDER, midnight(today - dt.timedelta(days=6)),
          midnight(today + dt.timedelta(days=1)))).fetchall()
    if not changes:
        return None
    details = []
    for row in changes:
        name, kind = row["name"], row["kind"]
        if kind == "added":
            details.append(f"Model {name} dołączył do katalogu.")
        elif kind == "removed":
            details.append(f"Model {name} zniknął z katalogu.")
        elif kind == "price_changed":
            details.append(f"Zmieniła się cena modelu {name}.")
        else:
            before, after = json.loads(row["before"]), json.loads(row["after"])
            action = "zmienił się"
            if before is not None and after is not None:
                action = "wzrósł" if after > before else "spadł"
            details.append(f"Limit modelu {name} {action} ({_catalog_limit(before)} → {_catalog_limit(after)}).")
    return _insight("opencode_go_catalog", 85, "Zmiany w katalogu OpenCode Go", " ".join(details),
                    {"value": str(len(changes))}, {"period": "7", "chart": "cost",
                                                   "filter": {"provider": CATALOG_PROVIDER}})


def insights(conn: sqlite3.Connection, today: dt.date, limit: int = MAX_INSIGHTS) -> list[dict]:
    rows = _load(conn, today)
    found = [catalog_changes(conn, today)]
    if rows:
        found.extend([week_vs_week(rows, today), record_day(rows, today), month_record(rows, today),
                      model_share(rows, today), cache_savings(rows, today),
                      subscription_value(conn, today), new_source(rows, today),
                      new_models(rows, today), stopped_model(rows, today), machine_split(rows, today)])
    found = [i for i in found if i]
    found.sort(key=lambda i: (-i["score"], i["id"]))
    return found[:limit]
