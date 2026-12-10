# Andvari browser harness

The real page (`web/index.html`) in headless Chromium, against the **real FastAPI app**
(`andvari.server:app`) on a **synthetic ledger**. Never the owner's database. Shaped like
Huginn's harness (`huginn/tools/harness/`), scaled to one page.

Human spec of every case: [`docs/frontend-test-cases.md`](../../docs/frontend-test-cases.md).
Machine spec: [`cases/`](./cases) (one file per case).

## Run

```bash
cd tools/harness
npm ci && npx playwright install chromium     # once
uv sync                                       # once, in the repo root (the server's Python)

node harness.mjs                    # every case on each of its device profiles
node harness.mjs I5 C*              # some: exact ids, or a prefix with *
node harness.mjs tag:smoke          # the CI smoke set
node harness.mjs --failed           # only what failed in the previous run
node harness.mjs --list             # every case with its tags and devices
node harness.mjs --serve            # one server left running (port 8811), to poke at by hand
node harness.mjs --device phone     # one device profile only
node harness.mjs --headed           # watch it
```

In the lab container Chromium needs the unpacked system libraries first:
`source ~/tools/chromium-deps/env.sh`.

Options: `--workers N` · `--timeout S` (per case, default 90) · `--slow N` · `--latency MS`.

### A slow phone, on this machine

```bash
node harness.mjs --slow 4 --latency 1500     # CPU 4× slower, every /api/ answer 1.5 s late
```

`--slow N` throttles each page's CPU (Chrome's own CPU throttling). `--latency MS` delays every
request to `/api/`. Upper bounds (a case's time limit, a `waitFor`) stretch with them; nothing
else does. Every case passes under these two options. A case that needs a fixed pause is wrong:
wait for a condition instead.

## Devices

| Profile | What |
|---|---|
| `phone` | Playwright's `Pixel 7` descriptor: 412×839, DPR 2.625, touch, mobile Android Chrome UA. The owner's phone class. |
| `desktop` | 1280×900, DPR 1, mouse. |

A case runs on both unless it names `devices: ['phone']`. A run is `<id>@<device>`.

## What is real, and what is not

| Real | Stood in for |
|---|---|
| The FastAPI app, every route, SQLite, the schema, the queries, the insight rules, the page as served | The data: `server/fixture.py` (synthetic, deterministic, relative to today) |
| The write path the data goes through (`ingest.upsert`, provider and billing mappings, frozen prices) | ccusage and the hourly loop: off (`ANDVARI_LOOP=0`, no spaces) |
| ECharts 6.1.0 (the exact version the page names) | jsDelivr: served from `node_modules/echarts` |
| The page's fonts (system stacks since 0.6.0; no web font) | Google Fonts, should a page use them again: served from `.cache/fonts` (offline, an empty stylesheet) |

Everything else the page reaches for is refused, and that fails the case.

The server (`server/app_server.py`) adds two routes under `/__harness/` (the app gets none):
`GET /__harness/health` (version, what each dataset holds) and `POST /__harness/dataset`
(`synthetic` or `empty`; a case names its dataset, the runner sets it before the case).

A case **fails** when an assertion fails, the page throws or logs a console error, a request to
the app answers ≥ 400, or the page reaches outside the box.
For a fallback test, `expectedHttpError` permits one specified path and status.

## Writing a case

```js
export default {
  id: 'C10', title: 'What it proves, in one line',
  why: 'Why this case exists: the bug or the decision it holds.',
  tags: ['charts', 'smoke'],          // smoke = also on every CI push
  devices: ['phone'],                 // optional (default: phone and desktop)
  dataset: 'empty',                   // optional (default: synthetic)
  storage: { 'andvari.period': '30' },// optional: localStorage before the first load
  reducedMotion: 'reduce',            // optional
  run: async h => {
    await h.open();                                         // load, wait until ready
    await h.click('#period button[data-v="30"]');
    await h.waitFor(() => state.data && window.__h.pressed('period') === '30', null, 'period 30');
    h.check(await h.eval(() => window.__h.hscroll()) <= 0, 'no horizontal scroll');
    await h.shot('thirty');
  },
};
```

`h`: `open`, `waitFor(fn, arg, desc, ms)`, `check(ok, desc, value)`, `eval`, `click`, `swipe(sel, dx)`
(real touch events), `api(path)` (the truth to compare the screen to), `shot(name)`, `page`
(Playwright), `device`, `fx` (what the dataset holds). Page probes in `window.__h`: `ready`,
`points(chartId)` (non-zero data points per series), `inView`, `hscroll`, `pressed`, `current`,
`shown`. Page globals (`state`, `story`, `E`, `fmtUsd`, ...) are readable in `eval`.

Rules: compare the screen with the API, not with a number written in the case; wait for a
condition, never for time; to test a race, hold an answer with `page.route` and release it.

## Output

Each run writes `out/runs/<stamp>/`: `results.json`, `summary.md` (failures with their values and
screenshots), the server logs, and `cases/<id>@<device>/` with the case's screenshots. A failing
case gets `zz_failure.png` (full page) at the moment it failed. `out/latest` points at the newest
run; the last ten runs are kept. `out/` is gitignored.

## CI

`.github/workflows/ci.yml`, job `harness` (after the tests):
- `tag:smoke` on every push and pull request;
- every case weekly (Sunday 04:23 UTC) and on a manual dispatch (with an optional selection).

A failed run keeps `out/runs/` as an artifact for 7 days. The job runs on `ubuntu-24.04`, not
`ubuntu-latest`: that label is Ubuntu 26.04 since 2026-10-19, and Playwright 1.60 cannot install a
browser there. To move: bump Playwright (1.64+ knows 26.04), run every case locally, then change
the line.
