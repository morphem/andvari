export default {
  id: 'C12', title: 'Credit balance bar shows remaining USD, PLN, spent total, and expiry countdown',
  why: 'The owner tracks remaining Vertex AI free-trial credits independently of the selected chart period.',
  tags: ['credits', 'smoke'],
  run: async h => {
    const { credits } = await h.api('/api/credits');
    h.check(credits.length === 1 && credits[0].name === 'Google Cloud Free Trial', 'API returns the synthetic credit pool', credits);
    if (h.device === 'phone') await h.page.setViewportSize({ width: 360, height: 839 });
    await h.open();
    await h.waitFor(() => !document.getElementById('credits').hidden, null, 'the credits section is visible');
    const card = await h.eval(() => {
      const el = document.querySelector('#credit-cards .credit-card');
      const meter = el.querySelector('meter');
      return {
        heading: document.querySelector('#credits h2').textContent,
        name: el.querySelector('h3').textContent,
        expiry: el.querySelector('.credit-expiry').textContent,
        remaining: el.querySelector('.credit-remaining').textContent,
        pln: el.querySelector('.credit-pln')?.textContent || '',
        spent: el.querySelector('.credit-spent').textContent,
        meta: el.querySelector('.credit-meta').textContent,
        value: meter.value,
        max: meter.max,
        hiddenAttr: meter.getAttribute('aria-hidden'),
      };
    });
    const c = credits[0];
    h.check(card.heading === 'Kredyty' && card.name === c.name, 'section heading and pool name render', card);
    h.check(card.expiry.includes(`zostało ${c.days_left} dni`), 'expiry countdown shows days left', card.expiry);
    h.check(card.remaining.includes('USD') && card.pln.includes('zł'), 'remaining balance shows USD and PLN', card);
    h.check(card.spent.includes('wykorzystano') && card.spent.includes('300\u00a0USD'), 'spent text shows used vs total pool', card.spent);
    h.check(card.value === c.remaining_usd_micros && card.max === c.total_usd_micros && card.hiddenAttr === null,
      'meter reflects remaining credit out of the pool total', card);
    const overflow = await h.eval(() => window.__h.hscroll());
    h.check(overflow === 0, 'the credit card fits without horizontal scroll', overflow);
    await h.page.locator('#credits').scrollIntoViewIfNeeded();
    await h.shot('credit-balance');

    // Switching chart period must not change the cumulative credit balance.
    await h.click('#period button[data-v="30"]');
    await h.waitFor(() => window.__h.pressed('period') === '30' && state.data, null, '30-day period loaded');
    const afterPeriod = await h.eval(() => document.querySelector('#credit-cards meter').value);
    h.check(afterPeriod === c.remaining_usd_micros, 'credit balance stays cumulative across period changes', afterPeriod);

    // Expired credit dims the meter and labels the card as expired.
    await h.page.route('**/api/credits', route => route.fulfill({
      json: { today: '2027-02-19', credits: [{ ...c, days_left: 0, expired: true }] },
    }));
    let answer = h.page.waitForResponse(r => r.url().endsWith('/api/credits'));
    await h.page.reload({ waitUntil: 'domcontentloaded' });
    await answer;
    await h.waitFor(() => !document.getElementById('credits').hidden && document.querySelector('.credit-expiry')?.textContent.startsWith('wygasł '),
      null, 'expired credit state rendered');
    const exp = await h.eval(() => ({
      expiry: document.querySelector('.credit-expiry').textContent,
      hiddenAttr: document.querySelector('#credit-cards meter').getAttribute('aria-hidden'),
    }));
    h.check(exp.expiry.startsWith('wygasł ') && exp.hiddenAttr === 'true', 'expired credit shows expiry label and dims meter', exp);

    // Empty response hides the section.
    await h.page.unroute('**/api/credits');
    await h.page.route('**/api/credits', route => route.fulfill({ json: { today: '2026-11-25', credits: [] } }));
    answer = h.page.waitForResponse(r => r.url().endsWith('/api/credits'));
    await h.page.reload({ waitUntil: 'domcontentloaded' });
    await answer;
    await h.waitFor(() => window.__h.ready() && document.getElementById('status').textContent !== '',
      null, 'the page has processed the empty credits response');
    h.check(await h.eval(() => document.getElementById('credits').hidden), 'the credits section hides when empty');
  },
};
