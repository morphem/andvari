# Andvari

LLM usage ledger for the lab. It answers: how many tokens and how much money do we use, per
day and per week, split by source, provider and model, with the price that was valid at the time.

Step 1: one machine (`lab-host`, person `krzysztof`), three sources (Claude Code, Codex,
OpenCode), a SQLite file and two commands. Step 2 (2026-11-21): a container on docker-host with an
hourly ingest loop, a dashboard page, a JSON API and an ingest API for other apps.

## Deployed (docker-host)

| What | Where |
|---|---|
| Page (Authelia 2FA, group `admins`, no LAN bypass) | https://andvari.example.com (needs `andvari` in SWAG `SUBDOMAINS` for its certificate: see open items) |
| LAN (page, JSON API, ingest API; no login) | http://192.168.1.10:4195 |
| Container | `andvari`, image `ghcr.io/morphem/andvari:latest`, template `unraid/my-andvari.xml` |
| Data | `/mnt/user/appdata/andvari/andvari.sqlite`; ingest key `/mnt/user/appdata/andvari/secrets/ingest_key` (600, 99:100) |
| Backups | `/mnt/user/appdata/andvari/backups/` (made by `deploy.sh` before each update) |
| SWAG vhost | `deploy/andvari.subdomain.conf` → `appdata/swag/nginx/proxy-confs/` |
| Authelia rule | homelab `unraid/sso/authelia/configuration.yml` (`andvari.example.com`, two_factor, `group:admins`) |

Logs it reads, read-only, one bind mount each (never the whole home, never `lab-oskar`):

| Host (`/mnt/user/appdata/lab-host/data/home/…`) | Container | ccusage variable |
|---|---|---|
| `.claude/projects` | `/logs/lab-host/claude/projects` | `CLAUDE_CONFIG_DIR=/logs/lab-host/claude` |
| `.codex/sessions`, `.codex/archived_sessions` | `/logs/lab-host/codex/…` | `CODEX_HOME=/logs/lab-host/codex` |
| `.local/share/opencode` | `/logs/lab-host/opencode` | `OPENCODE_DATA_DIR=/logs/lab-host/opencode` |

ccusage needs nothing else from `.codex` (checked: the same totals as a run on the full home).
OpenCode's WAL database reads fine from a read-only mount (checked in the container).

Deploy: `./deploy.sh` (constitution §5): preflight → CI green → fast-forward `main` → GHCR
publish (`ghcr.io/morphem/andvari:latest`, `.github/workflows/docker-publish.yml`) → online backup of
the SQLite file to `appdata/andvari/backups/` (last 10 kept) → Unraid's `update_container andvari`
→ smoke test (LAN health, Authelia 302 on the public name through SWAG, neighbour
`demos.example.com`). `--template` copies `unraid/my-andvari.xml` to the server first, `--swag`
copies the SWAG vhost and reloads SWAG. Repo: https://github.com/morphem/andvari (private). The
GHCR package is public, like lab and brokkr, because Unraid pulls without credentials; the image
holds code only (no usage data, no keys).

Server (`andvari/server.py`):

- **Hourly loop** (no cron): for each space in `ANDVARI_SPACES` (`machine:person:/root`, comma
  separated) it runs the ccusage ingest. The first run of a space with no rows reads all history
  (backfill); later runs read the last 3 days. A log line per run:
  `ingest lab-host since … done in …s: …`. `GET /api/status` shows the last run.
- `GET /api/usage?days=7|30|all` or `?week=true`: daily rows (day, source, provider, model),
  totals and the subscription block (value at API price vs pro-rated plan fee).
- `GET /api/report?…`: the same text as `andvari report`.
- `GET /api/insights`: 5–7 ranked facts for the page intro (`andvari/insights.py`):
  headline and detail in Polish, a small figure, and a `focus` (period, grain, split, chart,
  optional day and filter) that the page applies on "Pokaż mi". Deterministic rules on the
  database, no LLM call. The cache saving is an estimate (see the module docstring).
- `GET /api/health`.

### Ingest API

`POST /api/ingest` with `Authorization: Bearer <key from secrets/ingest_key>`. Only on the LAN
port; SWAG answers 404 for this path. Body:

