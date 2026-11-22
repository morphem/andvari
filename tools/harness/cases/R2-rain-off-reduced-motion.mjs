export default {
  id: 'R2', title: 'With prefers-reduced-motion the rain never starts',
  why: 'Motion that a person asked the system to stop must stay stopped.',
  tags: ['theme', 'rain', 'a11y'],
  reducedMotion: 'reduce',
  run: async h => {
    await h.open();
    h.check(!(await h.eval(() => document.getElementById('intro').hidden)), 'the intro is open');
    h.check(!(await h.eval(() => rain.running)), 'no rain under reduced motion');
    await h.click('#next');
    await h.waitFor(() => window.__h.shown() === 1, null, 'the cards still move (without smooth scrolling)');
    h.check(!(await h.eval(() => rain.running)), 'still no rain');
  },
};
