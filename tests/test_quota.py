import datetime as dt
import fcntl
import json
import os
import sqlite3
import stat
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from andvari import cli, db, server
from andvari import quota_collector as collector

KEY = "quota-test-key"
HEADERS = {"X-Quota-Key": KEY}
OBSERVED = "2026-11-25T20:00:00.000000Z"
RESET = "2026-11-26T00:00:01.000000Z"


def window(**overrides):
    return dict(provider="openai", pool="codex", window_min=300, used_pct=9,
                resets_at=RESET, observed_at=OBSERVED, source="codex", plan_label="ChatGPT Plus") | overrides


def body(*windows, **overrides):
    return {"machine": "lab-host", "person": "owner", "windows": list(windows)} | overrides


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ANDVARI_DB", str(tmp_path / "quota.sqlite"))
    monkeypatch.setenv("ANDVARI_LOOP", "0")
    monkeypatch.setenv("ANDVARI_SPACES", "lab-host:owner:/logs/lab-host")
    quota_key, ingest_key = tmp_path / "quota_key", tmp_path / "ingest_key"
    quota_key.write_text(KEY + "\n")
    ingest_key.write_text("daily-ingest-key\n")
    monkeypatch.setenv("ANDVARI_QUOTA_KEY_FILE", str(quota_key))
    monkeypatch.setenv("ANDVARI_INGEST_KEY_FILE", str(ingest_key))
    with TestClient(server.app) as api:
        yield api


def test_db_migration_is_idempotent(tmp_path):
    path = tmp_path / "old.sqlite"
    conn = db.connect(path)
    assert db.upsert_quota(conn, "lab", "owner", [window()]) == 1
    conn.execute("ALTER TABLE quota_window DROP COLUMN status")
    conn.execute("UPDATE plan SET note = 'covers Codex; fee not confirmed' WHERE provider = 'openai'")
    conn.commit()
    conn.close()
    conn = db.connect(path)
    assert conn.execute("SELECT note FROM plan WHERE provider = 'openai'").fetchone()[0] == "covers Codex"
    cols = conn.execute("PRAGMA table_info('quota_window')").fetchall()
    assert [r["name"] for r in cols if r["pk"]] == ["machine", "person", "provider", "pool", "window_min"]
    assert [r["name"] for r in cols if not r["notnull"]] == ["resets_at", "plan_label", "status"]
    assert tuple(conn.execute("SELECT used_pct, status FROM quota_window").fetchone()) == (9, None)
    conn.close()
    conn = db.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM quota_window").fetchone()[0] == 1
    conn.close()


def test_db_upsert_keeps_newer_observation():
    conn = db.connect(":memory:")
    assert db.upsert_quota(conn, "lab", "owner", [window()]) == 1
    older = window(observed_at="2026-11-25T19:59:59.999999Z", used_pct=1, resets_at=None)
    assert db.upsert_quota(conn, "lab", "owner", [older]) == 0
    assert db.upsert_quota(conn, "other", "owner", [older]) == 1
    assert db.upsert_quota(conn, "lab", "other", [older]) == 1
    assert db.upsert_quota(conn, "lab", "owner", [window(used_pct=10)]) == 1
    assert db.upsert_quota(conn, "lab", "owner",
                           [window(observed_at="2026-11-25T20:00:00.000001Z", used_pct=11, resets_at=None)]) == 1
    rows = conn.execute("SELECT * FROM quota_window ORDER BY machine, person").fetchall()
    assert [(r["used_pct"], r["resets_at"]) for r in rows] == [(1, None), (11, None), (1, None)]
    conn.close()


def test_quota_history_records_changes_and_ignores_reset_jitter():
    with db.connect(":memory:") as conn:
        rows = [
            window(),
            window(observed_at="2026-11-25T20:01:00Z", resets_at="2026-11-26T00:01:00.999999Z"),
            window(observed_at="2026-11-25T20:02:00Z", resets_at="2026-11-26T00:01:01Z"),
            window(observed_at="2026-11-25T20:03:00Z", resets_at="2026-11-26T00:01:01Z",
                   used_pct=10),
            window(observed_at="2026-11-25T20:04:00Z", resets_at=None, used_pct=10),
            window(observed_at="2026-11-25T20:05:00Z", resets_at=None, used_pct=10),
        ]
        assert db.upsert_quota(conn, "lab", "owner", rows) == 6
        assert db.upsert_quota(conn, "lab", "owner", rows) == 1
        # A change in the source alone still updates the latest observation.
        newest = rows[-1] | {"source": "other"}
        assert db.upsert_quota(conn, "lab", "owner", [newest]) == 1
        history = conn.execute("SELECT used_pct, resets_at, source FROM quota_observation ORDER BY rowid")
        assert [tuple(row) for row in history] == [
            (9, RESET, "codex"), (9, rows[2]["resets_at"], "codex"),
            (10, rows[3]["resets_at"], "codex"), (10, None, "codex"),
        ]
        assert dict(conn.execute("SELECT * FROM quota_window").fetchone()) == {
            "machine": "lab", "person": "owner", "status": None, **newest,
        }
    conn.close()


