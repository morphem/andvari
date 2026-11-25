import datetime as dt
import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from andvari import db, ingest, server
from andvari.ingest import Row, parse, upsert

FIX = Path(__file__).parent / "fixtures"
KEY = "test-key-123"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ANDVARI_DB", str(tmp_path / "a.sqlite"))
    monkeypatch.setenv("ANDVARI_LOOP", "0")
    monkeypatch.setenv("ANDVARI_SPACES", "lab-host:krzysztof:/logs/lab-host")
    (tmp_path / "key").write_text(KEY + "\n")
    monkeypatch.setenv("ANDVARI_INGEST_KEY_FILE", str(tmp_path / "key"))
    monkeypatch.setattr(server, "today", lambda: dt.date(2026, 11, 21))
    conn = db.connect()
    for source in ("claude", "codex", "opencode"):
        rows = parse(source, json.loads((FIX / f"{source}.json").read_text()))
        upsert(conn, rows, dt.date(2026, 11, 21), "lab-host", "krzysztof")
    conn.close()
    with TestClient(server.app) as c:
        yield c


def body(**over):
    row = {"day": "2026-11-20", "source": "huginn", "model": "glm-5.3",
           "input": 100, "cache_write": 0, "cache_read": 50, "output": 10,
           "cost_usd_micros": 1234}
    row.update(over)
    return {"machine": "docker-host", "person": "krzysztof", "rows": [row]}


def auth(key=KEY):
    return {"Authorization": f"Bearer {key}"}


def test_usage_totals_match_text_report(client):
    data = client.get("/api/usage?days=7").json()
    assert data["start"] == "2026-11-15" and data["end"] == "2026-11-21"
    assert data["totals"]["cache_read"] == sum(r["cache_read"] for r in data["rows"])
    text = client.get("/api/report?days=7").text
    assert "Andvari usage 2026-11-15 .. 2026-11-21" in text
    assert {s["provider"] for s in data["subscriptions"]} >= {"anthropic", "openai"}


def test_usage_all_and_bad_days(client):
    assert client.get("/api/usage?days=all").status_code == 200
    assert client.get("/api/usage?days=x").status_code == 422


def test_usage_google_subscription_excludes_vertex_credit(client, monkeypatch):
    today = dt.date(2026, 11, 27)
    monkeypatch.setattr(server, "today", lambda: today)
    rows = [
        Row(today.isoformat(), "antigravity", "gemini-4-neon", 1, 0, 0, 1, None, 2_000_000),
        Row(today.isoformat(), "antigravity", "claude-sonnet-5-5", 1, 0, 0, 1, None, None),
        Row(today.isoformat(), "opencode", "gemini-4-neon", 1, 0, 0, 1, None, 10_000_000),
    ]
    conn = db.connect()
    upsert(conn, rows, today, "lab-host", "krzysztof")
    conn.close()
    use = client.get("/api/usage?days=7").json()
    subs = {s["provider"]: s for s in use["subscriptions"]}
    google = subs["google"]
    assert google["plan"] == "Google AI Pro"
    assert google["plan_fee_month_usd_micros"] == 19_990_000
    assert google["value_usd_micros"] == 2_000_000 and google["value_is_lower_bound"]
    assert google["fee_usd_micros"] == round(19_990_000 * 3 * 12 / 365)
    assert google["paid_usd_micros"] == round(9_764_000 * 3 * 12 / 365)
    assert subs["anthropic"]["paid_usd_micros"] is None
    text = client.get("/api/report?days=7").text
    line = next(line for line in text.splitlines() if line.startswith("  google"))
    assert "list fee    $1.97  x1.0  paid    $0.96  x2.1" in line


