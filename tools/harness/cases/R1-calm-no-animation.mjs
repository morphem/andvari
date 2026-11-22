export default {
  id: 'R1', title: 'Calm page: no decoration canvas, and no animation frames once the page has drawn',
  why: 'Owner, 2026-11-22: the 0.5 Matrix look (glow, digital rain) was too loud. A quiet page also costs no battery.',
  tags: ['theme', 'smoke'],
  run: async h => {
    // Count animation frames the page asks for.
    await h.page.addInitScript(() => {
      window.__raf = 0;
      const raf = window.requestAnimationFrame.bind(window);
      window.requestAnimationFrame = cb => { window.__raf++; return raf(cb); };
    });
    await h.open();
    const canvases = await h.eval(() => [...document.querySelectorAll('canvas')].filter(c => !c.closest('.ec')).length);
    h.check(canvases === 0, 'every canvas belongs to a chart', canvases);
    h.check(await h.eval(() => !document.getElementById('rain')), 'no digital rain element');
    const glow = await h.eval(() => [...document.querySelectorAll('h1 span, .kpi .value, .fig .big')]
      .map(e => getComputedStyle(e).textShadow).filter(v => v !== 'none'));
    h.check(glow.length === 0, 'no text glow', glow);
    // The charts animate in; after that the frame count must stop growing.
    // Polled on a timer, not on animation frames, so the poll does not count itself.
    await h.page.waitForFunction(() => {
      const now = window.__raf;
      if (window.__rafLast === now && performance.now() - window.__rafAt > 1000) return true;
      if (window.__rafLast !== now) { window.__rafLast = now; window.__rafAt = performance.now(); }
      return false;
    }, null, { polling: 200, timeout: 30000 * h.stretch });
    h.check(true, 'no animation frame for a whole second once the page has drawn');
  },
};
