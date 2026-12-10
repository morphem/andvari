export default {
  id: 'C5', title: 'No horizontal page scroll: intro, charts, every split and period, the light theme',
  why: 'On a 412 px phone one wide element makes the whole page slide sideways under the thumb.',
  tags: ['layout', 'smoke'],
  run: async h => {
    await h.open();
    await h.waitFor(() => document.querySelector('.quota-rank') && !document.getElementById('quota-events').hidden,
      null, 'the Now panel is ready');
    const check = async where => h.check(await h.eval(() => window.__h.hscroll()) <= 0, `no horizontal scroll: ${where}`,
      await h.eval(() => window.__h.hscroll()));
    await check('Now panel and intro');
    await h.click('#skip');
    await check('charts');
    for (const p of ['30', 'all']) {
      await h.click(`#period button[data-v="${p}"]`);
      await h.waitFor(p => state.data && window.__h.pressed('period') === p && E['ec-cost'].getOption().xAxis[0].data.length > 7 , p, `period ${p}`);
      for (const s of ['model', 'source', 'machine']) {
        await h.click(`#split button[data-v="${s}"]`);
        await check(`period ${p}, split ${s}`);
      }
    }
    await h.click('#theme');
    await check('light theme');
    await h.page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    await h.shot('bottom');
  },
};
