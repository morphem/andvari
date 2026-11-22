export default {
  id: 'C3', title: 'The token-kinds chart switches between a linear stack and log lines',
  why: 'Cache reads are 100× the output; the log scale is how the small kinds stay visible. Stacking on a log axis lies.',
  tags: ['charts'],
  run: async h => {
    await h.open();
    await h.click('#skip');
    const read = () => h.eval(() => { const o = E['ec-kinds'].getOption();
      return { type: o.yAxis[0].type, stacks: o.series.map(s => s.stack || null), pts: window.__h.points('ec-kinds') }; });
    let k = await read();
    h.check(k.type === 'value' && k.stacks.every(s => s === 'k'), 'linear by default: one stack', k);
    await h.click('#kinds-scale button[data-v="log"]');
    await h.waitFor(() => E['ec-kinds'].getOption().yAxis[0].type === 'log', null, 'the axis turns log');
    k = await read();
    h.check(k.stacks.every(s => s === null), 'log: the kinds are separate lines', k.stacks);
    h.check(k.pts.every(n => n > 0), 'log: every kind still has data', k.pts);
    await h.shot('log');
    await h.click('#kinds-scale button[data-v="linear"]');
    await h.waitFor(() => E['ec-kinds'].getOption().yAxis[0].type === 'value', null, 'back to linear');
  },
};
