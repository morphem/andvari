"""Collect subscription quota observations in lab-host."""

import argparse
import datetime as dt
import fcntl
import heapq
import http.client
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from pathlib import Path

DEFAULT_URL = "http://192.168.1.10:4195/api/quota/ingest"
GOOGLE_COOLDOWN_S = 300
WATCH_S = 15
RECENT_CODEX_FILES = 8
STATUSLINE_BUDGET_S = 0.25  # Leave time for Python startup within the 0.5 s limit.
CODEX_AUTH = ".codex/auth.json"
CODEX_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
CODEX_GRANTS_URL = "https://chatgpt.com/backend-api/wham/rate-limit-reset-credits"
CODEX_API_COOLDOWN_S = 300
CLAUDE_CREDENTIALS = ".claude/.credentials.json"
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_OAUTH_BETA = "oauth-2025-04-20"
CLAUDE_API_COOLDOWN_S = 300  # The watch loop ticks every 15 s; do not query Anthropic each time.
CLAUDE_API_IGNORED_KEYS = {
    "five_hour", "seven_day", "extra_usage", "limits", "meter", "spend",
    "seven_day_breakdown", "member_dashboard_available", "email", "user_id", "account_id",
}
SIGNAL_VALUE_LIMIT = 2000
OPENCODE_DB = ".local/share/opencode/opencode.db"
OPENCODE_USAGE_URL = "https://opencode.ai/inference/go/v1/usage"
OPENCODE_API_COOLDOWN_S = 300
SOURCES = ("codex", "claude", "google", "opencode")


def _object(value) -> dict:
    return value if isinstance(value, dict) else {}


def _array(value) -> list:
    return value if isinstance(value, list) else []


