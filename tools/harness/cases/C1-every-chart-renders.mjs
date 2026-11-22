const CHARTS = ['ec-cal', 'ec-cost', 'ec-kinds', 'ec-sankey', 'ec-treemap', 'ec-subs'];

export default {
  id: 'C1', title: 'Every chart renders with data; the KPIs and the table match the API',
  why: 'A chart can fail silently: an empty canvas throws nothing. ECharts must hold series data, and the numbers must be the server\'s.',
  tags: ['charts', 'smoke'],
  run: async h => {
    const api = await h.api('/api/usage?days=7');
    await h.open();
    await h.click('#skip');
    for (const id of CHARTS) {
      const pts = await h.eval(id => window.__h.points(id), id);
      h.check(pts && pts.length && pts.reduce((a, b) => a + b, 0) > 0, `${id} has series data`, pts);
      const box = await h.page.locator(`#${id} canvas`).first().boundingBox();
      h.check(box && box.width > 100 && box.height > 80, `${id} draws on a real canvas`, box);
    }
    const got = await h.eval(() => ({
      kpis: [...document.querySelectorAll('#kpis .kpi .value')].map(e => e.textContent),
      rows: document.querySelectorAll('#tbl tbody tr').length,
      total: document.querySelector('#tbl tfoot td:last-child').textContent,
    }));
    const usd = await h.eval(m => fmtUsd(m), api.totals.cost_usd_micros);
    const tok = await h.eval(v => fmtTok(v), api.totals.cache_read);
    h.check(got.kpis.length === 5, 'five KPI cards (four token kinds and the value)', got.kpis);
    h.check(got.kpis[2] === tok, 'the cache-read KPI is the API total', [got.kpis[2], tok]);
    h.check(got.kpis[4].replace('*', '') === usd, 'the value KPI is the API total', [got.kpis[4], usd]);
    h.check(got.total === usd, 'the table total is the API total', [got.total, usd]);
    h.check(got.rows === new Set(api.rows.map(r => r.provider)).size, 'one table row per provider', got.rows);
    await h.shot('charts');
  },
};
