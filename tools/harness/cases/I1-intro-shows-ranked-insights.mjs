export default {
  id: 'I1', title: 'The overview cards open at the top with the ranked insights, in API order; the heatmap is below',
  why: 'The intro is the first thing the owner sees; its order is the ranking in andvari/insights.py.',
  tags: ['intro', 'smoke'],
  run: async h => {
    const api = await h.api('/api/insights');
    await h.open();
    const got = await h.eval(() => ({
      hidden: document.getElementById('intro').hidden,
      heads: [...document.querySelectorAll('#track .slide h3')].map(e => e.textContent),
      markers: document.querySelectorAll('#markers button').length,
      count: document.getElementById('count').textContent,
      kicker: document.querySelector('#track .slide .kicker').textContent,
      current: window.__h.current(), replay: document.getElementById('replay').hidden,
    }));
    const n = api.insights.length;
    h.check(n >= 5 && n <= 7, 'the synthetic ledger gives 5 to 7 insights', n);
    h.check(api.insights.every((x, i) => i === 0 || api.insights[i - 1].score >= x.score), 'the API ranks by score, highest first',
      api.insights.map(x => x.score));
    h.check(!got.hidden, 'the intro is open');
    h.check(got.replay, 'the replay button is hidden while the cards are on screen');
    const top = await h.eval(() => ({ y: scrollY, intro: document.getElementById('intro').getBoundingClientRect().top,
      cal: document.getElementById('card-calendar').getBoundingClientRect().top,
      intoBottom: document.getElementById('intro').getBoundingClientRect().bottom }));
    h.check(top.y === 0 && top.intro < 200, 'the cards are at the top of the page', top);
    h.check(top.cal >= top.intoBottom, 'the stats (the heatmap first) start below the cards', top);
    h.check(JSON.stringify(got.heads) === JSON.stringify(api.insights.map(x => x.headline)), 'one slide per insight, in API order', got.heads);
    h.check(got.markers === n, 'one progress marker per insight', got.markers);
    h.check(got.count === `1 / ${n}` && got.current === 0, 'the counter and the marker show the first card', got);
    h.check(got.kicker === `Ciekawostka 1 z ${n}`, 'the kicker numbers the card', got.kicker);
    await h.shot('intro');
  },
};
