# Andvari — design

Source: the approved handoff `lab/docs/handoff-andvari.md` (2026-11-21), updated with the owner's
decisions of the same day. The main change: **ccusage reads the logs**, and step 1 stores daily
aggregates, not single events.

## The ask

One long-term place that answers: how many tokens and how much money we use, per day and per
week, split by provider and by model, with the price list that was valid at the time. It must
cover paid API use, subscriptions, free or plan-covered models, and credits. OpenCode can use
Google Vertex AI credit, which is separate from Antigravity's Google AI Pro subscription.
The lab is the main source.

## What exists elsewhere

| Place | Records | Does not see |
|---|---|---|
| Huginn `llm_calls` | Huginn's own calls (OpenRouter, OpenCode Go), tokens, cost | everything outside Huginn |
| Brokkr `generations` | Nano Banana images and the Neon planner, tokens, grosze | OpenCode, ad-hoc curl |
| Kvasir | public model board and public prices, no personal usage | — (public: never put usage there) |

A gateway (LiteLLM) sees only traffic routed through it; Claude Code and Codex subscriptions
never pass through it. So the ledger reads the session logs.

## Sources (via ccusage)

ccusage 20.0.51 (MIT) reads usage from these sources:

- Claude Code: `~/.claude/projects/**/*.jsonl` (deduped on message id + request id).
  Retention: `cleanupPeriodDays` = 3650, so history is kept.
- Codex: `~/.codex/sessions/**/*.jsonl` (`token_count` events).
- OpenCode: `~/.local/share/opencode/opencode.db`.
- Antigravity: `~/.gemini/antigravity-cli/conversations/*.db`, from `ANTIGRAVITY_DATA_DIR`.
  Mount only `conversations`, read-only. Its parent contains `antigravity-oauth-token`.

Claude, OpenCode and Antigravity give `modelBreakdowns` with a cost per model. Codex gives
`models` (with `reasoningOutputTokens` and `missingPricing`) and one `costUSD` per day.
Andvari stores NULL, not zero, for an Antigravity model with `missingPricing` or a null cost.
Antigravity does not report reasoning by model.

The first import reads all history for each (machine, person, source). Later imports start
3 days ago. The server checks for the Antigravity conversations directory before it runs ccusage.
If that reader fails, the server records the error without blocking the other sources.

## Data model (step 1)

