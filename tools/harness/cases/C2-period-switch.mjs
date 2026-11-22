export default {
  id: 'C2', title: 'The period switch 7 / 30 / all loads that period; days and weeks bucket it',
  why: 'Each period is a new API call. The axis must have one bucket per day (or week) of the period the server answered.',
  tags: ['charts', 'smoke'],
  run: async h => {
    await h.open();
    await h.click('#skip');
    for (const p of ['30', 'all', '7']) {
      const api = await h.api(`/api/usage?days=${p}`);
      await h.click(`#period button[data-v="${p}"]`);
      await h.waitFor(({ p, start }) => window.__h.pressed('period') === p && state.data.start === start, { p, start: api.start },
        `period ${p} is loaded`);
      const days = Math.round((new Date(api.end) - new Date(api.start)) / 864e5) + 1;
      const got = await h.eval(() => ({ axis: E['ec-cost'].getOption().xAxis[0].data.length,
        value: document.querySelectorAll('#kpis .kpi .value')[4].textContent.replace('*', ''),
        stored: localStorage.getItem('andvari.period') }));
      const usd = await h.eval(m => fmtUsd(m), api.totals.cost_usd_micros);
      h.check(got.axis === days, `period ${p}: one bucket per day (${days})`, got.axis);
      h.check(got.value === usd, `period ${p}: the value KPI is the API total`, [got.value, usd]);
      h.check(got.stored === p, `period ${p} is remembered`, got.stored);
      if (p === 'all') {
        h.check(api.start === h.fx.first_day, 'all = from the first day of the ledger', api.start);
        await h.click('#grain button[data-v="week"]');
        const weeks = await h.eval(({ s, e }) => bucketKeys(s, e).length, { s: api.start, e: api.end });
        await h.waitFor(n => E['ec-cost'].getOption().xAxis[0].data.length === n, weeks, `weeks: ${weeks} buckets`);
        await h.shot('all-weeks');
        await h.click('#grain button[data-v="day"]');
      }
    }
  },
};
