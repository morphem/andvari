export default {
  id: 'C8', title: 'A slow answer for an old period does not overwrite the period chosen after it',
  why: 'On a phone the owner taps 30 and then "Wszystko" before the first answer comes. The screen must end on "Wszystko".',
  tags: ['charts', 'race', 'smoke'],
  run: async h => {
    const all = await h.api('/api/usage?days=all');
    await h.open();
    await h.click('#skip');
    // Hold the 30-day answer until the "all" answer is on screen.
    let release;
    const held = new Promise(r => { release = r; });
    await h.page.route('**/api/usage?days=30', async route => { await held; await route.fallback(); });
    await h.click('#period button[data-v="30"]');
    await h.click('#period button[data-v="all"]');
    await h.waitFor(s => state.data.start === s, all.start, 'the "all" answer is drawn');
    release();
    // The held answer arrives now; wait until the page has had it.
    await h.page.waitForResponse(r => r.url().includes('days=30'), { timeout: 15000 }).catch(() => {});
    await h.page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
    const got = await h.eval(() => ({ start: state.data.start, pressed: window.__h.pressed('period'),
      axis: E['ec-cost'].getOption().xAxis[0].data.length }));
    h.check(got.pressed === 'all', 'the "Wszystko" button stays pressed', got.pressed);
    h.check(got.start === all.start, 'the charts still show all history, not the late 30 days', JSON.stringify(got));
  },
};