def test_quota_history_detects_weekly_only_manual_reset_and_natural_reset():
    with db.connect(":memory:") as conn:
        short = window(used_pct=72)
        weekly = window(window_min=10080, used_pct=19.9, resets_at="2026-11-30T00:00:00Z")
        assert db.upsert_quota(conn, "lab", "owner", [short, weekly]) == 2
        next_time = {"observed_at": "2026-11-25T21:00:00.000000Z"}
        assert db.upsert_quota(conn, "lab", "owner",
                               [short | next_time, weekly | next_time | {"used_pct": 9.9}]) == 2
        # A drop of less than ten points does not count.
        assert db.upsert_quota(conn, "lab", "owner",
                               [short | next_time | {"used_pct": 62.01}]) == 1
        assert db.upsert_quota(conn, "lab", "owner", [short | {
            "observed_at": RESET, "used_pct": 0, "resets_at": "2026-11-26T05:00:01Z"}]) == 1
        events = conn.execute("""
            SELECT window_min, detected_at, before_pct, after_pct, kind, credit_used
            FROM quota_reset ORDER BY rowid
        """)
        assert [tuple(row) for row in events] == [
            (10080, next_time["observed_at"], 19.9, 9.9, "manual", 0),
            (300, RESET, 62.01, 0, "natural", 0),
        ]
    conn.close()


def test_quota_history_migration_preserves_latest_window(tmp_path):
    path = tmp_path / "old.sqlite"
    conn = db.connect(path)
    db.upsert_quota(conn, "lab", "owner", [window(used_pct=90)])
    conn.executescript("DROP TABLE quota_observation; DROP TABLE quota_reset;")
    conn.close()

    conn = db.connect(path)
    assert conn.execute("SELECT used_pct FROM quota_window").fetchone()[0] == 90
    assert conn.execute("SELECT COUNT(*) FROM quota_observation").fetchone()[0] == 0
    assert db.upsert_quota(conn, "lab", "owner", [window(used_pct=0)]) == 1
    assert conn.execute("SELECT COUNT(*) FROM quota_observation").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM quota_reset").fetchone()[0] == 0
    conn.close()


def test_ingest_needs_separate_key(client):
    payload = body(window())
    for headers in ({}, {"Authorization": f"Bearer {KEY}"}, {"X-Quota-Key": "daily-ingest-key"},
                    {"X-Api-Key": "wrong"}, {"X-Quota-Key": "wrong", "X-Api-Key": KEY}):
        assert client.post("/api/quota/ingest", headers=headers, json=payload).status_code == 401
    assert client.post("/api/quota/ingest", content="{").status_code == 401
    assert client.post("/api/quota/ingest", headers={"X-Api-Key": KEY}, json=payload).json() == {"accepted": 1}


def test_ingest_missing_or_empty_quota_key(client, tmp_path, monkeypatch):
    missing = tmp_path / "missing"
    monkeypatch.setenv("ANDVARI_QUOTA_KEY_FILE", str(missing))
    for exists in (False, True):
        if exists:
            missing.write_text(" \n")
        assert client.post("/api/quota/ingest", headers=HEADERS, json=body(window())).status_code == 503
    assert client.get("/api/quota").status_code == 200


@pytest.mark.parametrize("field,value", [
    ("provider", ""), ("pool", "a pool"), ("source", ""), ("plan_label", "x" * 129),
    ("window_min", 0), ("window_min", 2**63), ("window_min", True), ("window_min", "300"),
    ("used_pct", -1), ("used_pct", 101), ("used_pct", True), ("used_pct", "9"),
    ("observed_at", None), ("observed_at", 1795550795), ("observed_at", "2026-11-25"),
    ("observed_at", "2026-11-25T19:00:00"), ("observed_at", "2026-11-25T20:00:00+01:00"),
    ("resets_at", "2026-02-30T20:00:00Z"), ("resets_at", "2026-11-26T00:00:01+00:30"),
])
def test_ingest_validates_each_window_and_rejects_the_whole_batch(client, field, value):
    response = client.post("/api/quota/ingest", headers=HEADERS,
                           json=body(window(), window(**{field: value})))
    assert response.status_code == 422
    assert client.get("/api/quota").json()["windows"] == []


@pytest.mark.parametrize("payload", [
    {"machine": "", "person": "owner", "windows": []},
    {"machine": "lab", "person": "BAD", "windows": []},
    {"machine": "lab", "person": "owner", "windows": {}},
    {"machine": "lab", "person": "owner"},
])
def test_ingest_validates_body(client, payload):
    assert client.post("/api/quota/ingest", headers=HEADERS, json=payload).status_code == 422


@pytest.mark.parametrize("value", ["NaN", "1e900", "Infinity", "{"])
def test_invalid_json_and_nonfinite_numbers_return_422(client, value):
    payload = json.dumps(body(window(used_pct="VALUE"))).replace('"VALUE"', value)
    response = client.post("/api/quota/ingest", headers=HEADERS, content=payload)
    assert response.status_code == 422
    assert "input" not in response.json()["detail"][0]


def test_get_and_ingest_normalize_timestamps_and_sort_windows(client):
    assert client.get("/api/quota").json()["windows"] == []
    several = body(window(provider="google", pool="gemini", source="antigravity"),
                   window(provider="google", pool="3p", source="antigravity"),
                   window(window_min=10080, resets_at=None),
                   window(provider="anthropic", pool="claude", plan_label=None,
                          source="claude", used_pct=0),
                   window(observed_at="2026-11-25T20:00:00.1+00:00", used_pct=100))
    assert client.post("/api/quota/ingest", headers=HEADERS, json=several).json() == {"accepted": 5}
    old = body(window(observed_at="2026-11-25T20:00:00.09Z", used_pct=0))
    assert client.post("/api/quota/ingest", headers=HEADERS, json=old).json() == {"accepted": 0}
    data = client.get("/api/quota").json()
    assert dt.datetime.fromisoformat(data["now"]).utcoffset() == dt.timedelta()
    assert [(w["provider"], w["pool"], w["window_min"]) for w in data["windows"]] == [
        ("anthropic", "claude", 300), ("openai", "codex", 300), ("openai", "codex", 10080),
        ("google", "3p", 300), ("google", "gemini", 300),
    ]
    assert data["windows"][1] == {
        "machine": "lab-host", "person": "owner", "status": None,
        **window(observed_at="2026-11-25T20:00:00.100000Z", used_pct=100),
    }
    assert data["windows"][2]["resets_at"] is None
    no_options = window(pool="other")
    del no_options["resets_at"], no_options["plan_label"]
    assert client.post("/api/quota/ingest", headers=HEADERS, json=body(no_options)).status_code == 200


