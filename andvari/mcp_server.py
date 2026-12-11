"""Serve read-only Andvari tools over MCP stdio."""

import http.client
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

from .quota_collector import DEFAULT_URL as QUOTA_INGEST_URL

DEFAULT_URL = QUOTA_INGEST_URL.removesuffix("/api/quota/ingest")
FALLBACK_PROTOCOL = "2025-06-18"
HTTP_TIMEOUT_S = 30
SUMMARY_LIMIT = 3

ENDPOINTS = {
    "now": ("/api/now", "Get quota rankings, reset values, and grant plans in English."),
    "quota": ("/api/quota", "Get the latest quota windows for each machine and person."),
    "quota_events": ("/api/quota/events", "Get recent quota resets, reset credits, and signals."),
    "usage": ("/api/usage", "Get daily usage, totals, and subscription value."),
    "insights": ("/api/insights", "Get the ranked ledger insights in Polish."),
}
USAGE_PARAMS = {
    "days": {"type": ["integer", "string"], "description": "Use 1 to 3660 days or all. The default is 7."},
    "week": {"type": "boolean", "description": "Use the period from Monday to today."},
}
TOOLS = [{"name": name, "description": description, "annotations": {"readOnlyHint": True},
          "inputSchema": {"type": "object", "additionalProperties": False,
                          "properties": USAGE_PARAMS if name == "usage" else {}}}
         for name, (_, description) in ENDPOINTS.items()]


def _summary(data: dict) -> str:
    ranking = data["ranking"]
    if not ranking:
        return "No quota observations are available."
    lines = []
    reasons = {"stale": "The quota data is more than two hours old.",
               "reset_worth_it": "A reset grant can restore access now.",
               "weekly_unknown": "The time of the next weekly reset is unknown."}
    blocks = {"blocked_5h": "5-hour", "blocked_weekly": "weekly", "blocked_monthly": "monthly"}
    for row in ranking[:SUMMARY_LIMIT]:
        code, params = row["reason_code"], row["params"]
        if code in blocks:
            until = params["blocked_until"]
            text = f"The {blocks[code]} window blocks use"
            text += f" until {until}." if until else ". The reset time is unknown."
        elif code == "credits_available":
            count = params["credits_available"]
            text = "One reset credit is available." if count == 1 else f"{count} reset credits are available."
        elif code == "peak_multiplier":
            count = len(params["peak_models"])
            text = f"Peak cost applies to {count} of the models."
        elif code in ("expires_soon", "plenty_left"):
            text = f"The weekly window resets in {params['weekly_hours_to_reset']:.2f} hours."
        else:
            text = reasons.get(code, "See the quota data for details.")
        lines.append(f"{row['provider']}/{row['pool']}. {text}")
    advice = {"use_when_blocked_early": "Use at a block with at least 48 hours until the weekly reset.",
              "use_at_next_block": "Use at the next block.",
              "use_now_or_lose": "Use before the grant expires."}
    for pool in data.get("pools", []):
        grants = pool.get("reset_grants", [])
        if not grants:
            continue
        prefix = f"{pool['provider']}/{pool['pool']}"
        value = pool.get("reset_value")
        if value and value["kind"] == "restart":
            lines.append(f"{prefix}. A reset saves {value['saves_hours']:.2f} hours of waiting.")
            lines.append(f"The weekly reset moves from {value['next_reset_before']} to {value['next_reset_after']}.")
        elif value and value["kind"] == "keep":
            lines.append(f"{prefix}. A reset restores {value['regains_pct']:g}% until {value['usable_until']}.")
        for grant in grants:
            model = f" ({grant['model']})" if grant["model"] else ""
            cutoff = " The cutoff is the start of the day in Warsaw." if grant["expiry_assumption"] else ""
            lines.append(f"{prefix}. {grant['title']}{model} expires at {grant['expires_at']}.{cutoff}")
            if grant["cycle_conflict"]:
                lines.append("The plan has no free weekly cycle before expiry.")
            else:
                if grant["planned_after"]:
                    lines.append(f"The planned weekly cycle starts at {grant['planned_after']}.")
                lines.append(advice[grant["advice_code"]])
    return "\n".join(lines)


def _get(path: str, args: dict) -> dict:
    base = (os.environ.get("ANDVARI_URL") or DEFAULT_URL).rstrip("/")
    query = urllib.parse.urlencode(args)
    request = urllib.request.Request(base + path + (f"?{query}" if query else ""),
                                     headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_S) as response:
        data = json.load(response)
    if not isinstance(data, dict):
        raise ValueError("Invalid Andvari response.")
    return data


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


def _result(mid, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def _call_tool(mid, params: dict) -> dict:
    name = params.get("name")
    if not isinstance(name, str) or name not in ENDPOINTS:
        return _error(mid, -32602, "Select an Andvari tool.")
    args = params.get("arguments", {})
    if not isinstance(args, dict) or args.keys() - (USAGE_PARAMS.keys() if name == "usage" else set()):
        return _error(mid, -32602, "Use the parameters in the tool schema.")
    if "days" in args and type(args["days"]) not in (int, str):
        return _error(mid, -32602, "Use a number of days or all.")
    if "week" in args:
        if type(args["week"]) is not bool:
            return _error(mid, -32602, "Use true or false for week.")
        args = {**args, "week": str(args["week"]).lower()}
    try:
        data = _get(ENDPOINTS[name][0], args)
        content = [_text(_summary(data))] if name == "now" else []
        content.append(_text(json.dumps(data, ensure_ascii=False, allow_nan=False)))
        return _result(mid, {"content": content})
    except urllib.error.HTTPError as error:
        message = f"Andvari returned HTTP {error.code}."
    except (OSError, ValueError, http.client.HTTPException, KeyError, TypeError, RecursionError):
        message = "Cannot read the Andvari API response."
    return _result(mid, {"content": [_text(message)], "isError": True})


def handle(msg) -> dict | None:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _error(None, -32600, "Use a JSON-RPC 2.0 request.")
    if "id" not in msg:
        return None
    method, mid = msg["method"], msg["id"]
    if type(mid) not in (int, str):
        return _error(None, -32600, "Use an integer or string request ID.")
    params = msg.get("params", {})
    if not isinstance(params, dict):
        return _error(mid, -32602, "Use an object for the request parameters.")
    if method == "initialize":
        asked = params.get("protocolVersion")
        return _result(mid, {"protocolVersion": asked if isinstance(asked, str) and asked else FALLBACK_PROTOCOL,
                             "capabilities": {"tools": {}},
                             "serverInfo": {"name": "andvari", "version": "1.0"}})
    if method == "ping":
        return _result(mid, {})
    if method == "tools/list":
        return _result(mid, {"tools": TOOLS})
    if method == "tools/call":
        return _call_tool(mid, params)
    return _error(mid, -32601, "Unknown method.")


def main() -> None:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            response = handle(json.loads(line))
        except (ValueError, RecursionError):
            response = _error(None, -32700, "Invalid JSON.")
        if response is not None:
            print(json.dumps(response, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
