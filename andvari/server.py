"""HTTP server: dashboard page, JSON API, ingest API, hourly ccusage loop.

Run: uvicorn andvari.server:app --port 4195
"""

import asyncio
import datetime as dt
import hmac
import json
import logging
import os
import re
import threading
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import AfterValidator, BaseModel, Field, ValidationError, field_validator, model_validator

from . import activity, advisor, db, ingest, insights, model_catalog, queries, report, review

log = logging.getLogger("andvari")
WEB_DIR = Path(os.environ.get("ANDVARI_WEB_DIR") or Path(__file__).parent.parent / "web")
INTERVAL_S = int(os.environ.get("ANDVARI_INTERVAL_S", "3600"))
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
UTC_TIMESTAMP_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                              r"(?:\.[0-9]{1,6})?(?:Z|\+00:00)")
# Writes go one at a time: upsert reads a row, then writes it.
WRITE_LOCK = threading.Lock()


def today() -> dt.date:
    return dt.datetime.now(ZoneInfo(ingest.TIMEZONE)).date()


def _utc_text(timestamp: dt.datetime) -> str:
    return timestamp.isoformat(timespec="microseconds").replace("+00:00", "Z")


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
            try:
                activity.ingest_space(conn, space.machine, space.person, space.root)
            except Exception:
                log.exception("activity scan %s failed", space.machine)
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


def refresh_catalog(startup: bool) -> None:
    try:
        conn = db.connect()
        try:
            model_catalog.refresh(conn, dt.datetime.now(dt.UTC), startup=startup)
        finally:
            conn.close()
    except Exception:
        log.exception("OpenCode Go catalog update failed")


async def hourly_loop() -> None:
    startup = True
    while True:
        await asyncio.to_thread(refresh_catalog, startup)
        startup = False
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


@app.get("/api/quota")
def get_quota():
    """Read the latest stored quota windows."""
    conn = db.connect()
    try:
        rows = conn.execute("""
            SELECT * FROM quota_window
            ORDER BY CASE provider WHEN 'anthropic' THEN 1 WHEN 'openai' THEN 2
                                   WHEN 'google' THEN 3 ELSE 4 END,
                     provider, pool, window_min, machine, person
        """)
        return {"windows": [dict(row) for row in rows], "now": _utc_text(dt.datetime.now(dt.UTC))}
    finally:
        conn.close()


@app.get("/api/now")
def get_now():
    """Return the state and rank of each quota pool."""
    conn = db.connect()
    try:
        conn.execute("BEGIN")
        windows = [dict(row) for row in conn.execute("SELECT * FROM quota_window ORDER BY machine, person")]
        credits = [dict(row) for row in conn.execute("SELECT * FROM quota_credit ORDER BY machine, person")]
        models = [dict(row) for row in conn.execute("SELECT * FROM model_catalog WHERE removed_at IS NULL")]
        grants = [dict(row) for row in conn.execute("SELECT * FROM reset_grant ORDER BY machine, person")]
        return advisor.advise(windows, credits, models, dt.datetime.now(dt.UTC), grants)
    finally:
        conn.close()


@app.get("/api/quota/events")
def get_quota_events():
    """Return recent quota resets, current reset credits and recorded signals."""
    now = dt.datetime.now(dt.UTC)
    conn = db.connect()
    try:
        conn.execute("BEGIN")
        resets = conn.execute("""
            SELECT * FROM quota_reset WHERE detected_at BETWEEN ? AND ?
            ORDER BY detected_at DESC, rowid DESC
        """, (_utc_text(now - dt.timedelta(days=60)), _utc_text(now)))
        credits = conn.execute("SELECT * FROM quota_credit ORDER BY provider, pool, machine, person")
        signals = conn.execute("SELECT * FROM quota_signal ORDER BY provider, name, machine, person")
        return {"resets": [dict(row) for row in resets], "credits": [dict(row) for row in credits],
                "signals": [dict(row) for row in signals]}
    finally:
        conn.close()


@app.get("/api/credits")
def get_credits():
    """Return credit pools with cumulative spend and remaining balance."""
    conn = db.connect()
    try:
        t = today()
        return {"today": t.isoformat(), "credits": queries.credits(conn, t)}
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


@app.get("/api/review")
def get_review(year: str | None = None):
    """Year in Review summary for the one-slider infographic tab."""
    if year is not None and year != "all" and not (len(year) == 4 and year.isdigit()):
        raise HTTPException(422, "year must be YYYY or 'all'")
    conn = db.connect()
    try:
        return review.year_review(conn, today(), year=year)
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


class ActivityDayIn(BaseModel):
    day: dt.date
    source: str = Field(pattern=NAME_RE.pattern)
    sessions_main: int = Field(0, ge=0)
    sessions_sub: int = Field(0, ge=0)
    prompts: int = Field(0, ge=0)
    steps: int = Field(0, ge=0)
    tool_calls: int = Field(0, ge=0)
    tool_errors: int = Field(0, ge=0)


class ActivityToolIn(BaseModel):
    day: dt.date
    source: str = Field(pattern=NAME_RE.pattern)
    tool: str = Field(min_length=1, max_length=64)
    calls: int = Field(0, ge=0)
    errors: int = Field(0, ge=0)