- `usage_daily` — facts per (day, machine, person, source, model): the four token kinds,
  reasoning (Codex, part of output), `cost_usd_micros` (ccusage's value at API list price),
  `priced_at`, `ingested_at`, derived `provider` and `billing_mode`
  (`api | subscription | free | credit | unknown`).
- `price` — `(provider, model, valid_from)` → per-1M prices in integer micro-dollars. Empty.
  Future override when ccusage has no price or a wrong one (today: `gpt-6.2-*`).
- `plan` — `(provider, name, valid_from)` → monthly list fee, optional paid fee and a note.
  Both fees use integer micro-dollars. NULL means the ledger uses the list fee.
- `credit_pool` — `(provider, name, started_on)` → total grant in micro-dollars, optional
  `adjustment_usd_micros` offset for external spend, expiry date, and optional PLN/USD rate in
  micro-PLN. The dashboard shows remaining USD/PLN balance and days left beside the quota strip.

Prices stay apart from facts in principle. In step 1 the cost comes from ccusage at ingest time
and is frozen: a past row keeps its cost unless its tokens change. Today and yesterday are
always refreshed.

**Subscriptions** return no per-call money. Only subscription rows count toward plan value.
Antigravity bills through Google AI Pro even when it runs partner models. OpenCode's Google
usage counts as Vertex AI credit. Both sources share the Google provider in general views.

The report pro-rates both plan fees for each day of the selected period. When a period includes
the end of a promotion, the paid total includes the list fee for days after the promotion.
The chart compares API value against the list fee and shows a second multiplier when the paid
fee differs. The subscription insight uses both fees for the month to date.
See the [plan details](../README.md#decisions-owner-2026-11-21) for the Google AI Pro dates.

**Database: SQLite.** A few hundred rows a year at daily grain; DuckDB can open the same file
for heavy analysis. No Postgres, Timescale, Influx or ClickHouse.

## Subscription quota windows (step 2)

Daily usage and quota are separate. `quota_window` stores the latest observation per machine,
person, provider, pool, and window length. Equal timestamps may replace a row. Older timestamps
do not replace a row. The server normalizes the observed and reset times to UTC before storage.
SQLite compares the fixed-width timestamps during the upsert.

The [collector](../andvari/quota_collector.py) runs in `lab-host`. It reads Codex quota
events and the Claude Code status line. It does not extract token counts from either source.
Google Antigravity uses `agy /usage` because the conversation DB does not report quota.
The collector checks the conversation DB modification time and limits the probe rate.
It excludes partner pools with no use and no active reset.

The collector sends only quota fields, not prompts, transcripts, or provider credentials.
It uses a separate key on the LAN ingest route. The server does not contact any provider.
The quota API and the page are behind Authelia on the public name. SWAG blocks quota ingest.

The quota strip shows one card per provider before the charts. If multiple machines report
the same pool and window, the card shows the newest observation. Each footer shows the age of
its latest observation. A reset time in the past means the last observation no longer describes
the active window. The page dims that bar and hides the remaining quota until a new observation.

## Page intro (2026-11-22)

The owner did not know what to look at on the page. On the first open each day, the page shows
a story of 5–7 insights before the charts (swipe on a phone, buttons or arrow keys on a
desktop). Each insight comes from a rule in `andvari/insights.py` on the daily rows: this week
vs the same weekdays of last week, the record day (all time and this month) and its driver,
model share of value, cache share and estimated saving, plan value vs fee this month, a new
source, new models, a model that stopped, and the machine split. A rule with no data returns
nothing. Rules rank by a fixed score. Daily grain means no hour, weekday-of-use or streak facts.

The cache saving needs a fresh-input price per model. ccusage stores one cost per row; a
per-kind regression on daily rows is not stable (Claude's fresh input is tiny; Codex splits
one daily cost over its models). So the price level per model comes from the ccusage costs and
the kind ratios come from a model-family table, not the billing provider. The page labels the
result as an estimate.

## Next steps

1. **Per-person usage** (record only counts, never prompt text). Decide where the
   collector runs: inside each container, or one read-only host-side reader on docker-host
   that respects the lab safety rules.
2. ~~Container~~ and ~~dashboard page~~: done 2026-11-21 (README "Deployed"). Still open: a
   per-project split needs per-event data (see 6).
4. **Huginn `llm_calls` and Brokkr `generations` ingest** through the same API.
5. **Plan fees:** confirm the ChatGPT Plus fee; add plan changes as new `plan` rows.
6. **Prices:** fill `price` for models ccusage cannot price; optionally a per-event table
   (`usage_event`, unique source key) if per-project or per-session splits are needed.
7. Quota collection from other machines (including a second mini PC).
8. **Quota history and reset markers** (owner, 2026-12-10). `quota_window` keeps only the
   latest observation, so the page cannot show when a window reset. The owner reset the
   Claude limit by hand on 2026-12-10; Andvari saw the new state (weekly 0 %) but kept no
   record of the reset. To do:
   - Add a history table (for example `quota_observation`) next to `quota_window`. Append
     each accepted observation; keep `quota_window` as the latest-value view.
   - Detect a reset: `used_pct` drops sharply, or `resets_at` moves forward before the old
     reset time (this also catches a manual reset).
   - Show reset markers on the daily chart, and optionally a "% of weekly limit" line next to
     the cost at API list price.
   - History starts at deploy. The 2026-12-10 reset cannot be recovered.
