# Frontend test cases

The human spec of every browser case. The harness in [`tools/harness/`](../tools/harness/) runs
them: the real page in Chromium against the real FastAPI app on a synthetic ledger
(`tools/harness/server/fixture.py`), never the owner's database. One file per case in
`tools/harness/cases/`.

- **Run:** `node tools/harness/harness.mjs [ids | tag:… | --failed]` (see the harness README).
- **Devices:** each case runs on the **phone** profile (Playwright's `Pixel 7` descriptor:
  412×839, DPR 2.625, touch, Android Chrome user agent) and on the **desktop** profile (1280×900),
  unless its row says otherwise (I3 runs on the phone only).
- **Every case also fails when:** the page throws or logs a console error, a request to the app
  answers ≥ 400, or the page reaches for anything outside the box (only the app and ECharts 6.1.0
  are served; ECharts from a local copy). C11 and C13 expect HTTP 503 from `/api/now`.
- **Wait for conditions, not for time.** Every case passes under `--slow 4 --latency 1500`
  (CPU 4× slower, every `/api/` answer 1.5 s late). A case that needs a fixed pause is wrong.
- **Extend:** describe the path here first, then add `tools/harness/cases/<id>-<slug>.mjs`.

## The synthetic ledger

About five months of history ending today (Europe/Warsaw), written through `ingest.upsert`:
two machines (`lab-host`, `mini-pc`), four sources, and ten models.
Stories: a record day 3 days ago (claude-opus-5-5 ×7), a new model 4 days ago (`gpt-6.3-sol`),
a model quiet for 20 days (`gemini-3-pro`, the filter insight), unpriced rows
(`gpt-6.2-astra`), days off, and the seeded plans. Gemini 4 Neon has Antigravity subscription
usage and OpenCode Vertex credit usage. The synthetic Google AI Pro discount is active today.
Quota fixtures include an expired Codex window, reset credits, and two Google pools.
They include a blocked pool, stale observations, a peak multiplier, and old and recent resets.
A synthetic Google Cloud Free Trial credit pool is anchored relative to today.
The `empty` dataset has the seeded plans and credit pool only.

## Intro (insight story)

| ID | Path | Expected |
|----|------|----------|
| **I1** | Open the page | The page starts at scroll 0 with the overview below the Now panel. The overview has one slide per `/api/insights` item in API order. Check one marker per slide, counter `1 / n`, and kicker `Ciekawostka 1 z n`. The heatmap follows the overview. The replay button is hidden while the overview is on screen. |
| **I2** | `Dalej →` / `←` through every card; the last card; replay; arrow keys (desktop) | Each press moves one card; the marker, the counter and the back button follow. The last card says `Do wykresów ↓` and scrolls to the stats (the cards stay); `▶ Przegląd` then goes back **to card 1**. On desktop ArrowRight / ArrowLeft move (also in quick succession) and Escape scrolls to the stats. |
| **I3** | Scroll to the overview and swipe the track (phone only) | A left swipe shows the next card. A right swipe returns to the previous card. The marker, counter, and `done` markers follow. |
| **I4** | Tap a progress marker | It jumps to that card; exactly the markers before it are `done`; one is current. Marker 1 returns to the start and disables `←`. |
| **I5** | `Pokaż mi` on every insight in turn | The period, grain and split buttons show the insight's focus; the drawn data is the API's for that period; the target chart is on screen and holds data; a filter insight shows the chip with its value and draws only its rows; no filter is left over from the previous insight; a calendar insight points the tooltip at its day; the chip `✕` clears the filter. |
| **I6** | `Pomiń`, reload, `Pomiń`, `▶ Przegląd` (with an old 0.5 `andvari.introSeen` = today in storage) | The page starts at scroll 0 on every load. The overview starts open at card 1. `Pomiń` scrolls to the stats. When the overview is off screen, `▶ Przegląd` appears and returns to card 1. |

## Charts