def _utc_text(value: dt.datetime) -> str:
    return value.astimezone(dt.UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _timestamp(value) -> str | None:
    try:
        if type(value) in (int, float):
            stamp = dt.datetime.fromtimestamp(value, dt.UTC)
        elif isinstance(value, str):
            stamp = dt.datetime.fromisoformat(value)
            if stamp.tzinfo is None:
                return None
        else:
            return None
        return _utc_text(stamp)
    except (ValueError, OverflowError, OSError):
        return None


def _percent(value) -> bool:
    return type(value) in (int, float) and 0 <= value <= 100


def _window(provider, pool, minutes, used, reset, observed, source, plan) -> dict:
    return {"provider": provider, "pool": pool, "window_min": minutes, "used_pct": used,
            "resets_at": _timestamp(reset), "observed_at": observed,
            "source": source, "plan_label": plan}


def parse_codex(event: dict) -> list[dict]:
    event = _object(event)
    limits = _object(_object(event.get("payload")).get("rate_limits"))
    observed = _timestamp(event.get("timestamp"))
    if not observed:
        return []
    pool = limits.get("limit_id") or "codex"
    if not isinstance(pool, str):
        return []
    plan = "ChatGPT Plus" if limits.get("plan_type") == "plus" else None
    windows = []
    for name in ("primary", "secondary"):
        bucket = _object(limits.get(name))
        used, minutes = bucket.get("used_percent"), bucket.get("window_minutes")
        if _percent(used) and type(minutes) is int and minutes in (300, 10080):
            windows.append(_window("openai", pool, minutes, used, bucket.get("resets_at"),
                                   observed, "codex", plan))
    return windows


def _mtimes(paths):
    for path in paths:
        try:
            stat = path.stat()
            yield stat.st_mtime_ns, stat.st_size, path
        except OSError:
            continue


def _read_codex_file(path: Path) -> list[dict]:
    latest = []
    try:
        with path.open("rb") as file:
            for line in file:
                if b'"rate_limits"' not in line:
                    continue
                try:
                    windows = parse_codex(json.loads(line))
                except (ValueError, RecursionError):
                    continue
                if windows and (not latest or windows[0]["observed_at"] >= latest[0]["observed_at"]):
                    latest = windows
    except OSError:
        return []
    return latest


def read_codex(sessions: Path, cache: dict | None = None) -> list[dict]:
    """Find the latest event across the most recently modified session files."""
    recent = heapq.nlargest(RECENT_CODEX_FILES, _mtimes(sessions.rglob("*.jsonl")))
    old = cache.copy() if cache is not None else {}
    fresh = {}
    for mtime, size, path in recent:
        key = (mtime, size, path)
        fresh[key] = old[key] if key in old else _read_codex_file(path)
    if cache is not None:
        cache.clear()
        cache.update(fresh)
    return max((rows for rows in fresh.values() if rows),
               key=lambda rows: rows[0]["observed_at"], default=[])


def _read_codex_endpoint(auth_path: Path, url: str) -> dict:
    tokens = _object(_object(_read_json(auth_path)).get("tokens"))
    token, account = tokens.get("access_token"), tokens.get("account_id")
    if not isinstance(token, str) or not token or not isinstance(account, str) or not account:
        return {}
    request = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    request.add_unredirected_header("ChatGPT-Account-Id", account)
    with urllib.request.build_opener(_NoRedirect()).open(request, timeout=15) as response:
        return _object(json.load(response))


def read_codex_api(auth_path: Path, now: dt.datetime) -> tuple[list[dict], dict | None]:
    """Read quota windows and reset credits with the Codex CLI token."""
    try:
        body = _read_codex_endpoint(auth_path, CODEX_USAGE_URL)

        observed = _utc_text(now)
        plan = "ChatGPT Plus" if body.get("plan_type") == "plus" else None
        limits = _object(body.get("rate_limit"))
        windows = []
        for name in ("primary_window", "secondary_window"):
            bucket = _object(limits.get(name))
            used, seconds = bucket.get("used_percent"), bucket.get("limit_window_seconds")
            if _percent(used) and type(seconds) is int and seconds in (18000, 604800):
                windows.append(_window("openai", "codex", seconds // 60, used, bucket.get("reset_at"),
                                       observed, "codex", plan))
        counts = _object(body.get("rate_limit_reset_credits"))
        available = counts.get("available_count")
        applicable = counts.get("applicable_available_count")
        credit = None
        if all(type(count) is int and 0 <= count <= 2**63 - 1 for count in (available, applicable)):
            credit = {"provider": "openai", "pool": "codex", "available": available,
                      "applicable": applicable, "observed_at": observed, "source": "codex"}
        return windows, credit
    except Exception:
        # A local quota read must still work when the provider API fails.
        return [], None


def read_codex_grants(auth_path: Path) -> list[dict] | None:
    """Read the complete Codex grant list, or return None on failure."""
    try:
        credits = _read_codex_endpoint(auth_path, CODEX_GRANTS_URL).get("credits")
        if not isinstance(credits, list):
            return None
        grants = []
        for credit in credits:
            grant_id, title, status = credit["id"], credit["title"], credit["status"]
            if not all(isinstance(value, str) and value for value in (grant_id, title, status)):
                return None
            kind = {"Full reset (Weekly + 5 hr)": "full", "Weekly reset": "weekly",
                    "5-hour reset": "5h"}.get(title)
            if kind is None and credit.get("reset_type") == "codex_rate_limits":
                kind = "full"
            expiry = credit["expires_at"]
            if isinstance(expiry, str) and len(expiry) == 10:
                expiry = dt.date.fromisoformat(expiry).isoformat()
            else:
                expiry = _timestamp(expiry)
            if kind is None or expiry is None:
                return None
            grants.append({"grant_id": grant_id, "kind": kind, "title": title, "status": status,
                           "granted_at": _timestamp(credit.get("granted_at")), "expires_at": expiry,
                           "redeemed_at": _timestamp(credit.get("redeemed_at"))})
        return grants
    except Exception:
        # A failed or partial list cannot confirm that any grant disappeared.
        return None


def parse_claude(data: dict, observed: str) -> list[dict]:
    limits = _object(_object(data).get("rate_limits"))
    windows = []
    for name, minutes in (("five_hour", 300), ("seven_day", 10080)):
        bucket = _object(limits.get(name))
        used = bucket.get("used_percentage")
        if _percent(used):
            windows.append(_window("anthropic", "claude", minutes, used, bucket.get("resets_at"),
                                   observed, "claude", "Claude Pro"))
    return windows


def read_claude_api(credentials: Path, now: dt.datetime) -> tuple[list[dict], list[dict]]:
    """Read plan limits from the OAuth usage endpoint that Claude Code and Paseo use.

    The statusline only runs in an interactive terminal, so Remote Control sessions never
    refresh the snapshot. The caller can use the statusline snapshot if the request fails.
    """
    payload = _object(_read_json(credentials))
    oauth = _object(payload.get("claudeAiOauth"))
    token = oauth.get("accessToken")
    expires = oauth.get("expiresAt")
    if not isinstance(token, str) or not token:
        return [], []
    if type(expires) in (int, float) and expires <= now.timestamp() * 1000:
        return [], []
    request = urllib.request.Request(CLAUDE_USAGE_URL, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "anthropic-beta": CLAUDE_OAUTH_BETA,
    })
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            body = _object(json.load(response))
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        return [], []
    observed = _utc_text(now)
    windows = []
    for name, minutes in (("five_hour", 300), ("seven_day", 10080)):
        bucket = _object(body.get(name))
        used = bucket.get("utilization")
        if _percent(used):
            windows.append(_window("anthropic", "claude", minutes, used, bucket.get("resets_at"),
                                   observed, "claude", "Claude Pro"))
    signals = []
    for name, value in body.items():
        if not name or name in CLAUDE_API_IGNORED_KEYS or value is None:
            continue
        try:
            value_json = json.dumps(value, separators=(",", ":"), allow_nan=False)
        except (ValueError, RecursionError):
            continue
        if len(value_json) <= SIGNAL_VALUE_LIMIT:
            signals.append({"provider": "anthropic", "name": name, "value_json": value_json,
                            "observed_at": observed})
    return windows, signals


