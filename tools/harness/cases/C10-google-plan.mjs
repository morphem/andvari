const times = r => '×' + new Intl.NumberFormat('pl-PL', {
  minimumFractionDigits: r >= 9.95 ? 0 : 1, maximumFractionDigits: r >= 9.95 ? 0 : 1,
}).format(r);
const usd = micros => new Intl.NumberFormat('pl-PL', {
  minimumFractionDigits: 2, maximumFractionDigits: 2,
}).format(micros / 1e6) + '\u00a0USD';

export default {
  id: 'C10', title: 'Google AI Pro shows both fees and excludes OpenCode Vertex credit',
  why: 'Antigravity and OpenCode can run the same Google model, but only Antigravity uses the plan.',
  tags: ['charts', 'smoke'],
  run: async h => {
    const usage = await h.api('/api/usage?days=7');
    const plan = usage.subscriptions.find(s => s.provider === 'google');
    const rows = usage.rows.filter(r => r.provider === 'google');
    const value = mode => rows.filter(r => r.billing_mode === mode)
      .reduce((sum, r) => sum + r.cost_usd_micros, 0);
    h.check(value('credit') > 0 && value('subscription') > 0, 'both Google billing modes have value');
    h.check(plan.value_usd_micros === value('subscription'), 'the plan excludes Vertex credit', plan);
    h.check(plan.paid_usd_micros > 0 && plan.paid_usd_micros < plan.fee_usd_micros, 'the plan has a discount', plan);

    await h.open();
    await h.click('#split button[data-v="source"]');
    const sourceView = await h.eval(() => {
      const sankey = E['ec-sankey'].getOption().series[0];
      const names = [...document.querySelectorAll('#tbl tbody td:first-child')].map(e => e.textContent);
      return {
        series: E['ec-cost'].getOption().series.map(s => s.name), names,
        antigravity: sankey.label.formatter({ name: 's:antigravity' }),
        sources: sankey.links.filter(link => link.target === 'x:gemini-4-neon').map(link => link.source),
      };
    });
    h.check(sourceView.series.includes('Antigravity') && sourceView.series.includes('opencode'),
      'cost bars show both source names', sourceView.series);
    h.check(sourceView.names.includes('Antigravity') && sourceView.names.includes('opencode'),
      'the table shows both source names', sourceView.names);
    h.check(sourceView.antigravity === 'Antigravity' && sourceView.sources.includes('s:antigravity')
      && sourceView.sources.includes('s:opencode'), 'the Sankey separates both sources for the same model', sourceView);

    await h.click('#split button[data-v="provider"]');
    const googleBars = await h.eval(() => E['ec-cost'].getOption().series.filter(s => s.name === 'google'));
    const providerValue = googleBars[0]?.data.reduce((sum, v) => sum + v, 0) ?? 0;
    h.check(googleBars.length === 1 && Math.round(providerValue * 1e6) === value('credit') + value('subscription'),
      'a single Google provider bar includes both billing modes', providerValue);

    const listTimes = times(plan.value_usd_micros / plan.fee_usd_micros);
    const paidTimes = times(plan.value_usd_micros / plan.paid_usd_micros);
    const label = `${listTimes} (${paidTimes} zapł.)`;
    const chart = await h.eval(name => {
      const opts = E['ec-subs'].getOption();
      const i = opts.yAxis[0].data.indexOf(name);
      return { i, fee: opts.series[0].data[i], label: opts.series[1].label.formatter({ dataIndex: i }) };
    }, plan.plan);
    h.check(chart.fee === plan.fee_usd_micros / 1e6, 'the fee bar uses the list fee', chart);
    h.check(chart.label === label, 'the bar label shows both multipliers', chart.label);

    await h.page.locator('#ec-subs').scrollIntoViewIfNeeded();
    await h.eval(i => E['ec-subs'].dispatchAction({ type: 'showTip', seriesIndex: 1, dataIndex: i }), chart.i);
    const listFee = `${usd(plan.fee_usd_micros)} (${listTimes})`;
    const paidFee = `${usd(plan.paid_usd_micros)} (${paidTimes})`;
    await h.waitFor(({ listFee, paidFee }) => {
      const text = document.getElementById('ec-subs').textContent;
      return text.includes(`opłata cennikowa (okres)${listFee}`)
        && text.includes(`zapłacono (okres)${paidFee}`);
    }, { listFee, paidFee }, 'the tooltip shows both fees and multipliers');
    await h.shot('google-fees');

    const month = await h.api(`/api/usage?days=${Number(usage.end.slice(8, 10))}`);
    const google = month.subscriptions.find(s => s.provider === 'google');
    const monthFee = fee => `${usd(fee)} (${times(google.value_usd_micros / fee)})`;
    const insight = await h.eval(() => {
      const i = story.items.findIndex(item => item.id === 'subscription');
      return document.querySelectorAll('#track .slide')[i]?.textContent;
    });
    h.check(insight?.includes('Google AI Pro:') && insight.includes(monthFee(google.fee_usd_micros))
      && insight.includes(monthFee(google.paid_usd_micros)),
      'the subscription insight includes both Google fees and multipliers for the month to date', insight);
  },
};
