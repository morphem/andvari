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


def _pln_grosze(usd_micros: int, pln_per_usd_micros: int | None) -> int | None:
    if pln_per_usd_micros is None:
        return None
    return round(usd_micros * pln_per_usd_micros / 10_000_000_000)


def credit_balances(conn: sqlite3.Connection, as_of: dt.date) -> list[dict]:
    """Return credit pools started on or before as_of with cumulative spend and balance."""
    pools = conn.execute(
        "SELECT provider, name, total_usd_micros, adjustment_usd_micros,"
        " started_on, expires_on, pln_per_usd_micros, note"
        " FROM credit_pool WHERE started_on <= ?"
        " ORDER BY expires_on, provider, name",
        (as_of.isoformat(),)).fetchall()
    out = []
    for p in pools:
        spent = conn.execute(
            "SELECT COALESCE(SUM(cost_usd_micros), 0) used,"
            " COUNT(*) - COUNT(cost_usd_micros) unpriced"
            " FROM usage_daily"
            " WHERE provider = ? AND billing_mode = 'credit'"
            " AND day BETWEEN ? AND ?",
            (p["provider"], p["started_on"], p["expires_on"])).fetchone()
        total = p["total_usd_micros"]
        ledger_used = spent["used"]
        adjustment = p["adjustment_usd_micros"]
        used = max(0, ledger_used + adjustment)
        remaining = max(0, total - used)
        used_pct = round(min(100.0, 100.0 * used / total), 2) if total > 0 else 0.0
        remaining_pct = round(max(0.0, 100.0 - used_pct), 2)
        started = dt.date.fromisoformat(p["started_on"])
        expires = dt.date.fromisoformat(p["expires_on"])
        days_total = max(0, (expires - started).days)
        days_left = max(0, (expires - as_of).days)
        expired = as_of > expires
        rate = p["pln_per_usd_micros"]
        out.append({
            "provider": p["provider"],
            "name": p["name"],
            "total_usd_micros": total,
            "ledger_used_usd_micros": ledger_used,
            "adjustment_usd_micros": adjustment,
            "used_usd_micros": used,
            "remaining_usd_micros": remaining,
            "used_pct": used_pct,
            "remaining_pct": remaining_pct,
            "started_on": p["started_on"],
            "expires_on": p["expires_on"],
            "days_total": days_total,
            "days_left": days_left,
            "expired": expired,
            "unpriced_rows": spent["unpriced"],
            "pln_per_usd_micros": rate,
            "total_pln_grosze": _pln_grosze(total, rate),
            "used_pln_grosze": _pln_grosze(used, rate),
            "remaining_pln_grosze": _pln_grosze(remaining, rate),
            "note": p["note"],
        })
    return out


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
    creds = credit_balances(conn, end)
    if creds:
        lines.append("")
        lines.append("Credits: cumulative spend in credit period vs pool")
        for c in creds:
            pln = (f" ({c['remaining_pln_grosze'] / 100:,.2f} PLN)"
                   if c["remaining_pln_grosze"] is not None else "")
            expiry = (f"expired {c['expires_on']}" if c["expired"]
                      else f"expires {c['expires_on']} ({c['days_left']}d left)")
            note = " *" if c["unpriced_rows"] else ""
            lines.append(
                f"  {c['name']:<24} left {_usd(c['remaining_usd_micros']):>9}{pln}"
                f"  used {_usd(c['used_usd_micros']):>9} / {_usd(c['total_usd_micros']):>9}"
                f" ({c['used_pct']:.1f}%)  {expiry}{note}")
    lines.append("")
    lines.append("reason = reasoning tokens, a part of output (Codex only). "
                 "n/a = no price in ccusage; * = some rows have no price.")
    return "\n".join(lines)
