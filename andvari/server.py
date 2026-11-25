"""HTTP server: dashboard page, JSON API, ingest API, hourly ccusage loop.

Run: uvicorn andvari.server:app --port 4195
"""

import asyncio
import datetime as dt
import hmac
import logging
import os
import re
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from . import db, ingest, insights, queries, report

log = logging.getLogger("andvari")
WEB_DIR = Path(os.environ.get("ANDVARI_WEB_DIR") or Path(__file__).parent.parent / "web")
INTERVAL_S = int(os.environ.get("ANDVARI_INTERVAL_S", "3600"))
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
# Writes go one at a time: upsert reads a row, then writes it.
WRITE_LOCK = threading.Lock()


def today() -> dt.date:
    return dt.datetime.now(ZoneInfo(ingest.TIMEZONE)).date()


# --- spaces: whose agent logs the loop reads ----------------------------------

@dataclass(frozen=True)
class Space:
    machine: str
    person: str
    root: Path

    def env(self) -> dict[str, str]:
        """Point ccusage at this space's read-only log folders."""
        return {
            "CLAUDE_CONFIG_DIR": str(self.root / "claude"),
            "CODEX_HOME": str(self.root / "codex"),
            "OPENCODE_DATA_DIR": str(self.root / "opencode"),
            "ANTIGRAVITY_DATA_DIR": str(self.root / "antigravity" / "conversations"),
        }


def spaces() -> list[Space]:
    """ANDVARI_SPACES = "machine:person:/root[,machine:person:/root...]"."""
    out = []
    for item in filter(None, os.environ.get("ANDVARI_SPACES", "").split(",")):
        machine, person, root = item.strip().split(":", 2)
        out.append(Space(machine, person, Path(root)))
    return out


STATUS: dict[str, dict] = {}  # machine -> last run, for /api/status


def run_space(space: Space) -> None:
    """Import logs for one space and record a status for the run."""
    conn = db.connect()
    try:
        started = dt.datetime.now(dt.timezone.utc)
        with WRITE_LOCK:
            runs = ingest.ingest(conn, today=today(), machine_=space.machine,
                                 person_=space.person, env=space.env())
        secs = (dt.datetime.now(dt.timezone.utc) - started).total_seconds()
        since = {source: run.since for source, run in runs.items()}
        errors = {source: run.error for source, run in runs.items() if run.stats is None}
        summary = "  ".join(f"{s}: +{v.inserted} ~{v.updated} ={v.unchanged} frozen {v.frozen}"
                            for s, run in runs.items() if (v := run.stats) is not None)
        log.info("ingest %s done in %.0fs: %s (since by source: %s)",
                 space.machine, secs, summary, since)
        for source, error in errors.items():
            log.warning("ingest %s: %s failed: %s", space.machine, source, error)
        STATUS[space.machine] = {"at": started.isoformat(timespec="seconds"), "ok": not errors,
                                 "since": since, "seconds": round(secs), "summary": summary,
                                 "errors": errors}
    except Exception as e:  # keep the loop alive; the next hour tries again
        log.exception("ingest %s failed", space.machine)
        STATUS[space.machine] = {"at": dt.datetime.now(dt.timezone.utc).isoformat(
            timespec="seconds"), "ok": False, "error": str(e)[:500]}
    finally:
        conn.close()


async def hourly_loop() -> None:
    while True:
        for space in spaces():
            await asyncio.to_thread(run_space, space)
        log.info("hourly loop: next run in %ss", INTERVAL_S)
        await asyncio.sleep(INTERVAL_S)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.connect().close()  # create or migrate the schema before the first request
    task = asyncio.create_task(hourly_loop()) if os.environ.get("ANDVARI_LOOP", "1") == "1" else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="Andvari", lifespan=lifespan, docs_url=None, redoc_url=None)


# --- read API ---------------------------------------------------------------

def _period(days: str, week: bool, conn) -> tuple[dt.date, dt.date]:
    t = today()
    if week:
        return report.period(None, True, t)
    if days == "all":
        return (queries.first_day(conn) or t), t
    if not days.isdigit() or not 1 <= int(days) <= 3660:
        raise HTTPException(422, "days must be 1..3660 or 'all'")
    return report.period(int(days), False, t)


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/usage")
def usage(days: str = "7", week: bool = False):
    """Daily rows, totals and subscription value vs list and paid fees.
    days = N (today included) or 'all'; week=true = Monday to today."""
    conn = db.connect()
    try:
        start, end = _period(days, week, conn)
        return queries.usage(conn, start, end)
    finally:
        conn.close()


@app.get("/api/report", response_class=PlainTextResponse)
def text_report(days: str = "7", week: bool = False):
    """The same text as `andvari report`."""
    conn = db.connect()
    try:
        start, end = _period(days, week, conn)
        return report.render(conn, start, end)
    finally:
        conn.close()


@app.get("/api/insights")
def get_insights():
    """Ranked facts for the page intro (Polish text), computed from the DB."""
    conn = db.connect()
    try:
        t = today()
        return {"today": t.isoformat(), "insights": insights.insights(conn, t)}
    finally:
        conn.close()


@app.get("/api/status")
def status():
    return {"interval_s": INTERVAL_S, "spaces": [
        {"machine": s.machine, "person": s.person, "last": STATUS.get(s.machine)}
        for s in spaces()]}


# --- ingest API (app key) -----------------------------------------------------

class IngestRow(BaseModel):
    day: dt.date
    source: str = Field(pattern=NAME_RE.pattern)
    model: str = Field(min_length=1, max_length=128)
    input: int = Field(ge=0)
    cache_write: int = Field(0, ge=0)
    cache_read: int = Field(0, ge=0)
    output: int = Field(ge=0)
    reasoning: int | None = Field(None, ge=0)
    cost_usd_micros: int | None = Field(None, ge=0)


class IngestBody(BaseModel):
    machine: str = Field(pattern=NAME_RE.pattern)
    person: str = Field(pattern=NAME_RE.pattern)
    rows: list[IngestRow] = Field(max_length=10000)


def _key_ok(authorization: str | None) -> bool:
    path = Path(os.environ.get("ANDVARI_INGEST_KEY_FILE", "/data/secrets/ingest_key"))
    try:
        key = path.read_text().strip()
    except OSError:
        raise HTTPException(503, "ingest key is not set on the server")
    if not key:
        raise HTTPException(503, "ingest key is not set on the server")
    given = (authorization or "").removeprefix("Bearer ").strip()
    return hmac.compare_digest(given.encode(), key.encode())


@app.post("/api/ingest")
def ingest_rows(body: IngestBody, authorization: str | None = Header(None)):
    """Upsert daily rows from another app or machine. Idempotent: the same rows
    again change nothing. Same frozen-price rule as the ccusage ingest."""
    if not _key_ok(authorization):
        raise HTTPException(401, "bad app key")
    if body.machine in {s.machine for s in spaces()}:
        raise HTTPException(409, f"machine {body.machine!r} is read by the server itself")
    rows = [ingest.Row(r.day.isoformat(), r.source, r.model, r.input, r.cache_write,
                       r.cache_read, r.output, r.reasoning, r.cost_usd_micros)
            for r in body.rows]
    conn = db.connect()
    try:
        with WRITE_LOCK:
            s = ingest.upsert(conn, rows, today(), body.machine, body.person)
    finally:
        conn.close()
    return {"inserted": s.inserted, "updated": s.updated,
            "unchanged": s.unchanged, "frozen": s.frozen}


# --- page ---------------------------------------------------------------------

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
