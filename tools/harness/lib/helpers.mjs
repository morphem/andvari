/* What a case is written with: `run: async h => { ... }`.
 *
 *   h.page, h.device ('phone' | 'desktop'), h.base, h.fx (what the dataset holds)
 *   h.open()                      load the page and wait until it is ready (data, charts, insights)
 *   h.waitFor(fn, arg, desc, ms)  wait for a page-side condition; ms is stretched by --slow/--latency
 *   h.check(ok, desc, value)      an assertion; a false one fails the case, the run goes on
 *   h.eval(fn, arg)               page.evaluate
 *   h.click(sel)                  click (a tap on the phone profile)
 *   h.swipe(sel, dx)              a real touch swipe across an element (CDP touch events)
 *   h.api(path)                   the same API the page reads, asked directly (the truth to compare to)
 *   h.shot(name)                  a screenshot into the case's folder
 *
 * In the page, window.__h has small read-only probes (charts, viewport, scroll). Wait for a
 * condition, never for time: a fixed pause is the assumption --slow and --latency exist to break.
 */
import { mkdirSync } from 'fs';
import { join } from 'path';

// Page-side probes. They read the page's own globals (state, story, E) lazily, at call time.
export function probes() {
  window.__h = {
    ready: () => {
      try {
        return !!(window.echarts && state.data && state.all && story.today !== null
          && document.querySelector('#kpis .kpi') && E['ec-cost'] && E['ec-cal']);
      } catch { return false; }
    },
    // How many non-zero data points each series of a chart holds.
    points: id => {
      const chart = E[id]; if (!chart) return null;
      const pos = d => d == null ? false
        : typeof d === 'number' ? d > 0
        : Array.isArray(d) ? pos(d[d.length - 1])
        : typeof d === 'object' ? (d.children ? d.children.some(pos) : pos(d.value)) : false;
      return chart.getOption().series.map(s => (s.links || s.data || []).filter(pos).length);
    },
    inView: sel => {
      const r = document.querySelector(sel).getBoundingClientRect();
      const visible = Math.min(r.bottom, innerHeight) - Math.max(r.top, 0);
      return visible >= Math.min(r.height, innerHeight) * 0.5;
    },
    hscroll: () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    pressed: group => document.querySelector(`#${group} button[aria-pressed="true"]`)?.dataset.v,
    current: () => [...document.querySelectorAll('#markers button')].findIndex(b => b.getAttribute('aria-current') === 'true'),
    // The slide the track actually shows (by scroll position).
    shown: () => { const t = document.getElementById('track'); return Math.round(t.scrollLeft / (t.clientWidth || 1)); },
  };
}

export function helpers({ page, ctx, base, fx, device, stretch }) {
  const h = {
    page, base, fx, device, stretch,
    check: (ok, desc, val) => ctx.asserts.push({ desc, ok: !!ok, val: ok ? undefined : val }),
    eval: (fn, arg) => page.evaluate(fn, arg),
    async waitFor(fn, arg, desc, ms = 15000) {
      try {
        await page.waitForFunction(fn, arg, { timeout: Math.round(ms * stretch) });
        return true;
      } catch (e) {
        if (/Timeout/.test(String(e))) throw new Error(`timed out waiting for: ${desc || String(fn).slice(0, 120)}`);
        throw e;
      }
    },
    async open(path = '/') {
      await page.goto(base + path, { waitUntil: 'domcontentloaded', timeout: Math.round(30000 * stretch) });
      await h.waitFor(() => window.__h.ready(), null, 'the page is ready (data, charts, insights)', 30000);
    },
    async click(sel) {
      await page.locator(sel).first().click({ timeout: Math.round(10000 * stretch) });
    },
    async swipe(sel, dx) {
      const box = await page.locator(sel).first().boundingBox();
      const cdp = await page.context().newCDPSession(page);
      const y = box.y + box.height / 2;
      const x0 = dx < 0 ? box.x + box.width * 0.85 : box.x + box.width * 0.15;
      const pt = x => [{ x, y, radiusX: 4, radiusY: 4, force: 1, id: 1 }];
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: pt(x0) });
      for (let i = 1; i <= 12; i++) {
        await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: pt(x0 + (dx * i) / 12) });
      }
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
      await cdp.detach();
    },
    async api(path) {
      const r = await fetch(base + path);
      if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
      return r.json();
    },
    async shot(name) {
      mkdirSync(ctx.dir, { recursive: true });
      const f = join(ctx.dir, `${String(ctx.n++).padStart(2, '0')}_${name}.png`);
      await page.screenshot({ path: f });
      ctx.shots.push(f);
    },
  };
  return h;
}
