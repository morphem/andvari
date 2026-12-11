import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from andvari import mcp_server, quota_collector

LAUNCHER = Path(__file__).resolve().parents[1] / "tools/andvari-mcp"
NOW_PAYLOAD = {"generated_at": "2026-12-10T02:30:00Z", "pools": [], "ranking": [
    {"provider": "openai", "pool": "codex", "reason_code": "credits_available",
     "params": {"credits_available": 2}},
]}


@pytest.fixture
def fake_api():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            target = urlsplit(self.path)
            requests.append((target.path, parse_qs(target.query)))
            if target.path == "/api/insights":
                self.send_error(503)
                return
            data = NOW_PAYLOAD if target.path == "/api/now" else {"path": target.path}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}/", requests
        finally:
            httpd.shutdown()
            thread.join()


def rpc(method, ident=None, **params):
    message = {"jsonrpc": "2.0", "method": method, "params": params}
    if ident is not None:
        message["id"] = ident
    return message


def test_stdio_handshake_and_http_tools(fake_api, tmp_path):
    base, requests = fake_api
    shortcut = tmp_path / "andvari-mcp"
    shortcut.symlink_to(LAUNCHER)
    messages = [rpc("initialize", 1, protocolVersion="2025-11-25"), rpc("notifications/initialized"),
                rpc("ping", 2), rpc("tools/list", 3), rpc("tools/call", 4, name="now"),
                rpc("tools/call", 5, name="usage", arguments={"days": "all", "week": False}),
                rpc("tools/call", 6, name="quota"), rpc("tools/call", 7, name="quota_events"),
                rpc("tools/call", 8, name="insights")]
    result = subprocess.run([str(shortcut)], cwd=tmp_path, env={**os.environ, "ANDVARI_URL": base},
                            input="\n".join(map(json.dumps, messages)) + "\n", text=True,
                            capture_output=True, timeout=10, check=True)
    responses = [json.loads(line) for line in result.stdout.splitlines()]
    assert not result.stderr
    assert [r["id"] for r in responses] == list(range(1, 9))
    initialized, ping, listing, now, usage, quota, events, error = [r["result"] for r in responses]
    assert initialized["protocolVersion"] == "2025-11-25"
    assert initialized["serverInfo"]["name"] == "andvari"
    assert initialized["capabilities"] == {"tools": {}}
    assert ping == {}
    assert {t["name"] for t in listing["tools"]} == {"now", "quota", "quota_events", "usage", "insights"}
    assert all(t["annotations"]["readOnlyHint"] for t in listing["tools"])
    assert now["content"][0]["text"] == "openai/codex. 2 reset credits are available."
    assert json.loads(now["content"][1]["text"]) == NOW_PAYLOAD
    assert json.loads(usage["content"][0]["text"]) == {"path": "/api/usage"}
    assert json.loads(quota["content"][0]["text"]) == {"path": "/api/quota"}
    assert json.loads(events["content"][0]["text"]) == {"path": "/api/quota/events"}
    assert error == {"content": [{"type": "text", "text": "Andvari returned HTTP 503."}], "isError": True}
    assert requests == [("/api/now", {}), ("/api/usage", {"days": ["all"], "week": ["false"]}),
                        ("/api/quota", {}), ("/api/quota/events", {}), ("/api/insights", {})]


def test_now_summary_includes_reset_value_and_plan():
    data = {"ranking": [{**NOW_PAYLOAD["ranking"][0], "reason_code": "reset_worth_it"}],
            "pools": [{"provider": "anthropic", "pool": "claude",
                       "reset_value": {"kind": "keep", "regains_pct": 94, "usable_until": "2026-12-16T18:00Z"},
                       "reset_grants": [{"model": None, "title": "Weekly reset",
                                         "expires_at": "2026-12-22T23:00Z", "expiry_assumption": "start_of_day",
                                         "cycle_conflict": False, "planned_after": None,
                                         "advice_code": "use_when_blocked_early"}]}]}
    summary = mcp_server._summary(data)
    assert "A reset grant can restore access now." in summary
    assert "A reset restores 94% until 2026-12-16T18:00Z." in summary
    assert "The cutoff is the start of the day in Warsaw." in summary
    assert "Use at a block with at least 48 hours until the weekly reset." in summary


def test_mcp_defaults_and_invalid_arguments():
    assert quota_collector.DEFAULT_URL == mcp_server.DEFAULT_URL + "/api/quota/ingest"
    initialized = mcp_server.handle(rpc("initialize", 1))
    assert initialized["result"]["protocolVersion"] == mcp_server.FALLBACK_PROTOCOL
    result = mcp_server.handle(rpc("tools/call", 2, name="usage", arguments={"week": "false"}))
    assert result["error"]["code"] == -32602
    assert mcp_server.handle(rpc("ping", float("nan")))["error"]["code"] == -32600
