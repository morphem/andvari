export default {
  id: 'I3', title: 'A touch swipe moves the cards, and the marker and the counter follow',
  why: 'The owner reads the intro on his phone with his thumb. Clicks alone never prove a swipe works.',
  tags: ['intro', 'touch', 'smoke'],
  devices: ['phone'],
  run: async h => {
    const n = (await h.api('/api/insights')).insights.length;
    await h.open();
    await h.waitFor(() => document.querySelector('.quota-rank') && !document.getElementById('quota-events').hidden,
      null, 'the Now panel is ready');
    await h.page.locator('#track').scrollIntoViewIfNeeded();
    await h.swipe('#track', -300);
    await h.waitFor(() => window.__h.shown() === 1 && window.__h.current() === 1
      && document.getElementById('count').textContent.startsWith('2 /'), null, 'a left swipe shows card 2, marked and counted');
    await h.swipe('#track', -300);
    await h.waitFor(() => window.__h.shown() === 2 && window.__h.current() === 2, null, 'one swipe moves one card (scroll-snap-stop)');
    await h.shot('after-two-swipes');
    await h.swipe('#track', 300);
    await h.waitFor(() => window.__h.shown() === 1 && window.__h.current() === 1, null, 'a right swipe goes back');
    const done = await h.eval(() => [...document.querySelectorAll('#markers button')].map(b => b.classList.contains('done')));
    h.check(done[0] && !done[1] && !done[n - 1], 'the markers before the current card are done', done);
  },
};
