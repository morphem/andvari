// Breadth: click every control button on the page. The runner's error trap is the assertion, and
// after each click every chart must still hold data.
export default {
  id: 'C7', title: 'Every control button, clicked in turn, leaves every chart drawn and no error',
  why: 'A control added tomorrow is exercised without a new case.',
  tags: ['charts', 'sweep'],
  timeout: 150,
  run: async h => {
    await h.open();
    await h.click('#skip');
    const sels = await h.eval(() => [...document.querySelectorAll('.seg button')].map(b => `#${b.closest('.seg').id} button[data-v="${b.dataset.v}"]`));
    h.check(sels.length >= 15, 'the sweep finds the control buttons', sels.length);
    for (const sel of sels) {
      await h.click(sel);
      await h.waitFor(sel => document.querySelector(sel).getAttribute('aria-pressed') === 'true', sel, `${sel} is pressed`);
      if (sel.startsWith('#period')) {
        const p = sel.match(/"(.+)"/)[1];
        const want = (await h.api(`/api/usage?days=${p}`)).start;
        await h.waitFor(s => state.data.start === s, want, `${sel}: its data arrived`);
      }
      const pts = await h.eval(() => ['ec-cal', 'ec-cost', 'ec-kinds', 'ec-sankey', 'ec-treemap', 'ec-subs']
        .map(id => window.__h.points(id).reduce((x, y) => x + y, 0)));
      h.check(pts.every(n => n > 0), `after ${sel}: every chart has data`, pts);
    }
  },
};
