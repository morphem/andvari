"""Read side for the JSON API: daily rows, totals, value vs plan fee."""

import datetime as dt
import sqlite3

from .report import credit_balances, plan_fees

TOKENS = ("input", "cache_write", "cache_read", "output", "reasoning")


def first_day(conn: sqlite3.Connection) -> dt.date | None:
    row = conn.execute("SELECT MIN(day) FROM usage_daily").fetchone()
    return dt.date.fromisoformat(row[0]) if row[0] else None


def usage(conn: sqlite3.Connection, start: dt.date, end: dt.date) -> dict:
    """Everything the page needs for one period. Rows stay at daily grain
    (day, source, provider, model); the page groups them."""
    span = (start.isoformat(), end.isoformat())
    rows = [dict(r) for r in conn.execute(
        "SELECT day, machine, person, source, provider, model, billing_mode,"
        " input, cache_write, cache_read, output, reasoning, cost_usd_micros"
        " FROM usage_daily WHERE day BETWEEN ? AND ?"
        " ORDER BY day, source, provider, model", span)]
    t = conn.execute(
        "SELECT SUM(input) input, SUM(cache_write) cache_write, SUM(cache_read) cache_read,"
        " SUM(output) output, SUM(reasoning) reasoning, SUM(cost_usd_micros) cost_usd_micros,"
        " COUNT(*) - COUNT(cost_usd_micros) unpriced_rows"
        " FROM usage_daily WHERE day BETWEEN ? AND ?", span).fetchone()
    totals = {k: t[k] or 0 for k in t.keys()}

    return {
        "start": start.isoformat(), "end": end.isoformat(),
        "totals": totals, "rows": rows, "subscriptions": subscriptions(conn, start, end),
    }


def subscriptions(conn: sqlite3.Connection, start: dt.date, end: dt.date) -> list[dict]:
    """Return the subscription value and the pro-rated plan fees per provider."""
    value = {r["provider"]: r for r in conn.execute(
        "SELECT provider, SUM(cost_usd_micros) value, COUNT(*) - COUNT(cost_usd_micros) unpriced"
        " FROM usage_daily WHERE day BETWEEN ? AND ? AND billing_mode='subscription'"
        " GROUP BY provider", (start.isoformat(), end.isoformat()))}
    fees = plan_fees(conn, start, end)
    plans = {}
    for p in conn.execute("SELECT provider, name, fee_usd_micros, valid_from, note FROM plan"
                          " ORDER BY valid_from"):
        if p["valid_from"] <= end.isoformat():
            plans[p["provider"]] = dict(p)  # the latest plan per provider
    out = []
    for provider in sorted(set(value) | set(fees)):
        v = value.get(provider)
        fee = fees.get(provider)
        out.append({
            "provider": provider,
            "plan": plans.get(provider, {}).get("name"),
            "plan_fee_month_usd_micros": plans.get(provider, {}).get("fee_usd_micros"),
            "plan_note": plans.get(provider, {}).get("note"),
            "value_usd_micros": (v["value"] or 0) if v else 0,
            "fee_usd_micros": fee.fee_usd_micros if fee else None,
            "paid_usd_micros": fee.paid_usd_micros if fee else None,
            "value_is_lower_bound": bool(v and v["unpriced"]),
        })
    return out


def credits(conn: sqlite3.Connection, today: dt.date) -> list[dict]:
    """Return active credit pools with cumulative spend and remaining balance."""
    return credit_balances(conn, today)
