const names = { claude: 'Claude', codex: 'Codex', go: 'OpenCode Go', gemini: 'Gemini', '3p': 'Google: modele partnerów' };
const warsaw = { timeZone: 'Europe/Warsaw' };
const clock = new Intl.DateTimeFormat('pl-PL', { ...warsaw, hour: '2-digit', minute: '2-digit' });
const date = new Intl.DateTimeFormat('pl-PL', { ...warsaw, day: '2-digit', month: '2-digit' });
const until = stamp => date.format(stamp) === date.format(Date.now()) ? clock.format(stamp)
  : `${date.format(stamp)} ${clock.format(stamp)}`;

export default {
  id: 'C13', title: 'The Now panel ranks pools, shows quota pace and resets, and keeps limits during an advisor failure',
  why: 'The owner needs the current recommendation and its reason before the insight story.',
  tags: ['quota', 'race', 'smoke'],
  expectedHttpError: { path: '/api/now', status: 503 },
  run: async h => {
    const [now, events, quota] = await Promise.all([
      h.api('/api/now'), h.api('/api/quota/events'), h.api('/api/quota'),
    ]);
    await h.open();
    await h.waitFor(() => document.querySelectorAll('.quota-rank').length && !document.getElementById('quota-events').hidden,
      null, 'ranked cards and recent resets');
    const actual = await h.eval(() => ({
      aboveIntro: document.getElementById('quota').getBoundingClientRect().bottom
        <= document.getElementById('intro').getBoundingClientRect().top,
      cards: [...document.querySelectorAll('.quota-card')].map(card => {
        const marker = card.querySelector('.quota-pace');
        const track = marker?.parentElement.getBoundingClientRect();
        return {
          title: card.querySelector('h3').textContent,
          reason: card.querySelector('.quota-reason').textContent,
          credits: card.querySelector('.quota-credits')?.textContent,
          pace: marker?.style.getPropertyValue('--pace'),
          pacePx: marker ? marker.getBoundingClientRect().left + 1 - track.left : null,
          width: track?.width,
          labels: [...card.querySelectorAll('.quota-label b')].map(el => el.textContent),
          reset: card.querySelector('.quota-reset').textContent,
          used: [...card.querySelectorAll('meter')].map(m => m.value),
        };
      }),
      resets: [...document.querySelectorAll('#quota-events li')].map(row => row.textContent),
    }));
    h.check(actual.aboveIntro, 'the panel is above the insight story');
    h.check(actual.cards.map(c => c.title).join('|') === now.ranking.map((r, i) => `${i + 1}. ${names[r.pool]}`).join('|'),
      'card names and rank numbers follow the API', actual.cards);
    const cards = Object.fromEntries(now.ranking.map((r, i) => [r.pool, actual.cards[i]]));
    const reasons = Object.fromEntries(now.ranking.map(r => [r.reason_code, r]));
    h.check(cards.claude?.reason === `zablokowane do ${until(Date.parse(reasons.reset_worth_it.params.blocked_until))}`,
      'Claude shows the blocked reason in Warsaw time', cards.claude);
    h.check(cards.codex?.reason === '1 reset w zapasie' && cards.codex.credits === '1 reset',
      'Codex has a reason and a badge for one reset credit', cards.codex);
    const blockedUntil = Date.parse(reasons.blocked_5h.params.blocked_until);
    h.check(cards['3p']?.reason === `zablokowane do ${until(blockedUntil)}`,
      'the partner pool has a blocked reason in Warsaw time', cards['3p']);
    const peak = reasons.peak_multiplier.params.peak_models[0];
    h.check(cards.go?.reason === `${peak.name} ×${peak.factor} do ${until(Date.parse(peak.until))}`
      && cards.go.labels.join(',') === '5 h,7 dni,miesiąc',
      'OpenCode Go has the active multiplier and all three windows', cards.go);
    h.check(cards.gemini?.reason.startsWith('dane sprzed 3 h'), 'Gemini shows the stale observation age', cards.gemini);
    for (const pool of now.pools) {
      const card = cards[pool.pool];
      h.check(card?.used.join(',') === pool.windows.map(w => w.used_pct).join(','),
        `the ${pool.pool} meters show the API values`, card);
      if (pool.elapsed_pct != null) {
        h.check(Math.abs(parseFloat(card.pace) - pool.elapsed_pct) < 0.02
          && Math.abs(card.pacePx - card.width * pool.elapsed_pct / 100) <= 2,
          `the ${pool.pool} weekly marker is at the elapsed percentage`, card);
      }
    }
    h.check(cards['3p']?.reset.startsWith('reset za ') && cards['3p'].reset.endsWith(clock.format(blockedUntil)),
      'a future reset shows a countdown and Warsaw time', cards['3p']);
    const manual = Date.parse(events.resets.find(r => r.kind === 'manual').detected_at);
    const cutoff = Date.now() - 7 * 86400000;
    h.check(events.resets.some(r => r.kind === 'natural' && Date.parse(r.detected_at) >= cutoff),
      'the API also holds a recent natural reset');
    h.check(actual.resets.join('|') === `Claude · tydzień · reset ręczny · ${date.format(manual)} ${clock.format(manual)}`
      && await h.eval(() => document.querySelector('#quota-events h3').textContent) === 'Ręczne resety z ostatnich 7 dni',
      'only manual resets from the last seven days are shown, in Warsaw time', actual.resets);
    await h.shot('now-panel');
    await h.page.locator('#quota-events').scrollIntoViewIfNeeded();
    await h.shot('recent-resets');

    // Hold both answers to the first visibility refresh. Deliver the next refresh first.
    let release;
    const held = new Promise(resolve => { release = resolve; });
    const holdFirst = async (path, old, newer) => {
      let first = true;
      let started;
      const pending = new Promise(resolve => { started = resolve; });
      await h.page.route(`**${path}`, async route => {
        if (!first) return route.fulfill(newer);
        first = false;
        started();
        await held;
        await route.fulfill({ json: old });
      });
      return { pending };
    };
    const oldNow = await holdFirst('/api/now', now, { status: 503 });
    const oldEvents = await holdFirst('/api/quota/events', events, { json: { resets: [] } });
    const refresh = () => h.eval(() => document.dispatchEvent(new Event('visibilitychange')));
    try {
      await refresh();
      await Promise.all([oldNow.pending, oldEvents.pending]);
      await refresh();
      const providers = new Set(quota.windows.map(w => w.provider)).size;
      await h.waitFor(n => document.querySelectorAll('.quota-card').length === n
        && !document.querySelector('.quota-rank') && document.getElementById('quota-events').hidden,
      providers, 'the newer refresh shows fallback limits and hides the empty reset list');
      const late = ['/api/now', '/api/quota/events'].map(path =>
        h.page.waitForResponse(r => r.url().endsWith(path) && r.ok()));
      release();
      await Promise.all(late.map(async response => (await response).finished()));
      await h.eval(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      h.check(await h.eval(() => !document.querySelector('.quota-rank') && document.getElementById('quota-events').hidden),
        'late answers do not restore an older ranking or reset list');
      h.check(await h.eval(() => [...document.querySelectorAll('.quota-card meter')].map(m => m.value).join(','))
        === quota.windows.map(w => w.used_pct).join(','), 'fallback keeps all the quota meters');
      await h.page.evaluate(() => window.scrollTo(0, 0));
      await h.shot('quota-fallback');
    } finally {
      release();
    }
  },
};
