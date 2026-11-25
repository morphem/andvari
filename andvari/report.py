"""Plain-text report: tokens and cost per day, source and model."""

import datetime as dt
import sqlite3
from collections import defaultdict
from dataclasses import dataclass

DAYS_PER_MONTH = 365 / 12


def _n(v: int | None) -> str:
    """Compact token count: 1234 -> 1.2K, 2_100_000_000 -> 2.10B."""
    if v is None:
        return "-"
    for limit, suffix, fmt in ((1e9, "B", "{:.2f}"), (1e6, "M", "{:.1f}"), (1e3, "K", "{:.1f}")):
        if abs(v) >= limit:
            return fmt.format(v / limit) + suffix
    return str(v)


def _usd(micros: int | None) -> str:
    return "n/a" if micros is None else f"${micros / 1e6:,.2f}"


def period(days: int | None, week: bool, today: dt.date) -> tuple[dt.date, dt.date]:
    if week:
        return today - dt.timedelta(days=today.weekday()), today
    n = days or 7
    return today - dt.timedelta(days=n - 1), today


@dataclass(frozen=True)
class PlanFee:
    fee_usd_micros: int
    paid_usd_micros: int | None


def plan_fees(conn: sqlite3.Connection, start: dt.date, end: dt.date) -> dict[str, PlanFee]:
    """Pro-rate list and paid fees by day. Use list fees on days with no paid fee."""
    plans = conn.execute(
        "SELECT provider, name, fee_usd_micros, paid_usd_micros, valid_from FROM plan"
        " ORDER BY valid_from").fetchall()
    list_total: dict[str, int] = defaultdict(int)
    paid_delta: dict[str, int] = defaultdict(int)
    day = start
    while day <= end:
        iso = day.isoformat()
        current = {}
        for p in plans:  # the latest valid_from <= day wins
            if p["valid_from"] <= iso:
                current[(p["provider"], p["name"])] = p
        for (provider, _), p in current.items():
            fee, paid = p["fee_usd_micros"], p["paid_usd_micros"]
            list_total[provider] += fee
            if paid is not None:
                paid_delta[provider] += paid - fee
        day += dt.timedelta(days=1)
    return {provider: PlanFee(
        round(fee / DAYS_PER_MONTH),
        round((fee + paid_delta[provider]) / DAYS_PER_MONTH) if provider in paid_delta else None,
    ) for provider, fee in list_total.items()}


def render(conn: sqlite3.Connection, start: dt.date, end: dt.date) -> str:
    rows = conn.execute(
        "SELECT day, source, model, SUM(input) i, SUM(cache_write) cw,"
        " SUM(cache_read) cr, SUM(output) o, SUM(reasoning) r,"
        " SUM(cost_usd_micros) c, COUNT(cost_usd_micros) priced, COUNT(*) n"
        " FROM usage_daily WHERE day BETWEEN ? AND ?"
        " GROUP BY day, source, model ORDER BY day, source, model",
        (start.isoformat(), end.isoformat())).fetchall()

    head = ("day", "source", "model", "input", "cache_w", "cache_r", "output", "reason", "cost")
    table = [head]
    for r in rows:
        cost = _usd(r["c"]) if r["priced"] == r["n"] else _usd(r["c"]) + "*"
        if r["priced"] == 0:
            cost = "n/a"
        table.append((r["day"], r["source"], r["model"], _n(r["i"]), _n(r["cw"]),
                      _n(r["cr"]), _n(r["o"]), _n(r["r"]), cost))
    tot = conn.execute(
        "SELECT SUM(input) i, SUM(cache_write) cw, SUM(cache_read) cr, SUM(output) o,"
        " SUM(reasoning) r, SUM(cost_usd_micros) c FROM usage_daily"
        " WHERE day BETWEEN ? AND ?", (start.isoformat(), end.isoformat())).fetchone()
    table.append(("TOTAL", "", "", _n(tot["i"]), _n(tot["cw"]), _n(tot["cr"]),
                  _n(tot["o"]), _n(tot["r"]), _usd(tot["c"] or 0)))

    widths = [max(len(str(row[i])) for row in table) for i in range(len(head))]
    left = 3  # first three columns are text
    lines = [f"Andvari usage {start} .. {end} (cost = value at API list price, ccusage)"]
    for k, row in enumerate(table):
        cells = [str(c).ljust(w) if i < left else str(c).rjust(w)
                 for i, (c, w) in enumerate(zip(row, widths))]
        if k == len(table) - 1:
            lines.append("-" * len("  ".join(cells)))
        lines.append("  ".join(cells))
        if k == 0:
            lines.append("-" * len("  ".join(cells)))

    # Subscription value vs plan fee, per provider.
    value = {r["provider"]: r["c"] for r in conn.execute(
        "SELECT provider, SUM(cost_usd_micros) c, COUNT(cost_usd_micros) p, COUNT(*) n"
        " FROM usage_daily WHERE day BETWEEN ? AND ? AND billing_mode='subscription'"
        " GROUP BY provider", (start.isoformat(), end.isoformat()))}
    unpriced = {r["provider"] for r in conn.execute(
        "SELECT DISTINCT provider FROM usage_daily WHERE day BETWEEN ? AND ?"
        " AND billing_mode='subscription' AND cost_usd_micros IS NULL",
        (start.isoformat(), end.isoformat()))}
    fees = plan_fees(conn, start, end)
    lines.append("")
    lines.append("Subscriptions: value at API list price vs list and paid fees pro-rated to the period")
    for provider in sorted(set(value) | set(fees)):
        v = value.get(provider)
        plan = fees.get(provider)
        fee = plan.fee_usd_micros if plan else None
        paid = plan.paid_usd_micros if plan else None
        note = "  (some models have no price: value is a lower bound)" if provider in unpriced else ""
        ratio = f"  x{(v or 0) / fee:.1f}" if fee else ""
        actual = ""
        if paid is not None and paid != fee:
            actual = f"  paid {_usd(paid):>8}" + (f"  x{(v or 0) / paid:.1f}" if paid else "")
        lines.append(f"  {provider:<12} value {_usd(v or 0):>10}  list fee {_usd(fee):>8}"
                     f"{ratio}{actual}{note}")
    lines.append("")
    lines.append("reason = reasoning tokens, a part of output (Codex only). "
                 "n/a = no price in ccusage; * = some rows have no price.")
    return "\n".join(lines)