def test_opencode_quota_ingest_preserves_status_and_percent(client):
    row = window(provider="opencode-go", pool="go", source="opencode", status="rate-limited")
    assert client.post("/api/quota/ingest", headers=HEADERS, json=body(row)).status_code == 200
    stored, = client.get("/api/quota").json()["windows"]
    assert (stored["status"], stored["used_pct"]) == ("rate-limited", 9)


def test_now_endpoint_reads_latest_windows_across_machines_and_people(client):
    assert client.get("/api/now").json()["ranking"] == []
    now = dt.datetime.now(dt.UTC)
    weekly = window(window_min=10080, used_pct=25, observed_at=now.isoformat(),
                    resets_at=(now + dt.timedelta(hours=80)).isoformat())
    older = weekly | {"used_pct": 90, "observed_at": (now - dt.timedelta(minutes=1)).isoformat()}
    assert client.post("/api/quota/ingest", headers=HEADERS, json=body(older)).status_code == 200
    assert client.post("/api/quota/ingest", headers=HEADERS,
                       json=body(weekly, machine="mini-pc", person="other")).status_code == 200
    result = client.get("/api/now").json()
    pool, = result["pools"]
    assert (pool["provider"], pool["pool"]) == ("openai", "codex")
    assert pool["windows"][0]["used_pct"] == 25
    assert pool["burn_pct_per_hour"] == pytest.approx(75 / 80, rel=1e-3)
    assert result["ranking"][0]["reason_code"] == "plenty_left"


def test_quota_events_accepts_old_collectors_and_matches_credits_to_manual_resets(client):
    start = dt.datetime.now(dt.UTC) - dt.timedelta(hours=1)

    def at(minutes):
        return (start + dt.timedelta(minutes=minutes)).isoformat()

    weekly = window(window_min=10080, used_pct=80, observed_at=at(0), resets_at=at(40))
    short = window(used_pct=80, observed_at=at(0), resets_at=at(5))
    other = weekly | {"pool": "other"}
    # Older collectors send only windows.
    initial = client.post("/api/quota/ingest", headers=HEADERS, json=body(weekly, short, other))
    assert initial.json() == {"accepted": 3}
    assert client.get("/api/quota/events").json() == {"resets": [], "credits": [], "signals": []}

    credit = {"provider": "openai", "pool": "codex", "available": 3,
              "applicable": 0, "observed_at": at(1), "source": "codex"}
    assert client.post("/api/quota/ingest", headers=HEADERS, json=body(credits=[credit])).json() == {
        "accepted": 0,
    }
    reset = {"observed_at": at(8), "used_pct": 0}
    remaining = credit | {"available": 2, "applicable": 1, "observed_at": at(8)}
    response = client.post("/api/quota/ingest", headers=HEADERS, json=body(
        weekly | reset, short | reset, other | reset, credits=[remaining],
    ))
    assert response.json() == {"accepted": 3}
    assert client.post("/api/quota/ingest", headers=HEADERS, json=body(credits=[credit])).status_code == 200
    data = client.get("/api/quota/events").json()
    assert [(r["pool"], r["window_min"], r["kind"], r["credit_used"]) for r in data["resets"]] == [
        ("other", 10080, "manual", 0), ("codex", 300, "natural", 0), ("codex", 10080, "manual", 1),
    ]
    assert data["credits"] == [{"machine": "lab-host", "person": "owner",
                                **remaining, "observed_at": collector._timestamp(at(8))}]
    assert set(client.get("/api/quota").json()) == {"windows", "now"}


def test_quota_events_limits_reset_age_and_credit_match(client):
    now = dt.datetime.now(dt.UTC)
    old = now - dt.timedelta(days=61)
    recent = now - dt.timedelta(minutes=20)
    credit = {"provider": "openai", "pool": "codex", "available": 2,
              "applicable": 0, "observed_at": old.isoformat(), "source": "codex"}
    initial = window(used_pct=80, observed_at=old.isoformat(), resets_at=now.isoformat())
    batches = [
        body(initial, credits=[credit]),
        body(initial | {"used_pct": 0, "observed_at": (old + dt.timedelta(hours=1)).isoformat()}),
        body(initial | {"used_pct": 80, "observed_at": (recent - dt.timedelta(minutes=1)).isoformat()}),
        body(initial | {"used_pct": 0, "observed_at": recent.isoformat()}),
        body(credits=[credit | {"available": 1, "observed_at": now.isoformat()}]),
    ]
    for batch in batches:
        assert client.post("/api/quota/ingest", headers=HEADERS, json=batch).status_code == 200
    events = client.get("/api/quota/events").json()
    assert [(row["detected_at"], row["credit_used"]) for row in events["resets"]] == [
        (collector._timestamp(recent.isoformat()), 0),
    ]


def test_quota_events_preserves_first_and_last_signal_observations(client):
    signal = {"provider": "anthropic", "name": "possible_reset", "value_json": "{}",
              "observed_at": "2026-11-25T20:01:00Z"}
    responses = [
        signal, signal | {"value_json": "true", "observed_at": "2026-12-01T10:00:00+00:00"},
        signal | {"value_json": "0", "observed_at": "2026-11-25T20:00:00Z"},
    ]
    for observation in responses:
        assert client.post("/api/quota/ingest", headers=HEADERS,
                           json=body(signals=[observation])).json() == {"accepted": 0}
    assert client.get("/api/quota/events").json()["signals"] == [{
        "machine": "lab-host", "person": "owner", "provider": "anthropic",
        "name": "possible_reset", "value_json": "true",
        "first_seen": OBSERVED, "last_seen": "2026-12-01T10:00:00.000000Z",
    }]
    for invalid in ("{", "NaN", json.dumps("x" * 2000)):
        assert client.post("/api/quota/ingest", headers=HEADERS, json=body(
            signals=[signal | {"value_json": invalid}],
        )).status_code == 422