def read_opencode_go(db_path: Path, now: dt.datetime) -> list[dict]:
    """Read quota windows with the OpenCode Go credential."""
    try:
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            row = conn.execute("SELECT value FROM credential WHERE integration_id = ?",
                               ("opencode-go",)).fetchone()
        key = _object(json.loads(row[0])).get("key") if row else None
        if not isinstance(key, str) or not key or not key.isascii() or not key.isprintable():
            return []
        request = urllib.request.Request(OPENCODE_USAGE_URL, headers={
            "Accept": "application/json", "User-Agent": "Andvari",
        })
        request.add_unredirected_header("Authorization", f"Bearer {key}")
        with urllib.request.urlopen(request, timeout=15) as response:
            usage = _object(_object(json.load(response)).get("usage"))

        observed = _utc_text(now)
        windows = []
        # 43200 labels the billing month. Its actual length can vary.
        for name, minutes in (("rolling", 300), ("weekly", 10080), ("monthly", 43200)):
            bucket = _object(usage.get(name))
            used, status, reset = bucket.get("percent"), bucket.get("status"), bucket.get("resetsAt")
            if not _percent(used) or status not in ("ok", "rate-limited"):
                return []
            window = _window("opencode-go", "go", minutes, used, reset, observed,
                             "opencode", "OpenCode Go")
            if reset is not None and window["resets_at"] is None:
                return []
            windows.append({**window, "status": status})
        return windows
    except Exception:
        # Do not expose credentials or response data on failure.
        return []


def parse_google(data: dict, observed: str) -> list[dict]:
    data = _object(data)
    if data.get("status") != "SUCCESS":
        return []
    groups = _object(_object(data.get("command")).get("data")).get("groups")
    windows = []
    for group in _array(groups):
        for bucket in _array(_object(group).get("buckets")):
            bucket = _object(bucket)
            kind, ident = bucket.get("window"), bucket.get("id")
            fraction, reset = bucket.get("remaining_fraction"), bucket.get("reset_time")
            if not isinstance(ident, str) or kind not in ("5h", "weekly"):
                continue
            if type(fraction) not in (int, float) or not 0 <= fraction <= 1:
                continue
            pool = ident.removesuffix(f"-{kind}")
            if isinstance(reset, str) and reset.startswith("1970-01-01"):
                reset = None
            if ident.startswith("3p-") and fraction == 1 and _timestamp(reset) is None:
                continue
            windows.append(_window("google", pool, 300 if kind == "5h" else 10080,
                                   round((1.0 - fraction) * 100.0, 2), reset, observed,
                                   "antigravity", "Google AI Pro"))
    return windows


def _read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError, RecursionError):
        return None


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            json.dump(value, file, separators=(",", ":"))
            file.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def _statusline_timeout(_signal, _frame):
    raise TimeoutError


def claude_statusline(snapshot: Path, push: bool) -> None:
    """Save only quota data. Do not wait for the network or print to Claude."""
    handler = signal.signal(signal.SIGALRM, _statusline_timeout)
    signal.setitimer(signal.ITIMER_REAL, STATUSLINE_BUDGET_S)
    try:
        data = json.load(sys.stdin)
        windows = parse_claude(data, _utc_text(dt.datetime.now(dt.UTC)))
        if not windows:
            return
        _write_json(snapshot, windows)
        if push:
            subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--once", "--claude"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
    except (OSError, ValueError, RecursionError):
        pass
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, handler)