class ActivityIngestBody(BaseModel):
    machine: str = Field(pattern=NAME_RE.pattern)
    person: str = Field(pattern=NAME_RE.pattern)
    sources: list[str] | None = None
    days: list[ActivityDayIn] = Field(default_factory=list, max_length=20000)
    tools: list[ActivityToolIn] = Field(default_factory=list, max_length=50000)


@app.post("/api/activity/ingest")
def ingest_activity(body: ActivityIngestBody, authorization: str | None = Header(None)):
    """Replace activity metrics for a remote machine and person."""
    if not _key_ok(authorization):
        raise HTTPException(401, "bad app key")
    if body.machine in {s.machine for s in spaces()}:
        raise HTTPException(409, f"machine {body.machine!r} is read by the server itself")
    day_rows = [
        activity.ActivityDay(r.day.isoformat(), r.source, r.sessions_main, r.sessions_sub,
                             r.prompts, r.steps, r.tool_calls, r.tool_errors)
        for r in body.days
    ]
    tool_rows = [
        activity.ActivityTool(r.day.isoformat(), r.source, r.tool, r.calls, r.errors)
        for r in body.tools
    ]
    conn = db.connect()
    try:
        with WRITE_LOCK:
            res = activity.upsert(
                conn, day_rows, tool_rows, body.machine, body.person,
                sources=set(body.sources) if body.sources else None,
            )
    finally:
        conn.close()
    return res


# --- quota ingest (separate key) ---------------------------------------------

def _quota_utc_timestamp(value: str) -> str:
    if UTC_TIMESTAMP_RE.fullmatch(value):
        try:
            return _utc_text(dt.datetime.fromisoformat(value))
        except ValueError:
            pass
    raise ValueError("Use an ISO-8601 date and time in UTC.")


QuotaTimestamp = Annotated[str, AfterValidator(_quota_utc_timestamp)]


def _grant_expiry(value: str) -> str:
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return dt.date.fromisoformat(value).isoformat()
        if "T" in value or " " in value:
            stamp = dt.datetime.fromisoformat(value)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=ZoneInfo(ingest.TIMEZONE))
            return _utc_text(stamp.astimezone(dt.UTC))
    except (ValueError, OverflowError):
        pass
    raise ValueError("Use an ISO-8601 expiry date or date and time.")


GrantExpiry = Annotated[str, AfterValidator(_grant_expiry)]
GrantKind = Literal["full", "weekly", "5h"]
GrantId = Annotated[str, Field(min_length=1, max_length=128)]
QuotaName = Annotated[str, Field(pattern=NAME_RE.pattern)]
MANUAL_GRANT_TITLES = {"full": "Full reset", "weekly": "Weekly reset", "5h": "5-hour reset"}


class CodexGrant(BaseModel):
    provider: Literal["openai"] = "openai"
    pool: Literal["codex"] = "codex"
    grant_id: GrantId
    kind: GrantKind
    model: None = None
    title: str = Field(min_length=1, max_length=200)
    status: str = Field(pattern=NAME_RE.pattern)
    granted_at: QuotaTimestamp | None = None
    expires_at: GrantExpiry
    redeemed_at: QuotaTimestamp | None = None

    def row(self) -> dict:
        return {**self.model_dump(), "expires_precision": "date" if len(self.expires_at) == 10 else "datetime"}


class QuotaWindow(BaseModel):
    provider: str = Field(pattern=NAME_RE.pattern)
    pool: str = Field(pattern=NAME_RE.pattern)
    window_min: int = Field(gt=0, le=2**63 - 1, strict=True)
    used_pct: float = Field(ge=0, le=100, strict=True, allow_inf_nan=False)
    resets_at: QuotaTimestamp | None = None
    observed_at: QuotaTimestamp
    source: str = Field(pattern=NAME_RE.pattern)
    plan_label: str | None = Field(None, min_length=1, max_length=128)
    status: Literal["ok", "rate-limited"] | None = None


class QuotaCredit(BaseModel):
    provider: str = Field(pattern=NAME_RE.pattern)
    pool: str = Field(pattern=NAME_RE.pattern)
    available: int = Field(ge=0, le=2**63 - 1, strict=True)
    applicable: int = Field(ge=0, le=2**63 - 1, strict=True)
    observed_at: QuotaTimestamp
    source: str = Field(pattern=NAME_RE.pattern)


class QuotaSignal(BaseModel):
    provider: str = Field(pattern=NAME_RE.pattern)
    name: str = Field(min_length=1, max_length=128)
    value_json: str = Field(max_length=2000)
    observed_at: QuotaTimestamp

    @field_validator("value_json")
    @classmethod
    def valid_json(cls, value: str) -> str:
        try:
            json.dumps(json.loads(value), allow_nan=False)
        except (ValueError, RecursionError):
            raise ValueError("Use valid JSON for the signal value.") from None
        return value