def codex_event(observed=OBSERVED, used=9.0):
    return {"timestamp": observed, "payload": {"rate_limits": {
        "limit_id": "codex", "plan_type": "plus",
        "primary": {"used_percent": used, "window_minutes": 300, "resets_at": 1795550795},
        "secondary": {"used_percent": 56.0, "window_minutes": 10080, "resets_at": 1795911742},
    }}}


def test_codex_reads_latest_event_not_latest_file_or_line(tmp_path):
    sessions = tmp_path / "sessions" / "2026/11/25"
    sessions.mkdir(parents=True)
    older, newer = sessions / "a.jsonl", sessions / "b.jsonl"
    older.write_text("\n".join([
        json.dumps(codex_event()),
        json.dumps(codex_event("2026-11-25T19:00:00Z", 8.0)),
        '{"payload":{"rate_limits":',
    ]))
    newer.write_text(json.dumps(codex_event("2026-11-25T18:00:00Z", 7.0)) + "\n")
    os.utime(older, (1000, 1000))
    os.utime(newer, (1001, 1001))
    rows = collector.read_codex(tmp_path)
    assert rows == [
        window(resets_at="2026-11-24T20:06:35.000000Z"),
        window(window_min=10080, used_pct=56, resets_at="2026-11-29T00:22:22.000000Z"),
    ]


def test_codex_skips_files_outside_recent_set_and_reuses_cache(tmp_path, monkeypatch):
    count = collector.RECENT_CODEX_FILES
    for i in range(count + 1):
        path = tmp_path / f"{i}.jsonl"
        path.write_text(json.dumps(codex_event(f"2026-11-25T20:00:{count - i:02d}Z")))
        os.utime(path, (1000 + i, 1000 + i))
    reads = []
    read = collector._read_codex_file
    monkeypatch.setattr(collector, "_read_codex_file", lambda path: (reads.append(path.name), read(path))[1])
    cache = {}
    (first, _) = collector.read_codex(tmp_path, cache)
    assert "0.jsonl" not in reads and len(reads) == count
    assert first["observed_at"] == f"2026-11-25T20:00:{count - 1:02d}.000000Z"
    collector.read_codex(tmp_path, cache)
    assert len(reads) == count


def test_codex_api_reads_quota_and_reset_credits(tmp_path, monkeypatch):
    auth = tmp_path / "auth.json"
    auth.write_text('{"tokens":{"access_token":"test-token","account_id":"test-account"}}')
    fixture = Path(__file__).with_name("fixtures") / "codex-quota.json"

    def open_usage(_opener, request, timeout):
        assert request.full_url == collector.CODEX_USAGE_URL
        assert "consume" not in request.full_url and request.get_method() == "GET"
        assert {k.lower(): v for k, v in request.header_items()} == {
            "authorization": "Bearer test-token", "chatgpt-account-id": "test-account",
            "accept": "application/json",
        }
        assert timeout == 15
        return fixture.open("rb")

    monkeypatch.setattr(collector.urllib.request.OpenerDirector, "open", open_usage)
    rows, credit = collector.read_codex_api(auth, dt.datetime.fromisoformat(OBSERVED))
    assert rows == [
        window(resets_at="2026-11-24T20:06:35.000000Z"),
        window(window_min=10080, used_pct=56, resets_at="2026-11-29T00:22:22.000000Z"),
    ]
    assert credit == {"provider": "openai", "pool": "codex", "available": 2, "applicable": 0,
                      "observed_at": OBSERVED, "source": "codex"}