```json
{"machine": "docker-host", "person": "krzysztof", "rows": [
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
- Clients: `tools/import-x1.sh` (the mini PC mini-pc, machine `mini-pc`; a fallback machine, run
  it by hand after a session there — it skips Claude messages already in the lab logs). Huginn
  and Brokkr later.

## How to run

```sh
uv sync                              # once
uv run andvari ingest                # last 3 days (run it daily)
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
- `ANDVARI_MACHINE` (default `lab-host`) and `ANDVARI_PERSON` (default `krzysztof`) label
  the rows.
- Tables:
  - `usage_daily`: one row per day (Europe/Warsaw), machine, person, source, model. Columns
    `input`, `cache_write`, `cache_read`, `output`, `reasoning`, `cost_usd_micros`,
    `priced_at`, `ingested_at`, plus derived `provider` and `billing_mode`.
  - `price`: per-1M prices in micro-dollars with `valid_from`. Empty: the future override of
    ccusage's prices.
  - `plan`: subscription fees per month in micro-dollars with `valid_from` (seeded, see below).

Query it directly, for example:

```sh
python3 -c "import sqlite3, os; c = sqlite3.connect(os.path.expanduser(
  '~/.local/share/andvari/andvari.sqlite')); print(c.execute(
  \"SELECT provider, SUM(cache_read), SUM(output) FROM usage_daily
    WHERE day >= date('now','-7 days') GROUP BY provider\").fetchall())"
```

(The `sqlite3` command-line tool is not installed in the lab container; DuckDB or Python work.)

## Decisions (owner, 2026-11-21)

- **Reader = [ccusage](https://github.com/ccusage/ccusage) 20.0.51 (MIT),** installed at
  `~/.local/bin/ccusage`. Andvari calls `ccusage {claude,codex,opencode} daily --json
  -z Europe/Warsaw` and does not parse the session logs itself. ccusage dedupes
  Claude streaming lines (checked: its cache-read totals match a dedupe on
  `message.id` + `requestId`).
- **Token kinds stay apart.** `input` is fresh input only (no cache). For Codex, `reasoning`
  is a part of `output`, not added to it. Claude and OpenCode report no reasoning (NULL).
- **Cost = value at API list price,** as ccusage computes it from the current LiteLLM price list
  (fetched online; the cached `--offline` list lacked `gpt-6.2-*` on 2026-11-21). `NULL` when
  ccusage has no price for the model; a `NULL` row is never frozen, so a later price fills it. Codex gives one cost per day: the only priced model gets it; with more
  than one priced model it is split by tokens.
- **Frozen prices.** A stored row for a day before yesterday is not overwritten unless its
  tokens changed, so its cost stays at the price of the day it was first recorded
  (`priced_at`). Rows for today and yesterday are always refreshed.
- **Provider and billing mode** come from two small tables in `andvari/mapping.py`:
  `claude-*` → anthropic, `gpt-*` → openai, `glm-*` → opencode-go (the route that bills it;
  the maker is Zhipu), `gemini-*` → google, else `unknown`. Billing: claude and codex →
  subscription, opencode + opencode-go → subscription, opencode + google → credit (Vertex
  free trial), else `unknown`.
- **Plans** (seed in `andvari/db.py`, valid from 2026-11-01): Claude Pro 20 USD/month
  (anthropic, covers Claude Code), ChatGPT Plus 20 USD/month (openai, covers Codex; **fee not
  confirmed** by the owner), OpenCode Go 10 USD/month (opencode-go). The report compares the
  value at API list price of subscription rows per provider with the fee pro-rated to the
  period (fee × 12 / 365 per day).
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
- **Overview on every load (owner, 2026-11-22).** The insight cards are at the top, at card 1, on
  every load; the stats start below with the heatmap. `Pomiń` and the last card only scroll to the
  stats; `▶ Przegląd` (shown while the cards are off screen) goes back to card 1. No "seen" flag.
- **Browser harness (owner, 2026-11-22: "the Huginn way").** `tools/harness/`: Playwright, the
  real app on a synthetic ledger (never the real database), phone (Pixel 7) and desktop profiles,
  `--slow`/`--latency` for a slow phone. Cases: `docs/frontend-test-cases.md`. CI runs the smoke
  set on every push (job pinned to `ubuntu-24.04`) and every case weekly.

Design and next steps: [`docs/design.md`](docs/design.md).
