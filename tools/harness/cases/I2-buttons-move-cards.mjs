export default {
  id: 'I2', title: 'The buttons (and the arrow keys) move the cards; the last one scrolls to the stats',
  why: 'The buttons are the way through the story when a swipe is not possible (desktop, a stiff touch).',
  tags: ['intro', 'smoke'],
  run: async h => {
    const n = (await h.api('/api/insights')).insights.length;
    await h.open();
    h.check(await h.eval(() => document.getElementById('prev').disabled), 'the back button is off on the first card');
    await h.click('#next');
    await h.waitFor(n => window.__h.shown() === 1 && window.__h.current() === 1
      && document.getElementById('count').textContent === `2 / ${n}` && !document.getElementById('prev').disabled, n,
      'card 2 is shown, marked and counted; back is on');
    await h.click('#prev');
    await h.waitFor(() => window.__h.shown() === 0 && window.__h.current() === 0, null, 'back on card 1');
    for (let i = 1; i < n; i++) {
      await h.click('#next');
      await h.waitFor(i => window.__h.shown() === i && document.getElementById('count').textContent.startsWith(`${i + 1} /`), i, `card ${i + 1}`);
    }
    h.check(await h.eval(() => document.getElementById('next').textContent) === 'Do wykresów ↓', 'the last card offers the charts');
    await h.shot('last-card');
    await h.click('#next');
    await h.waitFor(() => !document.getElementById('intro').hidden && window.__h.inView('#card-calendar')
      && !window.__h.inView('#intro') && !document.getElementById('replay').hidden, null,
      'the last card scrolls to the stats; the cards stay; the replay button shows');
    // Replayed from the LAST card: the story must start again at card 1, not halfway back.
    await h.click('#replay');
    await h.waitFor(() => window.__h.shown() === 0 && window.__h.current() === 0 && window.__h.inView('#intro')
      && document.getElementById('count').textContent.startsWith('1 /'), null, 'the replay goes back to card 1, on screen');
    if (h.device === 'desktop') {
      await h.page.keyboard.press('ArrowRight');
      await h.waitFor(() => window.__h.shown() === 1, null, 'ArrowRight moves to card 2');
      await h.page.keyboard.press('ArrowLeft');
      await h.waitFor(() => window.__h.shown() === 0, null, 'ArrowLeft moves back');
      await h.page.keyboard.press('Escape');
      await h.waitFor(() => window.__h.inView('#card-calendar') && !window.__h.inView('#intro'), null, 'Escape scrolls to the stats');
    }
  },
};
