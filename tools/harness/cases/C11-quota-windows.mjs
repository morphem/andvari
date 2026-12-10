export default {
  id: 'C11', title: 'Quota windows show used and remaining quota, with expired observations marked stale',
  why: 'After a reset the last observation cannot tell the owner how much quota is available.',
  tags: ['quota', 'smoke'],
  expectedHttpError: { path: '/api/now', status: 503 },
  run: async h => {
    const { windows } = await h.api('/api/quota');
    await h.page.route('**/api/now', route => route.fulfill({ status: 503 }));
    await h.page.route('**/api/quota/events', route => route.fulfill({ json: { resets: [] } }));
    if (h.device === 'phone') await h.page.setViewportSize({ width: 360, height: 839 });
    await h.open();
    await h.waitFor(() => document.querySelector('.quota-card'), null, 'the fallback cards are visible');
    const cards = await h.eval(() => [...document.querySelectorAll('.quota-card')].map(card => ({
      provider: card.querySelector('h3').textContent,
      plan: card.querySelector('.quota-heading .muted').textContent,
      top: card.getBoundingClientRect().top,
      age: card.querySelector('time').textContent,
      rows: [...card.querySelectorAll('.quota-window')].map(row => ({
        window: row.querySelector('b').textContent,
        pool: row.querySelector('.quota-pool')?.textContent,
        remaining: row.querySelector('.quota-remaining').hidden ? null : row.querySelector('.quota-remaining').textContent,
        reset: row.querySelector('.quota-reset').textContent,
        used: row.querySelector('meter').value,
        max: row.querySelector('meter').max,
        stale: row.querySelector('meter').getAttribute('aria-hidden') === 'true',
      })),
    })));
    h.check(await h.eval(() => document.querySelector('#quota h2').textContent) === 'Teraz', 'the panel has a heading');
    h.check(cards.map(c => c.provider).join(',') === 'Anthropic,OpenAI,Google,OpenCode Go',
      'one fallback card per provider, in order', cards);
    const [claude, codex, google, go] = cards;
    h.check(claude.plan === 'Claude Pro' && claude.rows.map(r => r.window).join(',') === '5 h,7 dni',
      'Claude Pro shows both window lengths', claude);
    h.check(claude.rows[0].used === 9 && claude.rows[0].max === 100 && claude.rows[0].remaining === 'zostało 91%',
      'the meter shows used quota and the text shows remaining quota', claude.rows[0]);
    h.check(claude.rows.every(r => r.reset.startsWith('reset za ') && !r.pool) && /^odczyt \d+ min temu$/.test(claude.age),
      'active windows show a reset countdown and a card age, with no single-pool label', claude);
    h.check(codex.rows[0].stale && codex.rows[0].remaining === null
      && codex.rows[0].reset === 'po resecie · brak nowego odczytu' && !codex.rows[1].stale,
      'a past reset dims the old bar and does not invent new quota', codex.rows);
    h.check(google.rows[0].pool === '· Google: modele partnerów' && google.rows[0].reset.startsWith('reset za ')
      && google.rows[1].pool === '· Gemini' && google.rows[1].remaining === 'zostało 99,9%',
      'active partner and Gemini pools have separate labels and preserve small percentages', google.rows);
    h.check(go.rows.map(r => r.window).join(',') === '5 h,7 dni,miesiąc',
      'OpenCode Go keeps its billing-month meter in fallback', go.rows);
    h.check(cards.flatMap(c => c.rows.map(r => r.used)).join(',') === windows.map(w => w.used_pct).join(','),
      'the meters match the API values');
    const layout = await h.eval(() => ({ width: innerWidth, overflow: window.__h.hscroll() }));
    h.check(layout.overflow === 0 && (h.device === 'phone'
      ? layout.width === 360 && claude.top < codex.top && codex.top < google.top && google.top < go.top
      : claude.top === codex.top && codex.top === google.top && google.top === go.top),
      'the cards fit at 360px and align on desktop', { layout, cards });
    await h.page.locator('#quota').scrollIntoViewIfNeeded();
    await h.shot('quota-windows');

    await h.page.route('**/api/quota', route => route.fulfill({ json: { windows: [], now: new Date().toISOString() } }));
    const answer = h.page.waitForResponse(r => r.url().endsWith('/api/quota'));
    await h.page.reload({ waitUntil: 'domcontentloaded' });
    await (await answer).finished();
    await h.waitFor(() => window.__h.ready() && document.getElementById('status').textContent !== '',
      null, 'the page has processed the empty quota response');
    h.check(await h.eval(() => document.getElementById('quota').hidden), 'the panel stays hidden with no windows or resets');
  },
};