@pytest.mark.parametrize("mount", ["absent", "file", "directory"])
def test_optional_antigravity_source_does_not_block_import(
        client, tmp_path, monkeypatch, caplog, mount):
    root = tmp_path / "logs"
    log_dir = root / "antigravity" / "conversations"
    if mount != "absent":
        log_dir.parent.mkdir(parents=True)
        if mount == "directory":
            log_dir.mkdir()
        else:
            log_dir.touch()
    monkeypatch.setenv("ANTIGRAVITY_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ANDVARI_SPACES", f"test:person:{root}")
    monkeypatch.setattr(server, "STATUS", {})
    (space,) = server.spaces()
    assert space.env()["ANTIGRAVITY_DATA_DIR"] == str(log_dir)
    calls = []

    def ccusage(source, since, env):
        calls.append(source)
        if source == "antigravity":
            raise subprocess.CalledProcessError(1, ["ccusage", source, "daily"])
        return json.loads((FIX / f"{source}.json").read_text())

    monkeypatch.setattr(ingest, "run_ccusage", ccusage)
    server.run_space(space)
    assert calls == ["claude", "codex", "opencode"] + (["antigravity"] if mount == "directory" else [])
    data = client.get("/api/usage?days=all").json()
    assert {r["source"] for r in data["rows"] if r["machine"] == space.machine} == {
        "claude", "codex", "opencode"}
    status = client.get("/api/status").json()["spaces"][0]["last"]
    assert status["ok"] == (mount != "directory")
    assert status["since"]["claude"] is None
    if mount == "directory":
        assert "returned non-zero exit status" in status["errors"]["antigravity"]
        assert "antigravity failed" in caplog.text
    else:
        assert status["errors"] == {}
        assert "antigravity" not in status["since"]


def test_ingest_needs_the_key(client):
    assert client.post("/api/ingest", json=body()).status_code == 401
    assert client.post("/api/ingest", json=body(), headers=auth("wrong")).status_code == 401


def test_ingest_is_idempotent(client):
    r1 = client.post("/api/ingest", json=body(), headers=auth()).json()
    r2 = client.post("/api/ingest", json=body(), headers=auth()).json()
    assert r1["inserted"] == 1 and r2["inserted"] == 0 and r2["updated"] == 0
    rows = client.get("/api/usage?days=7").json()["rows"]
    mine = [r for r in rows if r["machine"] == "docker-host"]
    assert len(mine) == 1 and mine[0]["provider"] == "opencode-go"


def test_ingest_refuses_a_space_the_server_reads(client):
    b = body()
    b["machine"] = "lab-host"
    assert client.post("/api/ingest", json=b, headers=auth()).status_code == 409


def test_ingest_validates_rows(client):
    assert client.post("/api/ingest", json=body(input=-1), headers=auth()).status_code == 422
    assert client.post("/api/ingest", json=body(source="Bad Name"), headers=auth()).status_code == 422


def test_page_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "<html" in r.text


def test_insights_endpoint(client):
    data = client.get("/api/insights").json()
    assert data["today"] == "2026-11-21"
    assert data["insights"], "the fixture data gives at least one insight"
    for i in data["insights"]:
        assert {"id", "headline", "detail", "figure", "focus", "score"} <= set(i)


def test_credits_endpoint(client, monkeypatch):
    today = dt.date(2026, 11, 25)
    monkeypatch.setattr(server, "today", lambda: today)
    conn = db.connect()
    upsert(conn, [
        Row("2026-11-25", "opencode", "gemini-4-neon", 1, 0, 0, 1, None, 10_000_000),
        Row("2026-11-25", "antigravity", "gemini-4-neon", 1, 0, 0, 1, None, 4_000_000),
    ], today, "lab-host", "krzysztof")
    conn.close()
    res = client.get("/api/credits")
    assert res.status_code == 200
    body = res.json()
    assert body["today"] == "2026-11-25"
    (cred,) = body["credits"]
    assert cred["name"] == "Google Cloud Free Trial"
    assert cred["used_usd_micros"] >= 10_000_000
    assert cred["remaining_usd_micros"] == cred["total_usd_micros"] - cred["used_usd_micros"]
    assert cred["days_left"] == 85 and not cred["expired"]
    assert cred["remaining_pln_grosze"] is not None
