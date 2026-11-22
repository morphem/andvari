export default {
  id: 'I6', title: '"Pomiń" closes the intro, today is remembered, and "▶ Przegląd" plays it again',
  why: 'The intro shows once a day. A page that forgets it was seen nags; one that never shows it again hides the story.',
  tags: ['intro', 'smoke'],
  run: async h => {
    const { today } = await h.api('/api/insights');
    await h.open();
    h.check(await h.eval(() => localStorage.getItem('andvari.introSeen')) === today, 'opening the intro marks today as seen', today);
    await h.click('#next');
    await h.waitFor(() => window.__h.shown() === 1, null, 'card 2');
    await h.click('#skip');
    await h.waitFor(() => document.getElementById('intro').hidden && !document.getElementById('replay').hidden, null, 'Pomiń closes; the replay shows');
    await h.waitFor(() => window.__h.inView('#card-calendar'), null, 'the page moves to the charts');
    await h.page.reload({ waitUntil: 'domcontentloaded' });
    await h.waitFor(() => window.__h.ready(), null, 'the page is ready again', 30000);
    const after = await h.eval(() => ({ intro: document.getElementById('intro').hidden, replay: document.getElementById('replay').hidden }));
    h.check(after.intro && !after.replay, 'seen today: the intro stays closed after a reload, the replay is offered', after);
    await h.shot('seen-today');
    await h.click('#replay');
    await h.waitFor(() => !document.getElementById('intro').hidden && window.__h.shown() === 0 && window.__h.current() === 0
      && window.__h.inView('#intro'), null, 'the replay opens the intro at card 1, on screen');
    h.check(await h.eval(() => document.getElementById('replay').hidden), 'the replay button hides while the intro is open');
  },
};