def _probe_google() -> list[dict]:
    result = subprocess.run(
        ["agy", "-p", "/usage", "--output-format", "json"], timeout=18, check=True,
        env={**os.environ, "SSH_CONNECTION": "1"}, capture_output=True, stdin=subprocess.DEVNULL,
    )
    windows = parse_google(json.loads(result.stdout), _utc_text(dt.datetime.now(dt.UTC)))
    if not windows:
        raise ValueError("No Google quota windows.")
    return windows


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _post(url: str, key: str, body: dict) -> None:
    with quota_request(url, key, body):
        pass


def quota_request(url: str, key: str, body: dict | None = None):
    request = urllib.request.Request(
        url, data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "X-Quota-Key": key},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    return opener.open(request, timeout=2)


def quota_url() -> str:
    url = os.environ.get("ANDVARI_QUOTA_URL") or DEFAULT_URL
    if urllib.parse.urlsplit(url).path in ("", "/"):
        return url.rstrip("/") + "/api/quota/ingest"
    return url


def quota_key_path(home: Path) -> Path:
    return Path(os.environ.get("ANDVARI_QUOTA_KEY_FILE")
                or home / ".config/andvari_quota_key").expanduser()


class Collector:
    def __init__(self, home: Path):
        self.home = home
        self.data = home / ".local/share/andvari-quota"
        self.claude = self.data / "claude.json"
        self.claude_api_at = float("-inf")
        self.claude_api_windows: list[dict] = []
        self.claude_api_signals: list[dict] = []
        self.state_path = self.data / "state.json"
        self.codex_cache: dict = {}
        self.codex_api_at = float("-inf")
        self.codex_api_windows: list[dict] = []
        self.codex_api_credit: dict | None = None
        self.codex_grant_snapshot: dict = {}
        self.opencode_api_at = float("-inf")
        self.opencode_api_windows: list[dict] = []
        self.url = quota_url()
        self.key_path = quota_key_path(home)
        self.machine = os.environ.get("ANDVARI_MACHINE", "lab-host")
        self.person = os.environ.get("ANDVARI_PERSON", "owner")

    def _google(self, state: dict, force: bool) -> tuple[list[dict], bool]:
        conversations = self.home / ".gemini/antigravity-cli/conversations"
        mtime = max((mtime for mtime, _, _ in _mtimes(conversations.glob("*.db"))), default=None)
        now = time.time()
        google = state.setdefault("google", {})
        if not force and (mtime is None or mtime == google.get("mtime")
                          or now - google.get("last_probe", float("-inf")) < GOOGLE_COOLDOWN_S):
            return google.get("windows", []), True

        # Record the attempt first. A failed or interrupted probe also starts the cooldown.
        google["last_probe"] = now
        _write_json(self.state_path, state)
        try:
            windows = _probe_google()
        except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
            print("Google quota probe failed. Kept the last observation.", file=sys.stderr)
            return google.get("windows", []), False
        google.update(mtime=mtime, windows=windows)
        _write_json(self.state_path, state)
        return windows, True

    def _push(self, state: dict, windows: list[dict], credits: list[dict], signals: list[dict],
              grant_snapshot: dict) -> bool:
        sent = state.setdefault("sent", {})
        payload = {"machine": self.machine, "person": self.person, "windows": []}
        fingerprints = {}
        for section, rows, key_fields, value_fields in (
            ("windows", windows, ("pool", "window_min"), ("used_pct", "resets_at")),
            ("credits", credits, ("pool",), ("available", "applicable")),
            ("signals", signals, ("name",), ("value_json",)),
        ):
            for row in rows:
                identity = [self.url, self.machine, self.person, row["provider"]]
                if section != "windows":
                    identity.append(section)
                identity.extend(row[field] for field in key_fields)
                key = json.dumps(identity, separators=(",", ":"))
                fingerprint = [row["observed_at"], *(row[field] for field in value_fields)]
                if section == "windows" and "status" in row:
                    fingerprint.append(row["status"])
                previous = sent.get(key)
                if previous and (previous == fingerprint or previous[0] > fingerprint[0]):
                    continue
                payload.setdefault(section, []).append(row)
                fingerprints[key] = fingerprint
        if grant_snapshot:
            key = json.dumps([self.url, self.machine, self.person, "openai", "grants"], separators=(",", ":"))
            fingerprint = [grant_snapshot["grants_observed_at"]]
            if key not in sent or sent[key] < fingerprint:
                payload.update(grant_snapshot)
                fingerprints[key] = fingerprint
        if not fingerprints:
            return True
        try:
            key = self.key_path.read_text().strip()
            if not key:
                raise ValueError("Empty key.")
            _post(self.url, key, payload)
        except (OSError, ValueError) as error:
            message = f"HTTP {error.code}." if isinstance(error, urllib.error.HTTPError) else (
                "Check the quota URL and key file.")
            print(f"Quota push failed. {message}", file=sys.stderr)
            return False
        sent.update(fingerprints)
        _write_json(self.state_path, state)
        return True

    def collect(self, sources: set[str], force_google: bool = False) -> bool:
        self.data.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.data / "collector.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            state = _object(_read_json(self.state_path))
            windows, credits, signals = [], [], []
            grant_snapshot = {}
            if "codex" in sources:
                if time.monotonic() - self.codex_api_at >= CODEX_API_COOLDOWN_S:
                    auth = self.home / CODEX_AUTH
                    now = dt.datetime.now(dt.UTC)
                    self.codex_api_windows, self.codex_api_credit = read_codex_api(auth, now)
                    grants = read_codex_grants(auth)
                    if grants is not None:
                        self.codex_grant_snapshot = {"grants": grants, "grants_observed_at": _utc_text(now)}
                    self.codex_api_at = time.monotonic()
                grant_snapshot = self.codex_grant_snapshot
                windows.extend(self.codex_api_windows or read_codex(
                    self.home / ".codex/sessions", self.codex_cache))
                if self.codex_api_credit is not None:
                    credits.append(self.codex_api_credit)
            if "claude" in sources:
                if time.monotonic() - self.claude_api_at >= CLAUDE_API_COOLDOWN_S:
                    api, discovered = read_claude_api(self.home / CLAUDE_CREDENTIALS,
                                                     dt.datetime.now(dt.UTC))
                    self.claude_api_at = time.monotonic()
                    if api:
                        self.claude_api_windows = api
                    if api or discovered:
                        self.claude_api_signals = discovered
                windows.extend(self.claude_api_windows or _array(_read_json(self.claude)))
                signals.extend(self.claude_api_signals)
            if "opencode" in sources:
                if time.monotonic() - self.opencode_api_at >= OPENCODE_API_COOLDOWN_S:
                    api = read_opencode_go(self.home / OPENCODE_DB, dt.datetime.now(dt.UTC))
                    self.opencode_api_at = time.monotonic()
                    if api:
                        self.opencode_api_windows = api
                windows.extend(self.opencode_api_windows)
            ok = True
            if "google" in sources:
                google, ok = self._google(state, force_google)
                windows.extend(google)
            return self._push(state, windows, credits, signals, grant_snapshot) and ok


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Collect once (default).")
    mode.add_argument("--watch", action="store_true", help="Check local files every 15 seconds.")
    mode.add_argument("--claude-statusline", action="store_true", help="Save the Claude stdin snapshot.")
    parser.add_argument("--push", action="store_true", help="Start a detached Claude snapshot push.")
    parser.add_argument("--force-google", action="store_true", help="Probe Google now with --once.")
    for source in SOURCES:
        parser.add_argument(f"--{source}", action="store_true", help=f"Select the {source} source.")
    args = parser.parse_args(argv)
    sources = {source for source in SOURCES if getattr(args, source)}
    collector = Collector(Path.home())
    if args.claude_statusline:
        if sources or args.force_google:
            parser.error("--claude-statusline does not take source options.")
        claude_statusline(collector.claude, args.push)
        return 0
    if args.push:
        parser.error("--push requires --claude-statusline.")
    sources = sources or set(SOURCES)
    if args.force_google and (not args.once or "google" not in sources):
        parser.error("--force-google requires --once and the Google source.")
    try:
        while True:
            try:
                ok = collector.collect(sources, args.force_google)
            except OSError:
                print("Quota collection failed. Check the local data directory.", file=sys.stderr)
                ok = False
            if not args.watch:
                return 0 if ok else 1
            time.sleep(WATCH_S)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
