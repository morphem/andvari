export default {
  id: 'C15', title: 'Year in Review tab shows the English one-slider infographic, toggles modes and fits the viewport',
  why: 'The Year in Review tab is a separate view with its own API (/api/review), SVG charts, subscription ROI cards and mode switches.',
  tags: ['review', 'smoke'],
  run: async h => {
    await h.open();
    await h.click('#view-tabs button[data-view="review"]');
    await h.waitFor(() => !document.getElementById('review-view').hidden && !!document.querySelector('#review-view .rv-hero'), null, 'review hero renders');
    h.check(await h.eval(() => document.getElementById('dashboard-view').hidden), 'dashboard view hides when review is open');
    h.check(await h.eval(() => document.querySelectorAll('#review-view .rv-kpi').length === 5), 'five KPI cards render');
    h.check(await h.eval(() => document.querySelectorAll('#review-view svg').length >= 3), 'monthly, calendar and weekly SVGs render');
    h.check(await h.eval(() => document.querySelectorAll('#review-view .rv-sub-card').length >= 1), 'subscription ROI cards render');
    h.check(await h.eval(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), 'no horizontal overflow in review view');

    // Toggle Token Volume mode
    await h.click('#rv-chart-mode button[data-v="volume"]');
    await h.waitFor(() => document.querySelector('#rv-chart-mode button[data-v="volume"]').getAttribute('aria-pressed') === 'true', null, 'volume mode pressed');

    // Toggle Heatmap: Steps mode
    await h.click('#rv-heat-mode button[data-v="steps"]');
    await h.waitFor(() => document.querySelector('#rv-heat-mode button[data-v="steps"]').getAttribute('aria-pressed') === 'true', null, 'steps heatmap pressed');

    // Trace a model
    const firstModel = await h.eval(() => document.querySelector('#review-view .rv-leg-btn')?.dataset.model || '');
    h.check(Boolean(firstModel), 'model legend has a model to trace', firstModel);
    await h.click(`#review-view .rv-leg-btn[data-model="${firstModel}"]`);
    await h.waitFor(m => document.querySelector(`#review-view .rv-leg-btn[data-model="${m}"]`)?.getAttribute('aria-pressed') === 'true', firstModel, 'model trace active');
    await h.shot('review');

    // Return to dashboard
    await h.click('#view-tabs button[data-view="dashboard"]');
    await h.waitFor(() => !document.getElementById('dashboard-view').hidden, null, 'dashboard returns');
  },
};
