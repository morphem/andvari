"""Command line for usage and reset grants."""

import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.parse
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, ingest, report
from .quota_collector import quota_key_path, quota_request, quota_url


def today() -> dt.date:
    return dt.datetime.now(ZoneInfo(ingest.TIMEZONE)).date()


def _grant(args: argparse.Namespace) -> None:
    identity = {"machine": os.environ.get("ANDVARI_MACHINE", "lab-host"),
                "person": os.environ.get("ANDVARI_PERSON", "owner")}
    url = quota_url().rstrip("/").removesuffix("/api/quota/ingest") + "/api/quota/grants"
    body = {"action": args.action, **identity}
    if args.action == "add":
        body.update(provider=args.provider, pool=args.pool, kind=args.kind, model=args.model,
                    expires_at=args.expires)
    elif args.action == "list":
        url += "?" + urllib.parse.urlencode(identity)
        body = None
    else:
        body["grant_id"] = args.grant_id
    try:
        key = quota_key_path(Path.home()).read_text().strip()
        if not key:
            raise ValueError("Empty quota key.")
        with quota_request(url, key, body) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        raise SystemExit(f"Andvari returned HTTP {error.code}.") from None
    except (OSError, ValueError):
        raise SystemExit("Cannot read the quota API. Check the URL and key file.") from None

    if args.action == "list":
        print("ID  Provider/Pool  Kind  Model  Status  Expires  Source")
        for row in result["grants"]:
            print(row["grant_id"], f"{row['provider']}/{row['pool']}", row["kind"], row["model"] or "-",
                  row["status"], row["expires_at"], row["source"], sep="  ")
    else:
        print(result["grant_id"], result["status"])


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

    grant = sub.add_parser("grant", help="manage reset grants in Andvari")
    actions = grant.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="record a manual Anthropic grant")
    add.add_argument("--provider", required=True, choices=["anthropic"])
    add.add_argument("--pool", required=True)
    add.add_argument("--kind", required=True, choices=["full", "weekly", "5h"])
    add.add_argument("--model")
    add.add_argument("--expires", required=True, help="ISO-8601 date or date and time")
    actions.add_parser("list", help="list stored grants")
    for action, help_text in (("used", "record a manual redemption"), ("remove", "remove a manual grant")):
        actions.add_parser(action, help=help_text).add_argument("grant_id", metavar="ID")

    args = p.parse_args(argv)
    if args.cmd == "grant":
        _grant(args)
        return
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