def test_codex_api_returns_empty_on_failure(tmp_path, monkeypatch):
    auth = tmp_path / "auth.json"
    now = dt.datetime.fromisoformat(OBSERVED)
    assert collector.read_codex_api(auth, now) == ([], None)
    auth.write_text('{"tokens":{"access_token":"test-token","account_id":"test-account"}}')

    def broken(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(collector.urllib.request.OpenerDirector, "open", broken)
    assert collector.read_codex_api(auth, now) == ([], None)
    assert collector.read_codex_grants(auth) is None
    monkeypatch.setattr(collector.urllib.request.OpenerDirector, "open", lambda *a, **k: BytesIO(b"{"))
    assert collector.read_codex_api(auth, now) == ([], None)
    assert collector.read_codex_grants(auth) is None


def test_codex_grants_get_reads_only_grant_fields(tmp_path, monkeypatch):
    auth = tmp_path / "auth.json"
    auth.write_text('{"tokens":{"access_token":"test-token","account_id":"test-account"}}')
    credits = [{"id": "RateLimitResetCredit_1", "reset_type": "codex_rate_limits",
                "status": "available", "title": "Full reset (Weekly + 5 hr)",
                "granted_at": OBSERVED, "expires_at": "2026-12-26",
                "profile_user_id": "Codex Team", "description": "Ignored"}]
    urls = []

    def open_grants(_opener, request, timeout):
        urls.append(request.full_url)
        assert request.get_method() == "GET" and timeout == 15
        headers = {k.lower(): v for k, v in request.header_items()}
        assert headers == {"authorization": "Bearer test-token", "chatgpt-account-id": "test-account",
                           "accept": "application/json"}
        return BytesIO(json.dumps({"credits": credits}).encode())

    monkeypatch.setattr(collector.urllib.request.OpenerDirector, "open", open_grants)
    assert collector.read_codex_grants(auth) == [
        {"grant_id": "RateLimitResetCredit_1", "kind": "full", "status": "available",
         "title": "Full reset (Weekly + 5 hr)", "granted_at": OBSERVED,
         "expires_at": "2026-12-26", "redeemed_at": None}]
    credits.clear()
    assert collector.read_codex_grants(auth) == []
    assert urls == [collector.CODEX_GRANTS_URL] * 2
    assert all("consume" not in url for url in urls)


def test_grant_snapshots_mark_missing_once_and_ignore_older_lists(client):
    def upload(stamp, grants, **scope):
        response = client.post("/api/quota/ingest", headers=HEADERS,
                               json=body(grants=grants, grants_observed_at=stamp, **scope))
        assert response.status_code == 200, response.text

    first = {"grant_id": "one", "kind": "full", "title": "Full reset",
             "status": "available", "expires_at": "2026-12-26"}
    second = {**first, "grant_id": "two"}
    t2, t3, t4 = [f"2026-11-25T20:0{i}:00.000000Z" for i in range(1, 4)]
    upload(OBSERVED, [first, second])
    upload(t2, [], person="other")
    response = client.post("/api/quota/ingest", headers=HEADERS, json=body(window()))
    assert response.status_code == 200
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM reset_grant WHERE status = 'available'").fetchone()[0] == 2
    upload(t2, [{**second, "status": "redeemed", "redeemed_at": OBSERVED}])
    upload(t4, [])
    upload(t3, [first, second, {**first, "grant_id": "delayed"}])
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM reset_grant ORDER BY grant_id").fetchall()
    assert [(row["grant_id"], row["status"], row["redeemed_at"]) for row in rows] == [
        ("one", "redeemed", t2), ("two", "redeemed", OBSERVED)]
    assert all(row["expires_precision"] == "date" and row["source"] == "api" for row in rows)


def test_grant_snapshot_without_time_uses_receipt_time(client):
    grant = {"grant_id": "one", "kind": "full", "title": "Full reset",
             "status": "available", "expires_at": "2027-01-01"}
    for grants in ([grant], []):
        response = client.post("/api/quota/ingest", headers=HEADERS, json=body(grants=grants))
        assert response.status_code == 200
    row, = client.get("/api/quota/grants", headers=HEADERS).json()["grants"]
    assert row["status"] == "redeemed"
    assert row["redeemed_at"] == row["observed_at"]


def test_manual_grants_cli_uses_server_and_warsaw_expiry(client, monkeypatch, capsys):
    base = "http://andvari.test:4195"
    monkeypatch.setenv("ANDVARI_QUOTA_URL", base)
    monkeypatch.setenv("ANDVARI_MACHINE", "lab-host")
    monkeypatch.setenv("ANDVARI_PERSON", "owner")

    def request(url, key, payload):
        assert url.startswith(base + "/api/quota/grants") and key == KEY
        path = url.removeprefix(base)
        response = client.get(path, headers=HEADERS) if payload is None else client.post(
            path, headers=HEADERS, json=payload)
        assert response.status_code == 200, response.text
        return BytesIO(response.content)

    monkeypatch.setattr(cli, "quota_request", request)
    args = ["grant", "add", "--provider", "anthropic", "--pool", "claude",
            "--kind", "weekly", "--model", "fable", "--expires"]
    cli.main([*args, "2026-12-23T23:00"])
    timed_id, status = capsys.readouterr().out.split()
    assert status == "available"
    monkeypatch.setenv("ANDVARI_QUOTA_URL", base + "/api/quota/ingest")
    cli.main([*args, "2026-12-24"])
    date_id, _ = capsys.readouterr().out.split()
    cli.main(["grant", "list"])
    listing = capsys.readouterr().out
    assert f"{timed_id}  anthropic/claude  weekly  fable  available  2026-12-23T22:00:00.000000Z" in listing
    assert f"{date_id}  anthropic/claude  weekly  fable  available  2026-12-24  manual" in listing
    cli.main(["grant", "used", timed_id])
    assert capsys.readouterr().out.strip() == f"{timed_id} redeemed"
    cli.main(["grant", "remove", date_id])
    assert capsys.readouterr().out.strip() == f"{date_id} removed"
    row, = client.get("/api/quota/grants", headers=HEADERS).json()["grants"]
    assert row["grant_id"] == timed_id and row["status"] == "redeemed"
    assert row["model"] == "fable" and row["expires_precision"] == "datetime"
    assert row["redeemed_at"]


def test_grant_management_requires_quota_key_and_only_updates_manual_grants(client):
    path = "/api/quota/grants"
    action = {"action": "remove", "grant_id": "api-grant"}
    assert client.get(path).status_code == 401
    assert client.post(path, json=action).status_code == 401
    grant = {"grant_id": "api-grant", "kind": "full", "title": "Full reset",
             "status": "available", "expires_at": "2026-12-26"}
    assert client.post("/api/quota/ingest", headers=HEADERS,
                       json=body(grants=[grant], grants_observed_at=OBSERVED)).status_code == 200
    assert client.post(path, headers=HEADERS, json=action).status_code == 404
    assert client.post(path, headers=HEADERS, json={**action, "action": "used"}).status_code == 404
    row, = client.get(path, headers=HEADERS).json()["grants"]
    assert row["status"] == "available" and row["source"] == "api"


@pytest.fixture
def opencode_db(tmp_path):
    path = tmp_path / "OpenCode usage?.db"
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("CREATE TABLE credential (integration_id TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO credential VALUES (?, ?)",
                     ("opencode-go", '{"type":"api","key":"fake-go-key"}'))
    conn.close()
    return path


def test_read_opencode_go(opencode_db, monkeypatch):
    def open_usage(request, timeout):
        assert request.full_url == collector.OPENCODE_USAGE_URL
        assert request.get_header("User-agent") == "Andvari"
        assert request.unredirected_hdrs["Authorization"] == "Bearer fake-go-key"
        assert "Authorization" not in request.headers
        assert timeout == 15
        usage = {name: {"percent": percent, "status": status, "resetsAt": RESET}
                 for name, percent, status in (("rolling", 99.5, "rate-limited"),
                                               ("weekly", 20, "ok"), ("monthly", 30, "ok"))}
        return BytesIO(json.dumps({"usage": usage}).encode())

    monkeypatch.setattr(collector.urllib.request, "urlopen", open_usage)
    rows = collector.read_opencode_go(opencode_db, dt.datetime.fromisoformat(OBSERVED))
    assert rows == [window(provider="opencode-go", pool="go", source="opencode",
                           plan_label="OpenCode Go", window_min=minutes, used_pct=used, status=status)
                    for minutes, used, status in ((300, 99.5, "rate-limited"),
                                                  (10080, 20, "ok"), (43200, 30, "ok"))]


def test_read_opencode_go_returns_empty_on_failure(opencode_db, monkeypatch):
    now = dt.datetime.fromisoformat(OBSERVED)
    missing = opencode_db.with_name("missing.db")
    assert collector.read_opencode_go(missing, now) == []
    assert not missing.exists()

    def broken(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(collector.urllib.request, "urlopen", broken)
    assert collector.read_opencode_go(opencode_db, now) == []
    monkeypatch.setattr(collector.urllib.request, "urlopen", lambda *a, **k: BytesIO(b"{"))
    assert collector.read_opencode_go(opencode_db, now) == []


def claude_data():
    return {"rate_limits": {
        "five_hour": {"used_percentage": 21.5, "resets_at": 1795550795},
        "seven_day": {"used_percentage": 51, "resets_at": "2026-11-26T01:00:01+01:00"},
    }, "extra": "This field is not a quota observation."}


def test_claude_parser_accepts_epoch_and_iso_resets():
    rows = collector.parse_claude(claude_data(), OBSERVED)
    assert [(w["window_min"], w["used_pct"], w["resets_at"]) for w in rows] == [
        (300, 21.5, "2026-11-24T20:06:35.000000Z"), (10080, 51, RESET),
    ]
    assert {w["plan_label"] for w in rows} == {"Claude Pro"}
    data = claude_data()
    data["rate_limits"]["five_hour"]["resets_at"] = "not a timestamp"
    data["rate_limits"]["seven_day"]["used_percentage"] = True
    assert [(w["window_min"], w["resets_at"]) for w in collector.parse_claude(data, OBSERVED)] == [(300, None)]
    assert collector.parse_claude({"model": {}}, OBSERVED) == []


def test_claude_statusline_is_silent_and_keeps_the_previous_snapshot(tmp_path):
    args = [sys.executable, str(Path(collector.__file__)), "--claude-statusline"]
    env = {**os.environ, "HOME": str(tmp_path)}
    result = subprocess.run(args, input=json.dumps(claude_data()), text=True,
                            capture_output=True, timeout=2, check=True, env=env)
    assert result.stdout == result.stderr == ""
    path = collector.Collector(tmp_path).claude
    initial = path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert len(json.loads(initial)) == 2 and "extra" not in initial
    for data in ("invalid json", "{}"):
        subprocess.run(args, input=data, text=True, timeout=2, check=True, env=env)
        assert path.read_text() == initial
    # Claude can stop writing without closing its pipe.
    with subprocess.Popen(args, stdin=subprocess.PIPE, env=env) as child:
        try:
            assert child.wait(timeout=2) == 0
        finally:
            if child.poll() is None:
                child.kill()
    assert path.read_text() == initial


def test_claude_statusline_can_start_detached_upload(tmp_path, monkeypatch):
    path = tmp_path / "claude.json"
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(claude_data())))
    calls = []

    def spawn(args, **options):
        assert path.exists()
        calls.append((args, options))

    monkeypatch.setattr(collector.subprocess, "Popen", spawn)
    collector.claude_statusline(path, push=True)
    [(args, options)] = calls
    assert args == [sys.executable, str(Path(collector.__file__).resolve()), "--once", "--claude"]
    assert options == dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, start_new_session=True)