| ID | Path | Expected |
|----|------|----------|
| **C1** | Load, skip the intro | All six ECharts instances (calendar, cost, token kinds, Sankey, treemap, plans) hold non-zero series data on a real canvas; five KPIs; the cache-read and value KPIs and the table total equal the API totals; one table row per provider. |
| **C2** | Period `30 dni`, `Wszystko`, `7 dni`; `Tygodnie` on all | Each period loads the API's period (start day); one axis bucket per day; the value KPI equals the API total; the choice is remembered. `Wszystko` starts on the ledger's first day; weeks give one bucket per Monday. |
| **C3** | Token kinds `Log`, back to `Liniowa` | Log: a log axis and four separate lines, each with data. Linear: one stack. |
| **C4** | Theme toggle; reload | Dark by default (Void background), light after the toggle (paper background), remembered after a reload. In both themes every text token pair has contrast ≥ 4.5 (WCAG AA): fg, muted, accent-ink and warn on bg/card, on-accent on accent-btn. No colour token (categorical, token kinds, accents, heatmap, bars) is amber, orange, yellow or plain blue (hue 15–70° or 195–240° at saturation > 0.3). Every chart is redrawn with data. |
| **C5** | Now panel, intro, charts, each split on 30 days and all, the light theme | No horizontal page scroll anywhere (`scrollWidth ≤ clientWidth`). |
| **C6** | The empty dataset | No insights: no intro and no replay button; the token KPIs show 0; all six charts exist; no error message; the periods and the theme still work. |
| **C7** | Click every segmented control button in turn | Each button becomes pressed; a period button loads its data; after every click every chart still holds data. |
| **C8** | `30 dni` with its answer held, then `Wszystko`; then the held answer arrives | The page ends on `Wszystko` with all history: a late answer for an older choice is dropped. |
| **C9** | `Pokaż mi` (treemap insight) while the usage answers are held | No error; when the data arrives the treemap is drawn. |
| **C10** | Split by `Źródło`, inspect the Sankey, switch to `Dostawca`, then inspect the Google AI Pro plan and overview | `Antigravity` and `opencode` appear as separate sources and one `google` provider. Google AI Pro counts only Antigravity. Its bar uses the list fee. The label, tooltip and subscription insight show both list and paid multipliers. |
| **C11** | Force `/api/now` to fail. Load quota windows, then reload with no windows or reset events. Check at 360px on the phone and at desktop width. | The fallback cards show used quota, remaining quota, reset countdowns, and observation age. Google has two pool labels. An expired reset dims the old meter and hides the remaining quota. The cards fit without horizontal scroll. The panel is hidden when it has no data. |
| **C12** | Load credit balance, switch period, reload with an expired pool, then reload with no pools. Check at 360px on the phone and at desktop width. | The credits section shows remaining USD and PLN, percentage, spent vs total pool, expiry countdown, and a remaining-balance meter. Switching periods does not change the balance. An expired pool dims the meter and shows an expired label. No credits section appears after an empty response. |
| **C13** | Load the Now panel. Hold both answers to a visibility refresh. Refresh again with HTTP 503 from `/api/now` and an empty reset list. Release the held answers. | The panel precedes the overview. Cards match the API rank and show reasons, weekly pace markers, and any reset credits. Reset times use Warsaw time. The heading names manual resets and only manual resets from the last seven days appear; the recent natural reset in the API stays hidden. The newer refresh shows fallback meters and hides the empty list. Late answers cannot replace either result. |
| **C14** | Load the Now panel with a Codex grant and a manual Claude grant. Check the phone at 360 px and the desktop. | Each grant shows its Polish title, Warsaw expiry, days left, and advice. The date-only expiry names the start of the day. Codex shows hours saved and both weekly reset times. Claude shows the restored quota and the fixed reset time. The grant lines fit the viewport. |
| **C15** | Open the `Podsumowanie` (Year in Review) tab, toggle `Token Volume`, `Heatmap: Steps` and model trace, then return to `Przegląd`. | The English one-slider infographic renders with 5 KPI cards, monthly/calendar/weekly SVGs, and subscription vs API ROI cards; no horizontal overflow; toggles update cleanly; returning restores the dashboard. |

## Calm page

| ID | Path | Expected |
|----|------|----------|
| **R1** | Open the page | Every canvas belongs to a chart (no decoration canvas, no digital rain); no text glow; once the charts have drawn, the page asks for no animation frame for a whole second. |

## Findings

What the harness found on its first runs (2026-11-22), all fixed in v0.5.0:

- **C8:** a late answer for a period chosen earlier overwrote the period chosen after it (the
  buttons said `Wszystko`, the charts showed 30 days). `refresh()` now draws only the latest request.
- **C9:** `Pokaż mi` tapped before the usage data arrived threw `TypeError` in `pointAt`
  (no treemap instance yet).
- **I2:** `▶ Przegląd` after the last card reopened the story halfway back: `scrollTo({behavior:
  "auto"})` takes the CSS smooth scroll, and the page scroll cut it short. Now `"instant"`.
- **I2:** ArrowRight then ArrowLeft in quick succession lost the Left (the handler read the back
  button, which updates only when the scroll settles).
- **C4:** the old light theme's accent text had contrast 3.6 (below AA).
- **Screenshots:** ECharts measured legend text before the web font loaded, so the legend labels
  overlapped; the charts redraw once `document.fonts` is ready.

0.6.0 (2026-11-22, owner: "too loud", "the overview never starts on its own"): the Matrix look
and its digital rain are gone (R1/R2 replaced by the calm-page case R1); the "seen today" flag is
gone (I6/I7 replaced by "cards on every load", I6). The I2 replay fix stays: `▶ Przegląd` is now
"back to card 1" while the cards are off screen. Under `--slow 4 --latency 1500` the new I6
found that the replay button in the header row added a line on the phone when it appeared,
which pushed the cards back on screen and hid the button again (an unstable target). It now
floats at the bottom right and never moves the page.
