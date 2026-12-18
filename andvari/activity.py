"""Read-only activity metrics scanner (sessions, prompts, steps, tools).

Tokens and costs stay in usage_daily (via ccusage). This module only counts
session, step and tool metadata from local agent logs so the Year in Review
view can report sessions, prompts, agent steps, tool reliability and top tools.
No prompt text or file contents are stored.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from . import ingest

log = logging.getLogger("andvari")

TZ = ZoneInfo(ingest.TIMEZONE)

TOOL_ALIASES: dict[str, str] = {
    "bash": "bash",
    "exec": "shell",
    "shell": "shell",
    "shell_command": "shell",
    "exec_command": "shell",
    "run_command": "shell",
    "write_stdin": "shell",
    "read": "read",
    "read_file": "read",
    "view_file": "read",
    "view_file_outline": "read",
    "view_code_item": "read",
    "edit": "edit",
    "multiedit": "edit",
    "edit_file": "edit",
    "apply_patch": "edit",
    "replace_file_content": "edit",
    "multi_replace_file_content": "edit",
    "write": "write",
    "write_file": "write",
    "write_to_file": "write",
    "grep": "grep",
    "grep_search": "grep",
    "glob": "glob",
    "find_by_name": "glob",
    "list_dir": "glob",
    "webfetch": "web",
    "websearch": "web",
    "search_web": "web",
    "read_url_content": "web",
    "task": "agent",
    "agent": "agent",
    "invoke_subagent": "agent",
    "todowrite": "todo",
    "update_plan": "todo",
    "update_steps": "todo",
}


@dataclass(frozen=True)
class ActivityDay:
    day: str
    source: str
    sessions_main: int
    sessions_sub: int
    prompts: int
    steps: int
    tool_calls: int
    tool_errors: int


@dataclass(frozen=True)
class ActivityTool:
    day: str
    source: str
    tool: str
    calls: int
    errors: int


def normalize_tool(name: str | None) -> str:
    if not name:
        return "other"
    raw = name.strip()
    if not raw:
        return "other"
    low = raw.lower()
    if low in TOOL_ALIASES:
        return TOOL_ALIASES[low]
    if low.startswith("mcp__"):
        parts = low.split("__")
        return f"mcp:{parts[1]}"[:48] if len(parts) >= 2 else low[:48]
    return low[:48]


def _day_from_iso(value: str | None) -> str | None:
    if not value or not isinstance(value, str):
        return None
    try:
        ts = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=dt.UTC)
        return ts.astimezone(TZ).date().isoformat()
    except ValueError:
        return None


def _day_from_ms(ms: int | float | None) -> str | None:
    if not ms:
        return None
    try:
        return dt.datetime.fromtimestamp(float(ms) / 1000.0, dt.UTC).astimezone(TZ).date().isoformat()
    except (OSError, OverflowError, ValueError):
        return None


def _day_from_mtime(path: Path) -> str:
    return dt.datetime.fromtimestamp(path.stat().st_mtime, dt.UTC).astimezone(TZ).date().isoformat()


def _bucket_factory() -> dict[str, int]:
    return {
        "sessions_main": 0,
        "sessions_sub": 0,
        "prompts": 0,
        "steps": 0,
        "tool_calls": 0,
        "tool_errors": 0,
    }


def _pack(source: str, days: dict[str, dict[str, int]],
          tools: dict[tuple[str, str], list[int]]) -> tuple[list[ActivityDay], list[ActivityTool]]:
    day_rows = [
        ActivityDay(
            day=day,
            source=source,
            sessions_main=b["sessions_main"],
            sessions_sub=b["sessions_sub"],
            prompts=b["prompts"],
            steps=b["steps"],
            tool_calls=b["tool_calls"],
            tool_errors=b["tool_errors"],
        )
        for day, b in sorted(days.items())
        if any(b.values())
    ]
    tool_rows = [
        ActivityTool(day=day, source=source, tool=tool, calls=c, errors=e)
        for (day, tool), (c, e) in sorted(tools.items())
        if c > 0
    ]
    return day_rows, tool_rows


def scan_claude(root: Path, exclude_names: set[str] | None = None) -> tuple[list[ActivityDay], list[ActivityTool]]:
    """Scan Claude Code JSONL transcripts under <root>/projects."""
    projects = root / "projects"
    if not projects.is_dir():
        return [], []
    days: dict[str, dict[str, int]] = defaultdict(_bucket_factory)
    tools: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    seen_files: set[str] = set()

    for path in sorted(projects.rglob("*.jsonl")):
        if exclude_names and path.name in exclude_names:
            continue
        if path.name in seen_files:
            continue
        seen_files.add(path.name)
        is_sub = "subagents" in path.parts or path.name.startswith("agent-")
        first_day: str | None = None
        tool_id_to_info: dict[str, tuple[str, str]] = {}
        has_activity = False

        try:
            with path.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    rec_type = rec.get("type")
                    day = _day_from_iso(rec.get("timestamp"))
                    if day and first_day is None:
                        first_day = day

                    if rec_type == "user":
                        if rec.get("isMeta"):
                            continue
                        msg = rec.get("message")
                        content = msg.get("content") if isinstance(msg, dict) else None
                        is_prompt = False
                        if isinstance(content, str) and content.strip():
                            is_prompt = True
                        elif isinstance(content, list):
                            for block in content:
                                if not isinstance(block, dict):
                                    continue
                                btype = block.get("type")
                                if btype == "tool_result":
                                    if block.get("is_error"):
                                        tid = block.get("tool_use_id")
                                        tday, tname = tool_id_to_info.get(tid, (day or first_day, "other"))
                                        if tday:
                                            days[tday]["tool_errors"] += 1
                                            tools[(tday, tname)][1] += 1
                                elif btype == "text" and str(block.get("text", "")).strip():
                                    is_prompt = True
                        if is_prompt:
                            d = day or first_day
                            if d:
                                days[d]["prompts"] += 1
                                has_activity = True

                    elif rec_type == "assistant":
                        d = day or first_day
                        if not d:
                            continue
                        days[d]["steps"] += 1
                        has_activity = True
                        msg = rec.get("message")
                        content = msg.get("content") if isinstance(msg, dict) else None
                        if isinstance(content, list):
                            for block in content:
                                if isinstance(block, dict) and block.get("type") == "tool_use":
                                    tname = normalize_tool(block.get("name"))
                                    days[d]["tool_calls"] += 1
                                    tools[(d, tname)][0] += 1
                                    tid = block.get("id")
                                    if tid:
                                        tool_id_to_info[tid] = (d, tname)
        except OSError:
            continue

        if has_activity:
            sday = first_day or _day_from_mtime(path)
            days[sday]["sessions_sub" if is_sub else "sessions_main"] += 1

    return _pack("claude", days, tools)


def scan_codex(root: Path, exclude_names: set[str] | None = None) -> tuple[list[ActivityDay], list[ActivityTool]]:
    """Scan Codex rollout JSONL files under <root>/sessions and archived_sessions."""
    roots = [p for p in (root / "sessions", root / "archived_sessions") if p.is_dir()]
    if not roots:
        return [], []
    days: dict[str, dict[str, int]] = defaultdict(_bucket_factory)
    tools: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    seen_files: set[str] = set()

    for base in roots:
        for path in sorted(base.rglob("rollout-*.jsonl")):
            if exclude_names and path.name in exclude_names:
                continue
            if path.name in seen_files:
                continue
            seen_files.add(path.name)
            first_day: str | None = None
            is_sub = False
            has_activity = False
            call_to_info: dict[str, tuple[str, str]] = {}

            try:
                with path.open(encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if not line.strip():
                            continue
                        try:
                            rec = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(rec, dict):
                            continue
                        day = _day_from_iso(rec.get("timestamp"))
                        if day and first_day is None:
                            first_day = day
                        rtype = rec.get("type")
                        payload = rec.get("payload")
                        if not isinstance(payload, dict):
                            continue

                        if rtype == "session_meta":
                            src = payload.get("source")
                            if isinstance(src, dict) and "subagent" in src:
                                is_sub = True
                            elif isinstance(src, str) and "subagent" in src.lower():
                                is_sub = True
                        elif rtype == "event_msg":
                            ptype = payload.get("type")
                            if ptype == "raw_response_completed":
                                d = day or first_day
                                if d:
                                    days[d]["steps"] += 1
                                    has_activity = True
                            elif ptype in ("user_message", "task_started"):
                                d = day or first_day
                                if d:
                                    days[d]["prompts"] += 1
                                    has_activity = True
                        elif rtype == "response_item":
                            ptype = payload.get("type")
                            d = day or first_day
                            if not d:
                                continue
                            if ptype in ("function_call", "custom_tool_call"):
                                tname = normalize_tool(payload.get("name"))
                                days[d]["tool_calls"] += 1
                                tools[(d, tname)][0] += 1
                                has_activity = True
                                cid = payload.get("call_id")
                                if cid:
                                    call_to_info[cid] = (d, tname)
                            elif ptype in ("function_call_output", "custom_tool_call_output"):
                                out = str(payload.get("output") or "")
                                if '"exit_code":' in out and '"exit_code": 0' not in out and '"exit_code":0' not in out:
                                    cid = payload.get("call_id")
                                    tday, tname = call_to_info.get(cid, (d, "other"))
                                    days[tday]["tool_errors"] += 1
                                    tools[(tday, tname)][1] += 1
            except OSError:
                continue

            if has_activity:
                sday = first_day or _day_from_mtime(path)
                days[sday]["sessions_sub" if is_sub else "sessions_main"] += 1

    return _pack("codex", days, tools)


def scan_opencode(root: Path) -> tuple[list[ActivityDay], list[ActivityTool]]:
    """Scan OpenCode SQLite (supports both v2 session_v2 and v1 session schemas)."""
    db_file = root / "opencode.db"
    if not db_file.is_file():
        return [], []
    days: dict[str, dict[str, int]] = defaultdict(_bucket_factory)
    tools: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])

    conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "session_v2" in tables and conn.execute("SELECT count(*) FROM session_v2").fetchone()[0] > 0:
            for parent_id, tc in conn.execute("SELECT parent_id, time_created FROM session_v2"):
                d = _day_from_ms(tc)
                if d:
                    days[d]["sessions_sub" if parent_id else "sessions_main"] += 1
            for mtype, tc in conn.execute("SELECT type, time_created FROM session_message"):
                d = _day_from_ms(tc)
                if not d:
                    continue
                if mtype == "user":
                    days[d]["prompts"] += 1
                elif mtype == "assistant":
                    days[d]["steps"] += 1
            for tc, data in conn.execute("SELECT time_created, data FROM session_part WHERE type='tool'"):
                d = _day_from_ms(tc)
                if not d:
                    continue
                try:
                    obj = json.loads(data) if data else {}
                except json.JSONDecodeError:
                    obj = {}
                tname = normalize_tool(obj.get("name") or obj.get("tool"))
                days[d]["tool_calls"] += 1
                tools[(d, tname)][0] += 1
                state = obj.get("state") if isinstance(obj.get("state"), dict) else {}
                if state.get("status") == "error":
                    days[d]["tool_errors"] += 1
                    tools[(d, tname)][1] += 1

        elif "session" in tables:
            for parent_id, tc in conn.execute("SELECT parent_id, time_created FROM session"):
                d = _day_from_ms(tc)
                if d:
                    days[d]["sessions_sub" if parent_id else "sessions_main"] += 1
            for tc, data in conn.execute("SELECT time_created, data FROM message"):
                d = _day_from_ms(tc)
                if not d:
                    continue
                try:
                    obj = json.loads(data) if data else {}
                except json.JSONDecodeError:
                    continue
                role = obj.get("role")
                if role == "user":
                    days[d]["prompts"] += 1
                elif role == "assistant":
                    days[d]["steps"] += 1
            for tc, data in conn.execute("SELECT time_created, data FROM part"):
                d = _day_from_ms(tc)
                if not d:
                    continue
                try:
                    obj = json.loads(data) if data else {}
                except json.JSONDecodeError:
                    continue
                if obj.get("type") != "tool":
                    continue
                tname = normalize_tool(obj.get("tool") or obj.get("name"))
                days[d]["tool_calls"] += 1
                tools[(d, tname)][0] += 1
                state = obj.get("state") if isinstance(obj.get("state"), dict) else {}
                if state.get("status") == "error":
                    days[d]["tool_errors"] += 1
                    tools[(d, tname)][1] += 1
    finally:
        conn.close()

    return _pack("opencode", days, tools)


def scan_antigravity(root: Path) -> tuple[list[ActivityDay], list[ActivityTool]]:
    """Scan Antigravity conversation SQLite files under <root>."""
    if not root.is_dir():
        return [], []
    days: dict[str, dict[str, int]] = defaultdict(_bucket_factory)
    tools: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])

    for db_file in sorted(root.glob("*.db")):
        try:
            conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
            try:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "steps" not in tables:
                    continue
                steps_cnt = conn.execute("SELECT count(*) FROM steps").fetchone()[0]
                if steps_cnt == 0:
                    continue
                gen_cnt = conn.execute("SELECT count(*) FROM gen_metadata").fetchone()[0] if "gen_metadata" in tables else steps_cnt
                is_sub = False
                if "parent_references" in tables:
                    is_sub = conn.execute("SELECT count(*) FROM parent_references").fetchone()[0] > 0
                d = _day_from_mtime(db_file)
                days[d]["sessions_sub" if is_sub else "sessions_main"] += 1
                days[d]["steps"] += max(gen_cnt, 1)
            finally:
                conn.close()
        except sqlite3.Error:
            continue

    return _pack("antigravity", days, tools)


def upsert(
    conn: sqlite3.Connection,
    day_rows: list[ActivityDay],
    tool_rows: list[ActivityTool],
    machine: str,
    person: str,
    *,
    sources: set[str] | None = None,
) -> dict[str, int]:
    """Replace activity rows for the given (machine, person, sources) atomically."""
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    target_sources = set(sources) if sources is not None else (
        {r.source for r in day_rows} | {r.source for r in tool_rows}
    )
    with conn:
        for src in target_sources:
            conn.execute(
                "DELETE FROM activity_daily WHERE machine=? AND person=? AND source=?",
                (machine, person, src),
            )
            conn.execute(
                "DELETE FROM activity_tool WHERE machine=? AND person=? AND source=?",
                (machine, person, src),
            )
        conn.executemany(
            """INSERT INTO activity_daily
               (day, machine, person, source, sessions_main, sessions_sub, prompts, steps,
                tool_calls, tool_errors, ingested_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [(r.day, machine, person, r.source, r.sessions_main, r.sessions_sub,
              r.prompts, r.steps, r.tool_calls, r.tool_errors, now) for r in day_rows],
        )
        conn.executemany(
            """INSERT INTO activity_tool
               (day, machine, person, source, tool, calls, errors, ingested_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [(r.day, machine, person, r.source, r.tool, r.calls, r.errors, now) for r in tool_rows],
        )
    return {"days": len(day_rows), "tools": len(tool_rows)}


def ingest_space(conn: sqlite3.Connection, machine: str, person: str, root: Path) -> dict[str, int]:
    """Scan all available agent log folders in a mounted space and upsert activity metrics."""
    scanners = [
        ("claude", lambda: scan_claude(root / "claude")),
        ("codex", lambda: scan_codex(root / "codex")),
        ("opencode", lambda: scan_opencode(root / "opencode")),
        ("antigravity", lambda: scan_antigravity(root / "antigravity" / "conversations")),
    ]
    all_days: list[ActivityDay] = []
    all_tools: list[ActivityTool] = []
    scanned_sources: set[str] = set()
    for src, fn in scanners:
        try:
            d_rows, t_rows = fn()
            all_days.extend(d_rows)
            all_tools.extend(t_rows)
            if d_rows or t_rows:
                scanned_sources.add(src)
        except Exception as exc:
            log.warning("activity scan %s/%s failed: %s", machine, src, exc)
    if not scanned_sources:
        return {"days": 0, "tools": 0}
    return upsert(conn, all_days, all_tools, machine, person, sources=scanned_sources)