def google_data():
    return {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
        {"name": "Gemini Models", "buckets": [
            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.99974,
             "reset_time": "2026-12-02T19:00:01Z"},
            {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.99896, "reset_time": RESET},
        ]},
        {"name": "Claude and GPT models", "buckets": [
            {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1,
             "reset_time": "1970-01-01T00:00:00Z"},
            {"id": "3p-5h", "window": "5h", "remaining_fraction": 1, "reset_time": "1970-01-01T00:00:00Z"},
        ]},
    ]}}}


def test_google_parser_rounds_and_drops_inactive_partner_windows():
    data = google_data()
    rows = collector.parse_google(data, OBSERVED)
    assert [(w["pool"], w["window_min"], w["used_pct"]) for w in rows] == [
        ("gemini", 10080, 0.03), ("gemini", 300, 0.1),
    ]
    groups = data["command"]["data"]["groups"]
    groups[0]["buckets"][0]["reset_time"] = "1970-01-01T00:00:00Z"
    groups[1]["buckets"][0]["remaining_fraction"] = 0.93
    groups[1]["buckets"][1]["reset_time"] = RESET
    rows = collector.parse_google(data, OBSERVED)
    assert rows[0]["resets_at"] is None
    assert [(w["pool"], w["window_min"], w["used_pct"], w["resets_at"]) for w in rows[2:]] == [
        ("3p", 10080, 7, None), ("3p", 300, 0, RESET),
    ]
    assert {w["plan_label"] for w in rows} == {"Google AI Pro"}
    assert collector.parse_google({"status": "ERROR"}, OBSERVED) == []


