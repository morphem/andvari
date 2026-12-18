"""Tests for activity scanning, activity ingest and the Year in Review endpoint."""

import datetime as dt
import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from andvari import activity, db, ingest, review, server


def _seed_usage(conn: sqlite3.Connection) -> None:
    rows = [
        ingest.Row("2026-06-10", "opencode", "claude-sonnet-4-6", 100_000, 50_000, 2_000_000, 20_000, None, 5_000_000),
        ingest.Row("2026-11-15", "claude", "claude-opus-5-5", 200_000, 100_000, 8_000_000, 50_000, None, 40_000_000),
        ingest.Row("2026-11-16", "codex", "gpt-5.6-luna", 150_000, 0, 5_000_000, 40_000, 10_000, 12_000_000),
        ingest.Row("2026-12-01", "antigravity", "gemini-4-neon", 80_000, 0, 1_000_000, 30_000, None, 3_000_000),
    ]
    ingest.upsert(conn, rows, dt.date(2026, 12, 18), "lab-test", "owner")


def test_scan_claude_codex_opencode(tmp_path: Path):
    # Claude
    c_proj = tmp_path / "claude" / "projects" / "demo"
    c_proj.mkdir(parents=True)
    (c_proj / "main-1.jsonl").write_text("\n".join([
        json.dumps({"type": "user", "timestamp": "2026-11-15T10:00:00Z", "message": {"content": "hello"}}),
        json.dumps({"type": "assistant", "timestamp": "2026-11-15T10:01:00Z", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}},
            {"type": "tool_use", "id": "t2", "name": "Read", "input": {}},
        ]}}),
        json.dumps({"type": "user", "timestamp": "2026-11-15T10:01:05Z", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "is_error": True},
            {"type": "tool_result", "tool_use_id": "t2", "is_error": False},
        ]}}),
    ]))
    c_sub = c_proj / "subagents"
    c_sub.mkdir()
    (c_sub / "agent-1.jsonl").write_text(json.dumps(
        {"type": "assistant", "timestamp": "2026-11-15T10:02:00Z", "message": {"content": []}}
    ))

    d_rows, t_rows = activity.scan_claude(tmp_path / "claude")
    assert len(d_rows) == 1
    assert d_rows[0].sessions_main == 1
    assert d_rows[0].sessions_sub == 1
    assert d_rows[0].prompts == 1
    assert d_rows[0].steps == 2
    assert d_rows[0].tool_calls == 2
    assert d_rows[0].tool_errors == 1
    assert {(t.tool, t.calls, t.errors) for t in t_rows} == {("bash", 1, 1), ("read", 1, 0)}

    # Codex
    x_dir = tmp_path / "codex" / "sessions"
    x_dir.mkdir(parents=True)
    (x_dir / "rollout-2026-11-16-abc.jsonl").write_text("\n".join([
        json.dumps({"type": "session_meta", "timestamp": "2026-11-16T12:00:00Z", "payload": {"source": "cli"}}),
        json.dumps({"type": "event_msg", "timestamp": "2026-11-16T12:00:01Z", "payload": {"type": "task_started"}}),
        json.dumps({"type": "event_msg", "timestamp": "2026-11-16T12:00:05Z", "payload": {"type": "raw_response_completed"}}),
        json.dumps({"type": "response_item", "timestamp": "2026-11-16T12:00:06Z", "payload": {"type": "function_call", "name": "exec", "call_id": "c1"}}),
    ]))
    xd, xt = activity.scan_codex(tmp_path / "codex")
    assert len(xd) == 1
    assert xd[0].sessions_main == 1
    assert xd[0].prompts == 1
    assert xd[0].steps == 1
    assert xt[0].tool == "shell" and xt[0].calls == 1

    # OpenCode v1 schema
    oc_dir = tmp_path / "opencode"
    oc_dir.mkdir(parents=True)
    oc_conn = sqlite3.connect(oc_dir / "opencode.db")
    oc_conn.executescript("""
        CREATE TABLE session (id TEXT, parent_id TEXT, time_created INTEGER);
        CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, data TEXT);
        CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, time_created INTEGER, data TEXT);
    """)
    ts = int(dt.datetime(2026, 6, 10, 12, 0, tzinfo=dt.UTC).timestamp() * 1000)
    oc_conn.execute("INSERT INTO session VALUES ('s1', NULL, ?)", (ts,))
    oc_conn.execute("INSERT INTO session VALUES ('s2', 's1', ?)", (ts,))
    oc_conn.execute("INSERT INTO message VALUES ('m1', 's1', ?, ?)", (ts, json.dumps({"role": "user"})))
    oc_conn.execute("INSERT INTO message VALUES ('m2', 's1', ?, ?)", (ts, json.dumps({"role": "assistant"})))
    oc_conn.execute("INSERT INTO part VALUES ('p1', 'm2', 's1', ?, ?)", (
        ts, json.dumps({"type": "tool", "tool": "read", "state": {"status": "completed"}})
    ))
    oc_conn.commit()
    oc_conn.close()
    od, ot = activity.scan_opencode(oc_dir)
    assert len(od) == 1
    assert od[0].sessions_main == 1 and od[0].sessions_sub == 1
    assert od[0].prompts == 1 and od[0].steps == 1 and od[0].tool_calls == 1
    assert ot[0].tool == "read"


def test_review_endpoint_and_activity_ingest(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "andvari.sqlite"
    key_file = tmp_path / "ingest_key"
    key_file.write_text("secret-key\n")
    monkeypatch.setenv("ANDVARI_DB", str(db_file))
    monkeypatch.setenv("ANDVARI_INGEST_KEY_FILE", str(key_file))
    monkeypatch.setenv("ANDVARI_SPACES", "")

    conn = db.connect()
    _seed_usage(conn)
    conn.close()

    client = TestClient(server.app)

    # Ingest activity via API
    r = client.post("/api/activity/ingest", headers={"Authorization": "Bearer secret-key"}, json={
        "machine": "x1-255",
        "person": "owner",
        "sources": ["claude"],
        "days": [{
            "day": "2026-11-15", "source": "claude",
            "sessions_main": 3, "sessions_sub": 2, "prompts": 14, "steps": 90,
            "tool_calls": 40, "tool_errors": 2,
        }],
        "tools": [{"day": "2026-11-15", "source": "claude", "tool": "bash", "calls": 30, "errors": 2}],
    })
    assert r.status_code == 200
    assert r.json() == {"days": 1, "tools": 1}

    # Fetch Year in Review
    rev = client.get("/api/review?year=2026")
    assert rev.status_code == 200
    data = rev.json()
    assert data["empty"] is False
    assert data["year"] == "2026"
    assert data["kpis"]["active_days"] == 4
    assert data["kpis"]["best_streak"] == 2
    assert data["kpis"]["sessions_total"] == 5
    assert data["kpis"]["tool_success_pct"] == 95.0
    assert data["kpis"]["api_value_usd_micros"] == 60_000_000
    assert len(data["monthly"]) == 7  # Jun..Dec
    assert data["top_tools"][0]["tool"] == "bash"
    assert len(data["subscriptions"]) >= 1
