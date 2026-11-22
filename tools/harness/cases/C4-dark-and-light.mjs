// WCAG relative luminance and contrast of two CSS colours, computed in the page.
const contrast = () => {
  const rgb = c => { const x = document.createElement('i'); x.style.color = c; document.body.appendChild(x);
    const m = getComputedStyle(x).color.match(/[\d.]+/g).map(Number); x.remove(); return m; };
  const lum = c => { const [r, g, b] = rgb(c).map(v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
  const v = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const pairs = [['--fg', '--bg'], ['--fg', '--card'], ['--muted', '--bg'], ['--muted', '--card'],
                 ['--accent', '--bg'], ['--accent', '--card'], ['--on-accent', '--accent']];
  return { bg: lum(getComputedStyle(document.body).backgroundColor),
           pairs: pairs.map(([a, b]) => [a, b, Math.round(ratio(v(a), v(b)) * 100) / 100]) };
};

export default {
  id: 'C4', title: 'Dark by default, light on the toggle; both themes keep text readable (WCAG AA) and redraw the charts',
  why: 'The Matrix palette is green on black; neon on black fails easily. Each token pair that carries text is measured.',
  tags: ['theme', 'smoke'],
  run: async h => {
    await h.open();
    await h.click('#skip');
    for (const theme of ['dark', 'light']) {
      if (theme === 'light') {
        await h.click('#theme');
        await h.waitFor(() => document.documentElement.dataset.theme === 'light', null, 'the toggle sets light');
      }
      const c = await h.eval(contrast);
      h.check(theme === 'dark' ? c.bg < 0.01 : c.bg > 0.8, `${theme}: the page background is ${theme}`, c.bg);
      for (const [a, b, r] of c.pairs) h.check(r >= 4.5, `${theme}: ${a} on ${b} has contrast ≥ 4.5`, r);
      const pts = await h.eval(() => ['ec-cal', 'ec-cost', 'ec-kinds', 'ec-sankey', 'ec-treemap', 'ec-subs'].map(id => window.__h.points(id).reduce((x, y) => x + y, 0)));
      h.check(pts.every(n => n > 0), `${theme}: every chart redrawn with data`, pts);
      await h.shot(theme);
    }
    h.check(await h.eval(() => localStorage.getItem('andvari.theme')) === 'light', 'the theme is remembered');
    await h.page.reload({ waitUntil: 'domcontentloaded' });
    await h.waitFor(() => window.__h.ready(), null, 'ready after reload', 30000);
    h.check(await h.eval(() => document.documentElement.dataset.theme) === 'light', 'light stays after a reload');
  },
};
