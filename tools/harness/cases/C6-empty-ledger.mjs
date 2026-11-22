export default {
  id: 'C6', title: 'An empty ledger: no intro, zeros in the KPIs, charts drawn empty, no error',
  why: 'A fresh install or a new database has no rows. The page must say "nothing yet", not crash.',
  tags: ['empty', 'smoke'],
  dataset: 'empty',
  run: async h => {
    const ins = await h.api('/api/insights');
    h.check(ins.insights.length === 0, 'the API has no insights for an empty ledger', ins.insights.length);
    await h.open();
    const got = await h.eval(() => ({
      intro: document.getElementById('intro').hidden, replay: document.getElementById('replay').hidden,
      kpis: [...document.querySelectorAll('#kpis .kpi .value')].map(e => e.textContent),
      err: document.querySelector('#kpis .err')?.textContent || null,
      charts: Object.keys(E).sort(),
    }));
    h.check(got.intro && got.replay, 'no intro and no replay button', got);
    h.check(!got.err, 'no error message', got.err);
    h.check(got.kpis.length === 5 && got.kpis.slice(0, 4).every(v => v === '0'), 'the token KPIs show 0', got.kpis);
    h.check(got.charts.length === 6, 'all six charts exist', got.charts);
    for (const p of ['30', 'all']) {
      await h.click(`#period button[data-v="${p}"]`);
      await h.waitFor(p => window.__h.pressed('period') === p && state.data, p, `period ${p} loads`);
    }
    await h.click('#theme');
    await h.shot('empty');
  },
};
