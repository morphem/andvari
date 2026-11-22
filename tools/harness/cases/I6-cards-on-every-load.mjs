export default {
  id: 'I6', title: 'The overview cards show on every load, also after "Pomiń" and a reload; nothing is remembered',
  why: 'Owner, 2026-11-22: the overview must start on its own every time. Until 0.6.0 a "seen today" flag hid it after the first visit.',
  tags: ['intro', 'smoke'],
  // An old browser still holds the 0.5 "seen today" key: it must not hide anything.
  storage: { 'andvari.introSeen': new Date().toISOString().slice(0, 10) },
  run: async h => {
    const atTop = () => h.waitFor(() => !document.getElementById('intro').hidden && window.__h.shown() === 0
      && window.__h.current() === 0 && scrollY === 0 && window.__h.inView('#intro')
      && document.getElementById('replay').hidden, null, 'the cards are open at the top, card 1, no replay button');
    await h.open();
    await atTop();
    await h.click('#next');
    await h.waitFor(() => window.__h.shown() === 1, null, 'card 2');
    await h.click('#skip');
    await h.waitFor(() => window.__h.inView('#card-calendar') && !window.__h.inView('#intro'), null, '"Pomiń" scrolls to the stats');
    h.check(!(await h.eval(() => document.getElementById('intro').hidden)), '"Pomiń" does not hide the cards');
    await h.waitFor(() => !document.getElementById('replay').hidden, null, 'off screen, "▶ Przegląd" offers the way back');
    await h.shot('stats');
    await h.page.reload({ waitUntil: 'domcontentloaded' });
    await h.waitFor(() => window.__h.ready(), null, 'the page is ready again', 30000);
    await atTop();
    await h.shot('after-reload');
    await h.click('#skip');
    await h.waitFor(() => !window.__h.inView('#intro') && !document.getElementById('replay').hidden, null, 'at the stats again');
    await h.click('#replay');
    await h.waitFor(() => window.__h.inView('#intro') && window.__h.shown() === 0 && window.__h.current() === 0,
      null, '"▶ Przegląd" goes back to card 1, on screen');
  },
};