def test_google_probe_uses_cli_with_timeout(monkeypatch):
    def run(args, **options):
        assert args == ["agy", "-p", "/usage", "--output-format", "json"]
        assert options["timeout"] == 18 and options["check"]
        assert options["env"]["SSH_CONNECTION"] == "1"
        assert options["stdin"] == subprocess.DEVNULL
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(google_data()).encode())

    monkeypatch.setattr(collector.subprocess, "run", run)
    assert len(collector._probe_google()) == 2


@pytest.fixture
def local(tmp_path, monkeypatch):
    for name in ("ANDVARI_QUOTA_URL", "ANDVARI_QUOTA_KEY_FILE", "ANDVARI_MACHINE", "ANDVARI_PERSON"):
        monkeypatch.delenv(name, raising=False)
    c = collector.Collector(tmp_path)
    c.key_path.parent.mkdir()
    c.key_path.write_text(KEY + "\n")
    return c


def test_opencode_collector_cooldown(local, monkeypatch):
    at = 0
    probes, sent = [], []
    row = window(provider="opencode-go", pool="go", source="opencode", status="ok")

    def probe(path, now):
        probes.append(path)
        return [row] if len(probes) == 1 else []

    monkeypatch.setattr(collector.time, "monotonic", lambda: at)
    monkeypatch.setattr(collector, "read_opencode_go", probe)
    monkeypatch.setattr(collector, "_post", lambda url, key, payload: sent.append(payload))
    for at in (0, 299, 300, 301):
        assert local.collect({"opencode"})
    assert probes == [local.home / collector.OPENCODE_DB] * 2
    assert [p["windows"] for p in sent] == [[row]]


