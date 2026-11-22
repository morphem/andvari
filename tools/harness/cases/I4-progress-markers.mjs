export default {
  id: 'I4', title: 'A progress marker jumps to its card; the earlier markers show as done',
  why: 'The markers are the progress bar and a shortcut; both meanings must hold.',
  tags: ['intro'],
  run: async h => {
    const n = (await h.api('/api/insights')).insights.length;
    await h.open();
    const k = n - 2;
    await h.click(`#markers button:nth-child(${k + 1})`);
    await h.waitFor(k => window.__h.shown() === k && window.__h.current() === k
      && document.getElementById('count').textContent.startsWith(`${k + 1} /`), k, `marker ${k + 1} shows card ${k + 1}`);
    const m = await h.eval(() => [...document.querySelectorAll('#markers button')].map(b => [b.classList.contains('done'), b.getAttribute('aria-current')]));
    h.check(m.every(([done], i) => done === i < k), 'exactly the markers before it are done', m);
    h.check(m.filter(([, cur]) => cur === 'true').length === 1, 'one marker is current', m);
    await h.click('#markers button:nth-child(1)');
    await h.waitFor(() => window.__h.shown() === 0 && window.__h.current() === 0 && document.getElementById('prev').disabled,
      null, 'marker 1 goes back to the start; the back button is off again');
  },
};
