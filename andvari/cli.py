"""Command line: andvari ingest | andvari report."""

import argparse
import datetime as dt
import sys
from zoneinfo import ZoneInfo

from . import db, ingest, report


def today() -> dt.date:
    return dt.datetime.now(ZoneInfo(ingest.TIMEZONE)).date()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="andvari", description="LLM usage ledger.")
    sub = p.add_subparsers(dest="cmd", required=True)

    pi = sub.add_parser("ingest", help="read ccusage and upsert daily rows")
    g = pi.add_mutually_exclusive_group()
    g.add_argument("--since", metavar="YYYY-MM-DD", help="first day to read")
    g.add_argument("--backfill", action="store_true", help="read all history on disk")

    pr = sub.add_parser("report", help="print tokens and cost per day")
    g = pr.add_mutually_exclusive_group()
    g.add_argument("--week", action="store_true", help="this week, Monday to today")
    g.add_argument("--days", type=int, metavar="N", help="last N days, today included (default 7)")

    args = p.parse_args(argv)
    conn = db.connect()
    t = today()
    if args.cmd == "ingest":
        failed = False
        for source, run in ingest.ingest(conn, args.since, t, backfill=args.backfill).items():
            if run.stats is None:
                print(f"{source}: import failed: {run.error}", file=sys.stderr)
                failed = True
                continue
            s = run.stats
            print(f"{source:<11} inserted {s.inserted}  updated {s.updated}"
                  f"  unchanged {s.unchanged}  frozen {s.frozen}")
        print(f"db: {db.db_path()}")
        if failed:
            raise SystemExit(1)
    else:
        start, end = report.period(args.days, args.week, t)
        print(report.render(conn, start, end))


if __name__ == "__main__":
    main()
