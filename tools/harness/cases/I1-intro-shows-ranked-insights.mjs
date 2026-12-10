export default {
  id: 'I1', title: 'The overview opens below the Now panel with ranked insights in API order',
  why: 'The overview starts at the first insight in the ranking from andvari/insights.py.',
  tags: ['intro', 'smoke'],
  run: async h => {
    const api = await h.api('/api/insights');
    await h.open();
    await h.waitFor(() => !document.getElementById('quota-events').hidden && document.querySelector('.quota-rank'),
      null, 'the Now panel is ready');
    const got = await h.eval(() => ({
      hidden: document.getElementById('intro').hidden,
      heads: [...document.querySelectorAll('#track .slide h3')].map(e => e.textContent),
      markers: document.querySelectorAll('#markers button').length,
      count: document.getElementById('count').textContent,
      kicker: document.querySelector('#track .slide .kicker').textContent,
      current: window.__h.current(),
    }));
    const n = api.insights.length;
    h.check(n >= 5 && n <= 7, 'the synthetic ledger gives 5 to 7 insights', n);
    h.check(api.insights.every((x, i) => i === 0 || api.insights[i - 1].score >= x.score), 'the API ranks by score, highest first',
      api.insights.map(x => x.score));
    h.check(!got.hidden, 'the intro is open');
    const top = await h.eval(() => ({ y: scrollY, intro: document.getElementById('intro').getBoundingClientRect().top,
      quota: document.getElementById('quota').getBoundingClientRect().bottom,
      cal: document.getElementById('card-calendar').getBoundingClientRect().top,
      intoBottom: document.getElementById('intro').getBoundingClientRect().bottom }));
    h.check(top.y === 0 && top.intro >= top.quota, 'the page opens at the top with the overview below the Now panel', top);
    h.check(top.cal >= top.intoBottom, 'the stats (the heatmap first) start below the cards', top);
    h.check(JSON.stringify(got.heads) === JSON.stringify(api.insights.map(x => x.headline)), 'one slide per insight, in API order', got.heads);
    h.check(got.markers === n, 'one progress marker per insight', got.markers);
    h.check(got.count === `1 / ${n}` && got.current === 0, 'the counter and the marker show the first card', got);
    h.check(got.kicker === `Ciekawostka 1 z ${n}`, 'the kicker numbers the card', got.kicker);
    await h.page.locator('#intro').scrollIntoViewIfNeeded();
    await h.waitFor(() => document.getElementById('replay').hidden, null, 'the replay button is hidden while the story is on screen');
    await h.shot('intro');
  },
};
