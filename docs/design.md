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
  micro-PLN. The dashboard shows remaining USD/PLN balance and days left in the credit section.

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

The [collector](../andvari/quota_collector.py) runs in `lab-host`. It reads the Codex,
Claude Code, and OpenCode Go quota APIs. Codex session quota events and the Claude Code status line serve as
fallbacks. The collector handles quota data only.
Google Antigravity uses `agy /usage` because the conversation DB does not report quota.
The collector checks the conversation DB modification time and limits the probe rate.
It excludes partner pools with no use and no active reset.

The collector sends quota fields to Andvari. It uses a separate key on the LAN ingest route.
The server reads the public OpenCode Go catalog and serves quota from SQLite.
The quota API and the page are behind Authelia on the public name. SWAG blocks quota ingest.

The Now panel shows a card for each ranked quota pool. If the advisor request fails, the panel
uses the quota API and groups the windows by provider. If multiple machines report the same
pool and window, the card shows the newest observation. Each footer shows the age of its latest
observation. After a reset, the page dims the expired meter and hides the remaining quota
until it receives a new observation.

## Quota reset types

| Type | Trigger and effect | Observed example |
|---|---|---|
| Scheduled fixed | The provider restores quota on its fixed schedule. | Claude, Google, and OpenCode Go weekly resets. |
| Scheduled from first use | The first use starts a window. The provider restores quota when that window ends. | Rolling usage windows, including Codex. |
| Manual keep | The user redeems a grant. The existing reset time remains in effect. | Claude weekly reset. |
| Manual restart | The user redeems a grant. A new window starts at redemption. | Codex full reset. |
| Model-scoped | The reset applies to the quota for one model. | Claude Fable weekly grant. |
| Provider-wide | The provider resets quotas for all users. | Google has done this. |

`andvari/mapping.py` records each provider's manual reset behavior and weekly schedule.
Codex uses `restart` and `rolling_from_reset`. Claude uses `keep` and `fixed`.
Google and OpenCode Go use `fixed`. There are no known user reset grants for either.

## Page intro (2026-11-22)

The owner did not know what to look at on the page. On every load, the page shows
a story of 5–7 insights between the Now panel and the charts. Use a swipe on a phone or the
buttons or arrow keys on a desktop. Each insight comes from a rule in `andvari/insights.py` on
the daily rows: this week vs the same weekdays of last week, the record day (all time and this
month) and its driver, model share of value, cache share and estimated saving, plan value vs
fee this month, a new source, new models, a model that stopped, and the machine split.
A rule with no data returns nothing. Rules rank by a fixed score. Daily grain means no hour,
weekday-of-use or streak facts.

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
   record of the reset. History starts at deploy; the 2026-12-10 reset cannot be recovered.

   Facts from the owner and live API checks on 2026-12-10 and 2026-12-11:
   - Claude's manual reset restored weekly quota to about 0% used. The reset time stayed
     at 2026-12-16 18:00 UTC. The restored capacity lasts until that reset time.
   - At 2026-12-10 23:27 UTC, a Codex reset lowered 5-hour use from 88% to 3%. It started
     a new 5-hour window. Weekly use fell from 94% to 1%.
   - The Codex weekly reset moved from 2026-12-12 08:37 UTC to 2026-12-17 23:27 UTC.
     The reset skipped about 33 hours of waiting and discarded 6% of the old weekly quota.
     It added no capacity per week. `available_count` fell from 2 to 1 and
     `applicable_available_count` stayed 0. Andvari recorded two manual resets with `credit_used = 1`.
   - The ChatGPT app says ChatGPT and Codex share the Codex limit.
   - Reset detection starts with a drop in `used_pct`.
   - The owner can use a manual reset at any time, also many in one week.
   - Codex: `GET https://chatgpt.com/backend-api/wham/usage` (Codex CLI token) returns
     `rate_limit_reset_credits.available_count` (2 on 2026-12-10) and
     `applicable_available_count` (0). The owner can reset now, so the second field does not
     mean "usable now". Its meaning is unknown. The ledger stores both counts.
   - Codex: `GET /backend-api/wham/rate-limit-reset-credits` returns the grant list and expiry.
     The collector uses the same authentication and cooldown as the usage API. It maps the title
     and reset type to a grant kind. Only a successful list reconciles missing API grants.
   - Anthropic: `api/oauth/usage` has no known reset-count field. It has many code-named
     fields that were all `null` after the reset. Anthropic gave a reset in the subscription,
     and a weekly reset for Fable only (owner's memory). Record which unknown top-level
     fields become non-null, so the next offer shows the field. The owner records Claude grants by hand.
     Anthropic shows the expiry date and time. OpenAI may show a date only.
   - Google Antigravity: `agy /usage` has no reset count. Google also reset quotas for all
     users; weekly windows stay fixed. Observe only.

   Backend work is complete.
   - Store accepted usage changes and reset-time changes in `quota_observation`. Keep the latest
     value in `quota_window`. Treat reset times less than 60 seconds apart as equal for history.
   - Record usage drops of at least 10 percentage points in `quota_reset`. A drop before the
     previous reset time is manual. All other drops are natural.
   - Store the latest Codex reset credit counts in `quota_credit`. A decrease supplies evidence
     for a manual reset in the same machine, person, provider, and pool within five minutes.
   - Store unknown non-null Anthropic fields in `quota_signal`. The identity of any Anthropic
     reset field remains open until the provider offers another reset.
   - Serve recent resets, current reset credits, and signals through `GET /api/quota/events`.
   - Store grants in `reset_grant`. When an API grant disappears, record the first absent list time
     as its redemption time. Use the provider's redemption time when it is available.

   The Now panel shows only manual resets from the last seven days; natural window expirations
   stay in the API history. Reset markers on the daily chart remain open. Consider a weekly limit percentage line alongside the cost at API list price.
9. **"Now" advisor** (owner, 2026-12-10).

   Backend work is complete.

   - Collect the rolling, weekly, and billing-month quotas for OpenCode Go.
   - Refresh the public OpenCode Go catalog in the hourly loop. Record model, limit, and price changes.
   - Include recent catalog changes in `GET /api/insights`.
   - Serve weekly pace, reset credits, grant plans, reset values, active price multipliers,
     and ranked quota pools through `GET /api/now`.
   - Serve the advisor, quota, quota events, usage, and insights through read-only MCP tools.
   - Plan available grants by expiry. Use Warsaw midnight for date-only expiry.
     Weekly dates beyond the next observed reset are projections at seven-day intervals.
     For rolling windows, the next observation after a reset can change these projections.
     Assign at most one grant per pool per weekly cycle.
   - Estimate the pool-wide weekly reset value from pool-wide grants that cover the weekly window.
     A 5-hour grant or a model grant cannot supply that estimate.

   The Now panel uses `/api/now` for quota state, ranking, and grant advice and
   `/api/quota/events` for the reset history. The panel shows only manual resets from the last
   seven days; natural resets stay in the API. It refreshes both endpoints every five minutes while
   the page is visible and when the page becomes visible. The credit section uses `/api/credits`.
   Reset markers on the daily chart remain open in step 8.
