// "Pokaż mi" for every insight: the controls take the insight's focus, the data is the period's
// data (compared with the API), the filter chip matches, and the target chart is on screen and drawn.
const EC = { calendar: 'ec-cal', cost: 'ec-cost', kinds: 'ec-kinds', tokens: 'ec-kinds', sankey: 'ec-sankey',
             treemap: 'ec-treemap', subs: 'ec-subs' };
const CARD = { calendar: 'card-calendar', cost: 'card-cost', kinds: 'card-kinds', tokens: 'card-kinds',
               sankey: 'card-sankey', treemap: 'card-treemap', subs: 'card-subs', table: 'card-table' };

export default {
  id: 'I5', title: '"Pokaż mi" on every insight lands on the right chart with the right period, split and filter',
  why: 'An insight is a claim; "Pokaż mi" is its proof. A wrong period or a lost filter shows the owner a different story.',
  tags: ['intro', 'show-me', 'smoke'],
  timeout: 150,
  run: async h => {
    const { insights } = await h.api('/api/insights');
    await h.open();
    for (const [i, it] of insights.entries()) {
      const f = it.focus;
      const want = await h.api(`/api/usage?days=${f.period}`);
      await h.click(`#markers button:nth-child(${i + 1})`);
      await h.waitFor(i => window.__h.shown() === i, i, `card ${i + 1} is shown`);
      await h.click(`#track [data-show="${i}"]`);
      const card = '#' + (CARD[f.chart] || 'card-cost');
      await h.waitFor(({ f, start, card }) => window.__h.pressed('period') === f.period && state.data.start === start
        && window.__h.pressed('grain') === f.grain && window.__h.pressed('split') === f.split
        && window.__h.inView(card), { f, start: want.start, card }, `${it.id}: controls, data and ${card} on screen`);
      const got = await h.eval(({ f, ec }) => ({
        filter: state.filter, chip: document.getElementById('filter').classList.contains('on'),
        chipText: document.getElementById('filter-text').textContent, points: window.__h.points(ec),
        rows: applyFilter(state.data.rows).map(r => f.filter ? r[Object.keys(f.filter)[0]] : null),
        sankeyMetric: window.__h.pressed('sankey-metric'), kindsScale: window.__h.pressed('kinds-scale'),
      }), { f, ec: EC[f.chart] });
      h.check(got.points && got.points.reduce((a, b) => a + b, 0) > 0, `${it.id}: the ${f.chart} chart is drawn with data`, got.points);
      if (f.filter) {
        const [k, v] = Object.entries(f.filter)[0];
        const label = k === 'source' && v === 'antigravity' ? 'Antigravity' : v;
        h.check(got.filter && got.filter.key === k && got.filter.value === v, `${it.id}: the filter is ${k} = ${v}`, got.filter);
        h.check(got.chip && got.chipText.includes(label), `${it.id}: the filter chip names ${label}`, got.chipText);
        h.check(got.rows.length > 0 && got.rows.every(x => x === v), `${it.id}: only ${v} rows are drawn`, [...new Set(got.rows)]);
      } else {
        h.check(!got.filter && !got.chip, `${it.id}: no filter is left on`, got.filter);
      }
      if (f.metric && f.chart === 'sankey') h.check(got.sankeyMetric === f.metric, `${it.id}: the flow shows ${f.metric}`, got.sankeyMetric);
      if (f.chart === 'kinds') h.check(got.kindsScale === 'linear', `${it.id}: token kinds on the linear scale`, got.kindsScale);
      if (f.chart === 'calendar' && f.day) {
        await h.waitFor(day => document.getElementById('ec-cal').textContent.includes(dayLong(day)), f.day,
          `${it.id}: the calendar points at ${f.day}`);
      }
      await h.shot(`show-${it.id}`);
    }
    if (await h.eval(() => state.filter)) {
      await h.click('#filter-clear');
      await h.waitFor(() => !state.filter && !document.getElementById('filter').classList.contains('on'), null, 'the chip clears the filter');
    }
  },
};
