# Andvari

LLM usage ledger for the lab. It answers: how many tokens and how much money do we use, per
day and per week, split by source, provider and model, with the price that was valid at the time.

Step 1 (this version): one machine (`lab-host`, person `krzysztof`), three sources
(Claude Code, Codex, OpenCode), a SQLite file and two commands. No container and no page yet.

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
- **Stack:** Python (uv), SQLite, stdlib only at run time; pytest for tests.

Design and next steps: [`docs/design.md`](docs/design.md).