class QuotaBody(BaseModel):
    machine: str = Field(pattern=NAME_RE.pattern)
    person: str = Field(pattern=NAME_RE.pattern)
    windows: list[QuotaWindow] = Field(max_length=10000)
    credits: list[QuotaCredit] = Field(default_factory=list, max_length=10000)
    signals: list[QuotaSignal] = Field(default_factory=list, max_length=10000)
    grants: list[CodexGrant] | None = Field(None, max_length=10000)
    grants_observed_at: QuotaTimestamp | None = None

    @model_validator(mode="after")
    def check_grant_snapshot(self):
        if self.grants is None and self.grants_observed_at is not None:
            raise ValueError("Provide the grants list with its observation time.")
        if self.grants and len({grant.grant_id for grant in self.grants}) != len(self.grants):
            raise ValueError("Use each grant ID once per list.")
        return self


class ManualGrantScope(BaseModel):
    machine: QuotaName = "lab-host"
    person: QuotaName = "owner"


class ManualGrantAdd(ManualGrantScope):
    action: Literal["add"]
    provider: Literal["anthropic"]
    pool: QuotaName
    kind: GrantKind
    model: QuotaName | None = None
    expires_at: GrantExpiry


class ManualGrantUpdate(ManualGrantScope):
    action: Literal["used", "remove"]
    grant_id: GrantId


def _require_quota_key(x_quota_key: str | None = Header(None), x_api_key: str | None = Header(None)):
    path = Path(os.environ.get("ANDVARI_QUOTA_KEY_FILE", "/data/secrets/quota_key"))
    try:
        key = path.read_text().strip()
    except (OSError, UnicodeError):
        key = ""
    if not key:
        raise HTTPException(503, "The server has no quota key.")
    given = x_quota_key if x_quota_key is not None else x_api_key
    if not hmac.compare_digest((given or "").encode(), key.encode()):
        raise HTTPException(401, "Invalid quota key.")


async def _quota_body(request: Request) -> QuotaBody:
    try:
        return QuotaBody.model_validate_json(await request.body())
    except ValidationError as error:
        # An invalid number such as Infinity must not appear in the JSON error response.
        raise HTTPException(422, error.errors(include_url=False, include_context=False,
                                              include_input=False)) from None


@app.post("/api/quota/ingest", dependencies=[Depends(_require_quota_key)])
def ingest_quota(body: QuotaBody = Depends(_quota_body)):
    snapshot_time = body.grants_observed_at
    if body.grants is not None and snapshot_time is None:
        snapshot_time = _utc_text(dt.datetime.now(dt.UTC))
    conn = db.connect()
    try:
        with WRITE_LOCK:
            accepted = db.upsert_quota(conn, body.machine, body.person,
                                       [window.model_dump() for window in body.windows],
                                       (credit.model_dump() for credit in body.credits),
                                       (signal.model_dump() for signal in body.signals),
                                       (grant.row() for grant in body.grants or []),
                                       snapshot_time)
        return {"accepted": accepted}
    finally:
        conn.close()


@app.get("/api/quota/grants", dependencies=[Depends(_require_quota_key)])
def list_grants(machine: Annotated[str, Query(pattern=NAME_RE.pattern)] = "lab-host",
                person: Annotated[str, Query(pattern=NAME_RE.pattern)] = "owner"):
    conn = db.connect()
    try:
        rows = conn.execute("""
            SELECT * FROM reset_grant WHERE machine = ? AND person = ?
            ORDER BY expires_at, provider, grant_id
            """, (machine, person))
        return {"grants": [dict(row) for row in rows]}
    finally:
        conn.close()


@app.post("/api/quota/grants", dependencies=[Depends(_require_quota_key)])
def change_grant(body: Annotated[ManualGrantAdd | ManualGrantUpdate, Body(discriminator="action")]):
    conn = db.connect()
    try:
        with WRITE_LOCK, conn:
            now = _utc_text(dt.datetime.now(dt.UTC))
            if isinstance(body, ManualGrantAdd):
                row = body.model_dump(exclude={"action"})
                row.update(grant_id=f"manual-{uuid.uuid4()}", status="available", source="manual",
                           title=MANUAL_GRANT_TITLES[body.kind], granted_at=now, observed_at=now,
                           redeemed_at=None, expires_precision="date" if len(body.expires_at) == 10 else "datetime")
                db.save_grant(conn, row)
                return {"grant_id": row["grant_id"], "status": row["status"]}

            key = body.model_dump(exclude={"action"})
            scope = "machine = :machine AND person = :person AND grant_id = :grant_id AND source = 'manual'"
            if body.action == "remove":
                cursor = conn.execute("DELETE FROM reset_grant WHERE " + scope, key)
                status = "removed"
            else:
                cursor = conn.execute("""
                    UPDATE reset_grant SET status = 'redeemed',
                        observed_at = CASE WHEN redeemed_at IS NULL THEN :now ELSE observed_at END,
                        redeemed_at = coalesce(redeemed_at, :now)
                    WHERE """ + scope, {**key, "now": now})
                status = "redeemed"
            if not cursor.rowcount:
                raise HTTPException(404, "Manual grant not found.")
            return {"grant_id": body.grant_id, "status": status}
    finally:
        conn.close()


# --- page ---------------------------------------------------------------------

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
