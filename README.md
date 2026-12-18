# Andvari

LLM usage ledger for local coding agents. It answers: how many tokens and how much money you
use, per day and per week, split by source, provider and model, with the price that was valid
at the time.

Andvari reads Claude Code, Codex, OpenCode and optional Antigravity logs through
[ccusage](https://github.com/ccusage/ccusage). It stores daily rows in SQLite and keeps no prompt
text. A container runs an hourly import and serves a dashboard, a JSON API and an ingest API for
other apps. The dashboard also shows the latest 5-hour and weekly subscription quota windows.

## Reference deployment (the owner's lab)

| What | Where |
|---|---|
| Page (Authelia 2FA, group `admins`, no LAN bypass) | https://andvari.example.com (needs `andvari` in SWAG `SUBDOMAINS` for its certificate: see open items) |
| LAN (page, JSON API, ingest API; no login) | http://192.168.1.10:4195 |
| Container | `andvari`, image `ghcr.io/morphem/andvari:latest`, template `unraid/my-andvari.xml` |
| Data | `/mnt/user/appdata/andvari/andvari.sqlite`; keys `secrets/ingest_key` and `secrets/quota_key` in the same appdata directory (600, 99:100) |
| Backups | `/mnt/user/appdata/andvari/backups/` (made by `deploy.sh` before each update) |
| SWAG vhost | `deploy/andvari.subdomain.conf` → `appdata/swag/nginx/proxy-confs/` |
| Authelia rule | homelab `unraid/sso/authelia/configuration.yml` (`andvari.example.com`, two_factor, `group:admins`) |

Log mounts in the repository template, read-only. Never mount a whole home directory or another
user's space.

| Host (`/mnt/user/appdata/lab-host/data/home/…`) | Container | ccusage variable |
|---|---|---|
| `.claude/projects` | `/logs/lab-host/claude/projects` | `CLAUDE_CONFIG_DIR=/logs/lab-host/claude` |
| `.codex/sessions`, `.codex/archived_sessions` | `/logs/lab-host/codex/…` | `CODEX_HOME=/logs/lab-host/codex` |
| `.local/share/opencode` | `/logs/lab-host/opencode` | `OPENCODE_DATA_DIR=/logs/lab-host/opencode` |
| `.gemini/antigravity-cli/conversations` | `/logs/lab-host/antigravity/conversations` | `ANTIGRAVITY_DATA_DIR=/logs/lab-host/antigravity/conversations` |

ccusage needs nothing else from `.codex` (checked: the same totals as a run on the full home).
OpenCode's WAL database reads fine from a read-only mount (checked in the container).
Mount only the Antigravity `conversations` directory. Never mount its parent
`.gemini/antigravity-cli`, which contains `antigravity-oauth-token`.

Deploy: `./deploy.sh`: preflight → CI green → fast-forward `main` → GHCR
publish (`ghcr.io/morphem/andvari:latest`, `.github/workflows/docker-publish.yml`) → online backup of
the SQLite file to `appdata/andvari/backups/` (last 10 kept) → Unraid's `update_container andvari`
→ smoke test (LAN health, Authelia 302 on the public name through SWAG, neighbour
`demo.example.com`). The host, domain and log paths come from `deploy.local.sh` (copy
`deploy.local.sh.example`; the file is gitignored). The repository values are examples.
`--template` copies `unraid/my-andvari.xml` to the server first, `--swag`
copies the SWAG vhost and reloads SWAG. Repo: https://github.com/morphem/andvari. The
GHCR package is public, like lab and brokkr, because Unraid pulls without credentials; the image
holds code only (no usage data, no keys).

CI (`ci.yml`) and the image build (`docker-publish.yml`) run on the self-hosted runner on the
mini PC X1-255 (`ci-runner@andvari.service`, labels `self-hosted`, `x1-255`; one job at a
time). It uses the shared caches in `~/ci/cache` there (uv, npm, Playwright, buildx in
`buildx/andvari`) and holds no secrets. When X1-255 is off, start the workflows with
`gh workflow run <file> -f runner=github`, or set the repository variable
`ANDVARI_CI_RUNNER=github` before you push. Pull requests from forks always run on GitHub.
`deploy.sh` waits for both runs in the same way on either runner.

For the first 0.8.0 deploy, use `./deploy.sh --template --swag`. SWAG must answer 404 for the
quota ingest path before the script updates the container. Step 5 creates the separate quota key.
Install the updated vhost with `--swag` when you release grant management. Check that the public
grant management path also returns 404.

Server (`andvari/server.py`):

- **Hourly loop** (no cron): `ANDVARI_SPACES` lists spaces as comma-separated `machine:person:/root`
  entries. The loop runs ccusage in sequence. It imports all history for a source with no
  rows for that machine and person. Later imports start 3 days ago. The loop skips Antigravity
  when its conversations directory is absent. An Antigravity error does not block other sources.
  `GET /api/status` shows each source's cutoff and any errors from the last run.
  The loop refreshes the public OpenCode Go catalog every 24 hours after a successful fetch.
  On startup, it refreshes a missing catalog or one at least 20 hours old.
- `GET /api/usage?days=7|30|all` or `?week=true`: daily rows (day, source, provider, model),
  totals and subscription value at API list price vs pro-rated list and paid plan fees.
- `GET /api/report?…`: the same text as `andvari report`.
- `GET /api/quota`: `{"windows": [...], "now": "<UTC timestamp>"}` from SQLite. No provider calls.
- `GET /api/quota/events` returns `{"resets": [...], "credits": [...], "signals": [...]}` from SQLite.
  It includes resets from the last 60 days, latest reset credits, and recorded signals.
- `GET /api/now` returns `{"generated_at": "<UTC timestamp>", "pools": [...], "ranking": [...]}`.
  It uses the newest observation per provider, pool, and window across all machines and people.
  Each pool includes window ages, reset times, blocking status, and the latest reset credit counts.
  It also includes available `reset_grants` and an estimate of `reset_value` when weekly data permits.
  OpenCode Go pools also include active model multipliers and their next change times in UTC.
  When rules overlap for a model, the advisor uses the highest active factor.
- `GET /api/credits`: `{"today": "<YYYY-MM-DD>", "credits": [...]}` with cumulative spend,
  remaining USD/PLN balance, and days until expiry for each active credit pool.
- `GET /api/insights`: 5–7 ranked facts for the page intro (`andvari/insights.py`):
  headline and detail in Polish, a small figure, and a `focus` (period, grain, split, chart,
  optional day and filter) that the page applies on "Pokaż mi". Deterministic rules on the
  database, no LLM call. The cache saving is an estimate (see the module docstring).
  Catalog insights describe changes from the last seven ledger days, including old and new monthly limits.
- `GET /api/review?year=YYYY|all`: Year in Review payload (`andvari/review.py`) combining `usage_daily`
  tokens, API list value, and pro-rated subscription fees with `activity_daily`/`activity_tool`
  session, step, and tool metrics for the English one-slider infographic tab (`Podsumowanie`).
- `POST /api/activity/ingest`: LAN-only app-key endpoint to replace daily activity and tool counts
  for a remote machine and person.
- `GET /api/health`.

### Quota advisor

Each window includes `age_hours`, `hours_to_reset`, and its last recorded `used_pct`.
Observations older than two hours have `stale: true`. Past reset times give `expired: true`.
The advisor leaves weekly burn rate unknown until it has a future weekly reset.
Weekly `elapsed_pct` measures progress through the fixed seven-day window.
`burn_pct_per_hour` divides the unused weekly percentage points by the hours until reset.

An active rolling, weekly, or billing-month window at 100% blocks its pool.
A rolling `rate-limited` status below 100% blocks when its observation is at least as recent as the weekly observation.
An active weekly or billing-month `rate-limited` status also blocks. The last blocking reset
sets `blocked_until`, or the field is null if any blocking reset time is unknown.

The ranking puts unblocked pools first and sorts each group by descending burn rate.
Reset credits do not change the score: they are a reserve, not capacity that expires.
A pool with reset credits has `safe_to_exhaust: true`. Equal scores use provider and pool order.
Each ranking row contains `provider`, `pool`, `reason_code`, and `params` without sentence text.
Reason codes include `blocked_5h`, `blocked_weekly`, `blocked_monthly`, `stale`, `credits_available`,
`peak_multiplier`, `weekly_unknown`, `expires_soon` (24 hours or less), `plenty_left`, and `reset_worth_it`.
`reset_worth_it` requires recent observations, a grant that covers the blocked windows, and
at least 48 hours until the weekly reset.

### Reset grants

Codex manual resets restart the weekly and 5-hour windows. The weekly estimate shows the hours
of waiting saved, the weekly quota lost, and both reset times. Claude manual resets restore the used
quota until the original reset time. Model grants apply to one model. This table describes all six
[reset types](docs/design.md#quota-reset-types).

`/api/now` sorts grants by expiry. Date-only expiry means the start of that date in Europe/Warsaw.
The plan marks the assumption in `expiry_assumption`. It lists the projected weekly resets before
expiry and assigns at most one grant per weekly cycle. It prefers a block with at least 48 hours
until reset. If there is no such chance before expiry, the plan suggests the next block. Grants
that expire within 24 hours have urgent advice. After a restart, the next observation updates the plan.

Use the CLI to record Claude grants in the server database. Set `ANDVARI_QUOTA_URL` to the LAN base
URL. The CLI uses the collector's quota key file and the same machine and person labels.

```sh
andvari grant add --provider anthropic --pool claude --kind weekly --model fable --expires 2026-12-23T23:00
andvari grant list
andvari grant used <id>
andvari grant remove <id>
```

Use `full`, `weekly`, or `5h` for the kind. Omit `--model` for a pool-wide grant.
A time without a zone uses Europe/Warsaw. A bare date records date-only precision.
`grant list` shows API and manual records. The `used` and `remove` commands apply to manual records.
Use `GET` and `POST /api/quota/grants` on the LAN port with `X-Quota-Key`. SWAG blocks this path.

### MCP

Use the absolute path to `tools/andvari-mcp` as the command in an MCP client.
The launcher uses `python3` and the standard library. It communicates over stdio.
Set `ANDVARI_URL` to the Andvari base URL. The default is `http://192.168.1.10:4195`.
The client needs access to the Andvari read API.

| Tool | HTTP API | Result |
|---|---|---|
| `now` | `/api/now` | English summary of up to three ranked pools and all grant plans, followed by the full JSON response |
| `quota` | `/api/quota` | Latest quota windows |
| `quota_events` | `/api/quota/events` | Recent resets, reset credits, and signals |
| `usage` | `/api/usage` | Daily usage with optional `days` (1–3660 or `all`) and `week` |
| `insights` | `/api/insights` | Ranked insights in Polish |

### Ingest API

`POST /api/ingest` with `Authorization: Bearer <key from secrets/ingest_key>`. Only on the LAN
port; SWAG answers 404 for this path. Body:

```json
{"machine": "docker-host", "person": "owner", "rows": [
  {"day": "2026-11-21", "source": "huginn", "model": "glm-5.3", "input": 1200,
   "cache_write": 0, "cache_read": 800, "output": 300, "reasoning": null,
   "cost_usd_micros": 4100}
]}
```

- One row per (day, machine, person, source, model). The same rows again change nothing
  (idempotent); the frozen-price rule applies. Provider and billing mode come from
  `andvari/mapping.py`.
- `source`, `machine`, `person`: lowercase `[a-z0-9._-]`. Token counts ≥ 0. `cost_usd_micros`
  null = no price. Up to 10 000 rows per call.
- Answers `{"inserted", "updated", "unchanged", "frozen"}`; 401 bad key; 409 when `machine` is a
  space the server reads itself; 422 bad row; 503 no key on the server.
- Clients: `tools/import-machine.sh` (a second machine, machine label `mini-pc`; a fallback machine, run
  it by hand after a session there — it skips Claude messages already in the lab logs). Huginn
  and Brokkr later.

### Quota API and local collector

`POST /api/quota/ingest` takes `X-Quota-Key` (or `X-Api-Key`), not the daily ingest key.
Use the LAN port. SWAG answers 404. The server reads `ANDVARI_QUOTA_KEY_FILE`, which defaults
to `/data/secrets/quota_key`.

```json
{"machine": "lab-host", "person": "owner", "windows": [
  {"provider": "openai", "pool": "codex", "window_min": 300, "used_pct": 9,
   "resets_at": "2026-11-26T00:00:01Z", "observed_at": "2026-11-25T20:00:00Z",
   "source": "codex", "plan_label": "ChatGPT Plus"}
]}
```

The server accepts up to 10 000 windows per request. Use UTC timestamps with `Z` or `+00:00`.
`resets_at`, `plan_label`, and `status` may be null or absent. Use `ok` or `rate-limited` for `status`.
The API returns `{"accepted": N}`.
It skips older observations. Status codes: 401 invalid key, 422 invalid body, 503 no server key.

The body can also include `credits` and `signals`, with up to 10 000 records per list.
`accepted` counts windows. A request with credits or signals alone uses `"windows": []`.

- A credit record includes `provider`, `pool`, `available`, `applicable`, `observed_at`, and `source`.
  The collector reports both provider counts as integers.
- A signal record includes `provider`, `name`, `value_json`, and `observed_at`.
  `value_json` is a string that contains valid JSON of at most 2 000 characters.
- `grants` contains a complete Codex grant list for the reported machine and person.
  Each record includes `grant_id`, `kind`, `title`, `status`, and `expires_at`.
  `granted_at` and `redeemed_at` may be null. Send `grants_observed_at` as the UTC time of the list.
  The server uses its receipt time if this field is absent. An empty list confirms that all prior
  Codex API grants have disappeared. Omit `grants` when the list is unavailable.

Run the collector in **`lab-host`**, not in the Andvari container. Copy the quota key to
`~/.config/andvari_quota_key` with mode 600. Use `ANDVARI_QUOTA_KEY_FILE` for another path.
The default base is `http://192.168.1.10:4195`. Set `ANDVARI_QUOTA_URL` to change it.
The collector and grant CLI also accept the full quota ingest URL.
Use HTTP only on a trusted network. Quota uploads reject redirects.

```sh
python3 -m andvari.quota_collector --once
python3 -m andvari.quota_collector --once --google --force-google
python3 -m andvari.quota_collector --once --opencode
python3 -m andvari.quota_collector --watch  # in tmux
```

Without a source option, the collector checks all four providers. Use `--codex`, `--claude`,
`--google`, or `--opencode` to select sources. The collector also runs as `python3 andvari/quota_collector.py`.
Watch mode checks local files every 15 seconds and sends only new observations.

- **Codex:** reads quota windows and both reset credit counts from the Codex usage API.
  It reads the grant list through `GET /backend-api/wham/rate-limit-reset-credits`.
  It uses the Codex CLI credentials in `~/.codex/auth.json` and probes at most once every five
  minutes in watch mode. If the API provides no windows, it reads quota events from local session
  files. Provider account details stay out of quota uploads.
- **Claude Code:** the collector prefers `GET https://api.anthropic.com/api/oauth/usage` with the
  OAuth token in `~/.claude/.credentials.json` (the endpoint Claude Code and Paseo read), because
  Remote Control sessions never render a status line. It caches the result for 5 minutes and
  falls back to the status line snapshot below. To feed that fallback, pass the
  [status line JSON](https://code.claude.com/docs/en/statusline) to
  `python3 /absolute/path/to/andvari/andvari/quota_collector.py --claude-statusline` on stdin.
  If there is an existing status line, pass a copy of its input. The collector prints nothing.
  It saves only quota fields to `~/.local/share/andvari-quota/claude.json` with mode 600.
  Add `--push` to start a detached upload. Otherwise, use `--watch` or `--once` to upload.
  The API reader also reports new non-null top-level fields as signals. It excludes known fields
  and skips values whose JSON exceeds 2 000 characters. The live check on 2026-12-10 added
  `member_dashboard_available` to the exclusion list.
- **Google:** needs the authenticated `agy` CLI in `PATH`. It checks the latest conversation DB
  modification time before running `/usage`. A probe starts a five-minute cooldown, even on
  error. `--force-google` ignores the cooldown and modification time for one run.
- **OpenCode Go:** reads the `opencode-go` credential from `~/.local/share/opencode/opencode.db` in read-only mode.
  It uses the credential only for HTTPS authorization to the OpenCode Go usage endpoint.
  The collector keeps it out of quota uploads and local state. A probe starts a five-minute cooldown.
  The rolling, weekly, and monthly windows have `window_min` values of 300, 10080, and 43200.
  The weekly window resets Monday at 00:00 UTC. The value 43200 labels the billing month.
  The actual monthly window length follows the billing cycle.

The directory `~/.local/share/andvari-quota` holds the last probe and upload state.
The dashboard does not infer remaining quota after a reset. It waits for another observation.

## How to run

```sh
uv sync                              # once
uv run andvari ingest                # all history for new sources, otherwise from 3 days ago
uv run andvari ingest --since 2026-11-01
uv run andvari ingest --backfill     # all history on disk
uv run andvari report                # last 7 days
uv run andvari report --days 30
uv run andvari report --week         # Monday to today
uv run pytest                        # tests (fixtures only, no ccusage call)
node tools/harness/harness.mjs       # browser harness: the page on a synthetic ledger (tools/harness/README.md)
ANDVARI_LOOP=0 uv run uvicorn andvari.server:app --port 4199   # page + API on the lab database
```

## Where the data is

- Database: `~/.local/share/andvari/andvari.sqlite`. Set `ANDVARI_DB` to use another file.
- `ANDVARI_MACHINE` (default `lab-host`) and `ANDVARI_PERSON` (default `owner`) label
  the rows.
- Tables:
  - `usage_daily`: one row per day (Europe/Warsaw), machine, person, source, model. Columns
    `input`, `cache_write`, `cache_read`, `output`, `reasoning`, `cost_usd_micros`,
    `priced_at`, `ingested_at`, plus derived `provider` and `billing_mode`.
  - `price`: per-1M prices in micro-dollars with `valid_from`. Empty: the future override of
    ccusage's prices.
  - `plan`: monthly list fee and optional `paid_usd_micros` with `valid_from` (see below).
  - `quota_window`: the latest observation per machine, person, provider, pool, and window length.
    OpenCode Go reports a status separately from its used percentage.
  - `quota_observation`: accepted changes to usage or reset time for the same key.
    Reset times less than 60 seconds apart count as equal for history.
  - `quota_reset`: usage drops of at least 10 percentage points between consecutive history rows.
    A drop before the previous reset time is manual. All other drops are natural.
    `credit_used=1` indicates an observed drop in available reset credits for the same machine,
    person, provider, and pool. The manual reset must fall between the two credit observations
    and within the five minutes up to and including the newer observation.
    The server matches resets already recorded when it receives the count, including resets
    from the same request.
  - `quota_credit`: latest available and applicable reset credit counts for each machine, person,
    provider, and pool.
  - `reset_grant`: API and manual grants keyed by machine, person, provider, and grant ID.
    Each record preserves its expiry precision and redemption time.
  - `quota_signal`: first and last observation times and the latest JSON value for each machine,
    person, provider, and signal name.
  - `model_catalog`: latest model name, release date, training flag, plan `go` monthly limit, prices,
    and multiplier rules. The limit uses integer micro-dollars and is null for free models.
    Prices use integer micro-dollars per million tokens. The table keeps first, last, and removal times.
  - `model_catalog_change`: model additions, removals, limit changes, and price changes.
    The `before` and `after` columns store JSON when a value exists.
  - `model_catalog_fetch`: last successful fetch per provider. The first fetch creates the baseline
    without addition events. A failed fetch leaves the catalog and change history intact.
  - `credit_pool`: credit grants with start/expiry dates, optional manual spend adjustment in
    micro-dollars, and optional PLN/USD rate in micro-PLN.

Query it directly, for example:

```sh
python3 -c "import sqlite3, os; c = sqlite3.connect(os.path.expanduser(
  '~/.local/share/andvari/andvari.sqlite')); print(c.execute(
  \"SELECT provider, SUM(cache_read), SUM(output) FROM usage_daily
    WHERE day >= date('now','-7 days') GROUP BY provider\").fetchall())"
```

(The `sqlite3` command-line tool is not installed in the lab container; DuckDB or Python work.)

## Decisions (owner, 2026-11-21)

- **Usage reader = [ccusage](https://github.com/ccusage/ccusage) 20.0.51 (MIT),** installed at
  `~/.local/bin/ccusage`. The daily import calls `ccusage {claude,codex,opencode,antigravity} daily
  --json -z Europe/Warsaw`. It does not parse the session logs itself. ccusage dedupes
  Claude streaming lines (checked: its cache-read totals match a dedupe on
  `message.id` + `requestId`).
- **Token kinds stay apart.** `input` is fresh input only (no cache). For Codex, `reasoning`
  is a part of `output`, not added to it. Claude, OpenCode and Antigravity store NULL for reasoning.
- **Cost = value at API list price,** as ccusage computes it from the current LiteLLM price list
  (fetched online; the cached `--offline` list lacked `gpt-6.2-*` on 2026-11-21). `NULL` when
  ccusage has no price for the model; a `NULL` row is never frozen, so a later price fills it. Codex gives one cost per day: the only priced model gets it; with more
  than one priced model it is split by tokens.
- **Frozen prices.** A stored row for a day before yesterday is not overwritten unless its
  tokens changed, so its cost stays at the price of the day it was first recorded
  (`priced_at`). Rows for today and yesterday are always refreshed.
- **Provider and billing mode** come from lookup tables in `andvari/mapping.py`:
  `claude-*` → anthropic, `gpt-*` → openai, `glm-*` → opencode-go (the route that bills it;
  the maker is Zhipu), `gemini-*` → google, else `unknown`. Billing: claude and codex →
  subscription, opencode + opencode-go → subscription, opencode + google → credit (Vertex
  free trial). Antigravity → Google AI Pro subscription, including usage from partner models.
- **Plans** (seed in `andvari/db.py`): the seed holds monthly list fees — 20 USD for Claude Pro,
  20 USD for ChatGPT Plus, 10 USD for OpenCode Go, 19.99 USD for Google AI Pro. The Codex quota
  payload reports plan type `plus` for ChatGPT Plus. A plan row may carry a paid fee for an
  annual or promotional price; from the renewal date the ledger uses the list fee again. The
  report compares subscription value with the list fee and, when different, the paid fee. It
  pro-rates both fees (monthly fee × 12 / 365 per day).
- **Credits** (seed in `andvari/db.py`): Google Cloud Free Trial is seeded as 300 USD for 90 days
  (`2026-11-20` to `2027-02-18`, NBP rate `4.0966` PLN/USD). Andvari subtracts cumulative
  `billing_mode = 'credit'` rows for that provider within the credit window, plus any manual
  `adjustment_usd_micros` offset for external spend not yet ingested.
- **Stack:** Python (uv), SQLite; the CLI uses the standard library only, the server adds
  FastAPI + uvicorn; pytest for tests. The page uses Apache ECharts 6.1.0 from jsDelivr (no build): a calendar heatmap of all
  history, cost bars and token-kind areas with zoom, a Sankey (machine → source → model), a
  treemap (provider → model) and plan value vs fee. Dark theme by default.
- **Look (owner, 2026-11-22, v0.6.0): the Huginn/Muninn family, calm.** Void/Night/Panel/Edge
  backgrounds (`#0a0a14`, `#1a1a2e`, `#11182b`, `#2a2a4a`), violet `#7c5cff` as the primary accent,
  teal `#38e1c4` second; categorical series violet, teal, rose, lilac, sage, slate, orchid, deep
  teal; heatmap Night → violet. **No amber, orange, yellow or plain blue** (owner; harness case C4
  checks every colour token). No glow, no animation; system fonts, a system mono for numbers.
  Light theme: the darkened accents (`#6b48f5`, `#12b394`) on paper. Every colour is a CSS token
  (`web/index.html`, `:root`); the charts read the same tokens. (v0.5.0's green Matrix look was
  "too loud".)
- **Now panel.** The top of the page shows ranked subscription pools from `/api/now`.
  Each card shows a reason, quota windows, weekly pace when known, and any reset credits.
  Grant lines show expiry and advice. Blocked pools and pools at 90% or more show the reset value when known.
  Reset times use Warsaw time. The list uses `/api/quota/events` and shows only manual resets from the last seven days; natural window expirations stay in the API.
  The page refreshes both endpoints every five minutes while visible and when it becomes visible.
  If the advisor request fails, the panel uses `/api/quota` for the limit cards.
  Reset markers on the daily chart remain open.
- **Overview on every load (owner, 2026-11-22).** The overview starts at card 1 below the Now panel.
  The stats start below the overview with the heatmap. The skip button and the last card scroll
  to the stats. The replay button appears when the overview is off screen and returns to card 1.
- **Browser harness (owner, 2026-11-22: "the Huginn way").** `tools/harness/`: Playwright, the
  real app on a synthetic ledger (never the real database), phone (Pixel 7) and desktop profiles,
  `--slow`/`--latency` for a slow phone. Cases: `docs/frontend-test-cases.md`. CI runs the smoke
  set on every push (job pinned to `ubuntu-24.04`) and every case weekly.

Design and next steps: [`docs/design.md`](docs/design.md).

## License

MIT — see [`LICENSE`](LICENSE).
