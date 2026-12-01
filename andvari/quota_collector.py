"""Collect subscription quota observations in lab-host."""

import argparse
import datetime as dt
import fcntl
import heapq
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_URL = "http://192.168.1.10:4195/api/quota/ingest"
GOOGLE_COOLDOWN_S = 300
WATCH_S = 15
RECENT_CODEX_FILES = 8
STATUSLINE_BUDGET_S = 0.25  # Leave time for Python startup within the 0.5 s limit.
CLAUDE_CREDENTIALS = ".claude/.credentials.json"
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_OAUTH_BETA = "oauth-2025-04-20"
CLAUDE_API_COOLDOWN_S = 300  # The watch loop ticks every 15 s; do not query Anthropic each time.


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


def read_claude_api(credentials: Path, now: dt.datetime) -> list[dict]:
    """Read plan limits from the OAuth usage endpoint that Claude Code and Paseo use.

    The statusline only runs in an interactive terminal, so Remote Control sessions never
    refresh the snapshot. Return an empty list on any failure; the caller falls back to the
    statusline snapshot.
    """
    payload = _object(_read_json(credentials))
    oauth = _object(payload.get("claudeAiOauth"))
    token = oauth.get("accessToken")
    expires = oauth.get("expiresAt")
    if not isinstance(token, str) or not token:
        return []
    if type(expires) in (int, float) and expires <= now.timestamp() * 1000:
        return []
    request = urllib.request.Request(CLAUDE_USAGE_URL, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "anthropic-beta": CLAUDE_OAUTH_BETA,
    })
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            body = json.loads(response.read())
    except (OSError, ValueError):
        return []
    observed = _utc_text(now)
    windows = []
    for name, minutes in (("five_hour", 300), ("seven_day", 10080)):
        bucket = _object(_object(body).get(name))
        used = bucket.get("utilization")
        if _percent(used):
            windows.append(_window("anthropic", "claude", minutes, used, bucket.get("resets_at"),
                                   observed, "claude", "Claude Pro"))
    return windows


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
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "X-Quota-Key": key},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(request, timeout=2):
        pass


class Collector:
    def __init__(self, home: Path):
        self.home = home
        self.data = home / ".local/share/andvari-quota"
        self.claude = self.data / "claude.json"
        self.claude_api_at = 0.0
        self.claude_api_windows: list[dict] = []
        self.state_path = self.data / "state.json"
        self.codex_cache: dict = {}
        self.url = os.environ.get("ANDVARI_QUOTA_URL") or DEFAULT_URL
        self.key_path = Path(os.environ.get("ANDVARI_QUOTA_KEY_FILE")
                             or home / ".config/andvari_quota_key").expanduser()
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

    def _push(self, state: dict, windows: list[dict]) -> bool:
        sent = state.setdefault("sent", {})
        pending, fingerprints = [], {}
        for window in windows:
            identity = [self.url, self.machine, self.person, window["provider"], window["pool"],
                        window["window_min"]]
            key = json.dumps(identity, separators=(",", ":"))
            fingerprint = [window["observed_at"], window["used_pct"], window["resets_at"]]
            previous = sent.get(key)
            if previous and (previous == fingerprint or previous[0] > fingerprint[0]):
                continue
            pending.append(window)
            fingerprints[key] = fingerprint
        if not pending:
            return True
        try:
            key = self.key_path.read_text().strip()
            if not key:
                raise ValueError("Empty key.")
            _post(self.url, key, {"machine": self.machine, "person": self.person, "windows": pending})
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
            windows = []
            if "codex" in sources:
                windows.extend(read_codex(self.home / ".codex/sessions", self.codex_cache))
            if "claude" in sources:
                if time.monotonic() - self.claude_api_at >= CLAUDE_API_COOLDOWN_S:
                    api = read_claude_api(self.home / CLAUDE_CREDENTIALS,
                                          dt.datetime.now(dt.UTC))
                    self.claude_api_at = time.monotonic()
                    if api:
                        self.claude_api_windows = api
                windows.extend(self.claude_api_windows or _array(_read_json(self.claude)))
            ok = True
            if "google" in sources:
                google, ok = self._google(state, force_google)
                windows.extend(google)
            return self._push(state, windows) and ok


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Collect once (default).")
    mode.add_argument("--watch", action="store_true", help="Check local files every 15 seconds.")
    mode.add_argument("--claude-statusline", action="store_true", help="Save the Claude stdin snapshot.")
    parser.add_argument("--push", action="store_true", help="Start a detached Claude snapshot push.")
    parser.add_argument("--force-google", action="store_true", help="Probe Google now with --once.")
    for source in ("codex", "claude", "google"):
        parser.add_argument(f"--{source}", action="store_true", help=f"Select the {source} source.")
    args = parser.parse_args(argv)
    sources = {source for source in ("codex", "claude", "google") if getattr(args, source)}
    collector = Collector(Path.home())
    if args.claude_statusline:
        if sources or args.force_google:
            parser.error("--claude-statusline does not take source options.")
        claude_statusline(collector.claude, args.push)
        return 0
    if args.push:
        parser.error("--push requires --claude-statusline.")
    sources = sources or {"codex", "claude", "google"}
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
