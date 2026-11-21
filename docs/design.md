# Andvari — design

Source: the approved handoff `lab/docs/handoff-andvari.md` (2026-11-21), updated with the owner's
decisions of the same day. The main change: **ccusage reads the logs**, and step 1 stores daily
aggregates, not single events.

## The ask

One long-term place that answers: how many tokens and how much money we use, per day and per
week, split by provider and by model, with the price list that was valid at the time. It must
cover paid API use, subscriptions (Claude by Anthropic, ChatGPT/Codex by OpenAI), free or
plan-covered models (OpenCode Go, for example GLM 5.3) and credits (Google Vertex AI free-trial
credit). The lab is the main source. Easy to query, daily use and trends.

## What exists elsewhere

| Place | Records | Does not see |
|---|---|---|
| Huginn `llm_calls` | Huginn's own calls (OpenRouter, OpenCode Go), tokens, cost | everything outside Huginn |
| Brokkr `generations` | Nano Banana images and the Neon planner, tokens, grosze | OpenCode, ad-hoc curl |
| Kvasir | public model board and public prices, no personal usage | — (public: never put usage there) |

A gateway (LiteLLM) sees only traffic routed through it; Claude Code and Codex subscriptions
never pass through it. So the ledger reads the session logs.

## Sources (via ccusage)

ccusage 20.0.51 (MIT) reads these; Andvari does not parse them:

- Claude Code: `~/.claude/projects/**/*.jsonl` (deduped on message id + request id).
  Retention: `cleanupPeriodDays` = 3650, so history is kept.
- Codex: `~/.codex/sessions/**/*.jsonl` (`token_count` events).
- OpenCode: `~/.local/share/opencode/opencode.db`.

ccusage output shape differs per source: Claude and OpenCode give `modelBreakdowns` with a cost
per model; Codex gives `models` (with `reasoningOutputTokens`, `missingPricing`) and one
`costUSD` per day.

## Data model (step 1)

- `usage_daily` — facts per (day, machine, person, source, model): the four token kinds,
  reasoning (Codex, part of output), `cost_usd_micros` (ccusage's value at API list price),
  `priced_at`, `ingested_at`, derived `provider` and `billing_mode`
  (`api | subscription | free | credit | unknown`).
- `price` — `(provider, model, valid_from)` → per-1M prices in integer micro-dollars. Empty.
  Future override when ccusage has no price or a wrong one (today: `gpt-6.2-*`).
- `plan` — `(provider, name, valid_from)` → monthly fee in micro-dollars, with a note.

Prices stay apart from facts in principle. In step 1 the cost comes from ccusage at ingest time
and is frozen: a past row keeps its cost unless its tokens change. Today and yesterday are
always refreshed.

**Subscriptions** return no per-call money. The report shows the value at API list price and
the plan fee pro-rated to the period next to it.

**Database: SQLite.** A few hundred rows a year at daily grain; DuckDB can open the same file
for heavy analysis. No Postgres, Timescale, Influx or ClickHouse.

## Next steps

1. **Oskar's usage** (per person; record only counts, never prompt text). Decide where the
   collector runs: inside each lab container, or one read-only host-side reader on docker-host
   that respects the lab safety rules.
2. **Container** on docker-host (FastAPI + SQLite, Unraid template + `update_container`) with an
   idempotent ingest API (app key); collectors push rows.
3. **Dashboard page:** daily and weekly charts by provider, model and project, tokens and money.
4. **Huginn `llm_calls` and Brokkr `generations` ingest** through the same API.
5. **Plan fees:** confirm the ChatGPT Plus fee; add plan changes as new `plan` rows.
6. **Prices:** fill `price` for models ccusage cannot price; optionally a per-event table
   (`usage_event`, unique source key) if per-project or per-session splits are needed.
7. Codex rate-limit percentages as their own series. Other machines (mini-pc) later.
