import datetime as dt
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from andvari import db, server
from andvari.ingest import parse, upsert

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