def test_collector_retries_api_upload_and_uses_codex_log_during_cooldown(local, monkeypatch):
    now, probes, log_reads, posts = [0], [], [], []
    api_window = window()
    log_window = window(observed_at="2026-11-25T20:01:00.000000Z")
    credit = {"provider": "openai", "pool": "codex", "available": 2, "applicable": 0,
              "observed_at": OBSERVED, "source": "codex"}
    signal = {"provider": "anthropic", "name": "possible_reset", "value_json": "true",
              "observed_at": OBSERVED}

    def codex_api(path, _):
        assert path == local.home / collector.CODEX_AUTH
        probes.append(now[0])
        return ([api_window], credit) if len(probes) == 1 else ([], None)

    def codex_log(path, cache):
        assert path == local.home / ".codex/sessions" and cache is local.codex_cache
        log_reads.append(now[0])
        return [log_window]

    def post(_url, _key, payload):
        posts.append(payload)
        if len(posts) == 1:
            raise TimeoutError

    monkeypatch.setattr(collector.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(collector, "read_codex_api", codex_api)
    monkeypatch.setattr(collector, "read_codex", codex_log)
    monkeypatch.setattr(collector, "read_claude_api", lambda *_: ([], [signal]))
    monkeypatch.setattr(collector, "_post", post)

    assert not local.collect({"codex", "claude"})
    assert local.collect({"codex", "claude"})
    now[0] = collector.CODEX_API_COOLDOWN_S - 1
    assert local.collect({"codex", "claude"})
    assert probes == [0] and log_reads == []
    assert posts == [body(api_window, credits=[credit], signals=[signal])] * 2
    now[0] += 1
    assert local.collect({"codex", "claude"})
    now[0] += 1
    assert local.collect({"codex", "claude"})
    assert probes == [0, 300] and log_reads == [300, 301]
    assert posts[2:] == [body(log_window)]


def test_collector_uploads_empty_grant_list_and_skips_failed_probe(local, monkeypatch):
    now, posts = [0], []
    results = iter([[], None])
    monkeypatch.setattr(collector.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(collector, "read_codex_api", lambda *_: ([], None))
    monkeypatch.setattr(collector, "read_codex_grants", lambda _: next(results))
    monkeypatch.setattr(collector, "_post", lambda _url, _key, payload: posts.append(payload))
    assert local.collect({"codex"})
    assert local.collect({"codex"})
    now[0] += collector.CODEX_API_COOLDOWN_S
    assert local.collect({"codex"})
    assert posts == [body(grants=[], grants_observed_at=posts[0]["grants_observed_at"])]


def test_google_gate_checks_mtime_cooldown_force_and_failure(local, monkeypatch):
    now, probes, sent = [1000], [], []
    monkeypatch.setattr(collector.time, "time", lambda: now[0])
    monkeypatch.setattr(collector, "_post", lambda _url, _key, payload: sent.append(payload))

    def probe():
        probes.append(now[0])
        if now[0] == 1300:
            raise subprocess.TimeoutExpired("agy", 18)
        return collector.parse_google(google_data(), collector._timestamp(now[0]))

    monkeypatch.setattr(collector, "_probe_google", probe)
    assert local.collect({"google"}) and probes == []
    conversations = local.home / ".gemini/antigravity-cli/conversations"
    conversations.mkdir(parents=True)
    older, current = conversations / "a.db", conversations / "b.db"
    older.touch()
    current.touch()
    os.utime(older, (900, 900))
    os.utime(current, (1000, 1000))
    assert local.collect({"google"}) and probes == [1000]
    assert len(sent) == 1
    # A change to an older file does not change the maximum mtime.
    os.utime(older, (950, 950))
    now[0] = 1299
    assert local.collect({"google"}) and probes == [1000]
    os.utime(current, (1299, 1299))
    assert local.collect({"google"}) and probes == [1000]
    now[0] = 1300
    assert not local.collect({"google"})
    state = json.loads(local.state_path.read_text())
    assert state["google"]["mtime"] == 1_000_000_000_000
    assert state["google"]["last_probe"] == 1300
    assert state["google"]["windows"] == sent[0]["windows"]
    now[0] = 1599
    assert local.collect({"google"}) and probes == [1000, 1300]
    now[0] = 1600
    assert local.collect({"google"}) and probes == [1000, 1300, 1600]
    now[0] = 1900
    assert local.collect({"google"}) and probes == [1000, 1300, 1600]
    assert local.collect({"google"}, force_google=True) and probes == [1000, 1300, 1600, 1900]


def test_google_probe_is_single_flight_even_when_forced(local, monkeypatch):
    def probe():
        pytest.fail("The collector ran a second probe.")

    monkeypatch.setattr(collector, "_probe_google", probe)
    local.data.mkdir(parents=True)
    with (local.data / "collector.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert local.collect({"google"}, force_google=True)
    assert not local.state_path.exists()


def test_collector_deduplicates_per_window_and_retries_failed_push(local, monkeypatch):
    posts = []
    rows = collector.parse_claude(claude_data(), OBSERVED)
    collector._write_json(local.claude, rows)

    def post(url, key, payload):
        assert url == collector.DEFAULT_URL and key == KEY
        assert payload["machine"] == "lab-host" and payload["person"] == "owner"
        posts.append(payload["windows"])
        if len(posts) == 1:
            raise TimeoutError

    monkeypatch.setattr(collector, "_post", post)
    assert not local.collect({"claude"})
    assert local.collect({"claude"})
    assert local.collect({"claude"})
    assert posts == [rows, rows]
    assert stat.S_IMODE(local.state_path.stat().st_mode) == 0o600
    changed = rows[0] | {"resets_at": RESET}
    collector._write_json(local.claude, [changed, rows[1]])
    assert local.collect({"claude"})
    assert posts[-1] == [changed]


def test_collector_posts_json_to_configured_endpoint_without_following_redirects(local, monkeypatch):
    calls = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, self.headers.get("X-Quota-Key"), payload))
            self.send_response(307 if self.path == "/redirect" else 200)
            if self.path == "/redirect":
                self.send_header("Location", "/received")
            self.end_headers()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as receiver:
        thread = threading.Thread(target=receiver.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{receiver.server_port}"
            monkeypatch.setenv("ANDVARI_QUOTA_KEY_FILE", str(local.key_path))
            monkeypatch.setenv("ANDVARI_QUOTA_URL", f"{base}/redirect")
            redirect = collector.Collector(local.home)
            rows = collector.parse_claude(claude_data(), OBSERVED)
            collector._write_json(local.claude, rows)
            assert not redirect.collect({"claude"})
            assert calls == [("/redirect", KEY, body(*rows))]
            monkeypatch.setenv("ANDVARI_QUOTA_URL", f"{base}/api/quota/ingest")
            assert collector.Collector(local.home).collect({"claude"})
            assert calls[-1] == ("/api/quota/ingest", KEY, body(*rows))
        finally:
            receiver.shutdown()
            thread.join()


def test_claude_api_reads_plan_windows_and_unknown_signals(monkeypatch, tmp_path):
    credentials = tmp_path / "credentials.json"
    credentials.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "token-123", "expiresAt": 1_800_000_000_000}}))
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return json.dumps({
                "five_hour": {"utilization": 100, "resets_at": "2026-12-01T22:50:00Z"},
                "seven_day": {"utilization": 71, "resets_at": "2026-12-02T18:00:00Z"},
                "member_dashboard_available": True, "extra_usage": {}, "limits": [],
                "meter": {}, "seven_day_breakdown": {}, "spend": {},
                "unused_offer": None, "possible_reset": {"available": 1},
                "zero_value": 0, "oversize": "x" * 2000, "exact_limit": "x" * 1998,
            }).encode()

    def urlopen(request, timeout):
        seen["url"] = request.full_url
        seen["headers"] = {k.lower(): v for k, v in request.header_items()}
        seen["timeout"] = timeout
        return Response()

    monkeypatch.setattr(collector.urllib.request, "urlopen", urlopen)
    now = dt.datetime(2026, 12, 1, 20, 0, tzinfo=dt.UTC)
    rows, signals = collector.read_claude_api(credentials, now)
    assert [(r["window_min"], r["used_pct"], r["resets_at"]) for r in rows] == [
        (300, 100, "2026-12-01T22:50:00.000000Z"),
        (10080, 71, "2026-12-02T18:00:00.000000Z"),
    ]
    assert seen["url"] == collector.CLAUDE_USAGE_URL
    assert seen["headers"]["authorization"] == "Bearer token-123"
    assert seen["headers"]["anthropic-beta"] == collector.CLAUDE_OAUTH_BETA
    assert seen["timeout"] == 15
    assert signals == [
        {"provider": "anthropic", "observed_at": "2026-12-01T20:00:00.000000Z",
         "name": name, "value_json": json.dumps(value, separators=(",", ":"))}
        for name, value in (("possible_reset", {"available": 1}), ("zero_value", 0),
                            ("exact_limit", "x" * 1998))
    ]


def test_claude_api_skips_expired_or_missing_token(monkeypatch, tmp_path):
    expired = tmp_path / "expired.json"
    expired.write_text(json.dumps({"claudeAiOauth": {"accessToken": "t", "expiresAt": 1}}))
    monkeypatch.setattr(collector.urllib.request, "urlopen",
                        lambda *args, **kwargs: pytest.fail("no request expected"))
    now = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
    assert collector.read_claude_api(expired, now) == ([], [])
    assert collector.read_claude_api(tmp_path / "missing.json", now) == ([], [])
