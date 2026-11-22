export default {
  id: 'C9', title: '"Pokaż mi" tapped before the chart data arrives works when the data comes',
  why: 'On a slow network the insights (small) arrive before the usage rows (large). A tap then must not throw.',
  tags: ['intro', 'show-me', 'race', 'smoke'],
  storage: { 'andvari.period': '30' },
  run: async h => {
    const { insights } = await h.api('/api/insights');
    const i = insights.findIndex(x => x.focus.chart === 'treemap');
    h.check(i >= 0, 'the ledger has a treemap insight', insights.map(x => x.id));
    let release;
    const held = new Promise(r => { release = r; });
    await h.page.route('**/api/usage?days=*', async route => { await held; await route.fallback(); });
    await h.page.goto(h.base + '/', { waitUntil: 'domcontentloaded' });
    await h.waitFor(() => !document.getElementById('intro').hidden, null, 'the intro opens before the charts have data');
    await h.click(`#markers button:nth-child(${i + 1})`);
    await h.waitFor(i => window.__h.shown() === i, i, 'the treemap card is shown');
    await h.click(`#track [data-show="${i}"]`);
    // The tap's follow-up (pointing at the chart) runs on a timer; its flash ends after it.
    await h.waitFor(() => document.querySelector('#card-treemap.flash'), null, 'the treemap card flashes');
    await h.waitFor(() => !document.querySelector('#card-treemap.flash'), null, 'the flash (and the pointing) is over');
    release();
    await h.waitFor(() => window.__h.ready() && window.__h.points('ec-treemap').reduce((a, b) => a + b, 0) > 0, null,
      'the data arrives and the treemap is drawn', 30000);
  },
};
