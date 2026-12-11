const warsaw = { timeZone: 'Europe/Warsaw' };
const date = new Intl.DateTimeFormat('pl-PL', { ...warsaw, day: '2-digit', month: '2-digit' });
const time = new Intl.DateTimeFormat('pl-PL', { ...warsaw, hour: '2-digit', minute: '2-digit' });
const stamp = text => `${date.format(Date.parse(text))} ${time.format(Date.parse(text))}`;

export default {
  id: 'C14',
  title: 'The Now panel shows grant expiry, advice, and the value of a reset',
  why: 'Codex restarts its weekly window. Claude restores quota until its fixed reset.',
  tags: ['quota', 'smoke'],
  run: async h => {
    if (h.device === 'phone') await h.page.setViewportSize({ width: 360, height: 839 });
    const response = h.page.waitForResponse(r => r.url().endsWith('/api/now') && r.ok());
    await h.open();
    const { pools } = await (await response).json();
    await h.waitFor(() => document.querySelectorAll('.quota-grants li').length === 2,
      null, 'one grant on each of the Codex and Claude cards');

    const codex = pools.find(p => p.pool === 'codex');
    const codexCard = h.page.locator('.quota-card').filter({ has: h.page.getByRole('heading', { name: /Codex$/ }) });
    const [codexGrant] = codex.reset_grants;
    const codexLine = await codexCard.locator('.quota-grants li').innerText();
    h.check(codexLine.includes('Pełny reset (tydzień + 5 h)')
      && codexLine.includes(`ważny do ${stamp(codexGrant.expires_at)}`)
      && codexLine.includes(`zostało ${codexGrant.days_left} dni`)
      && codexLine.includes('co najmniej 48 h'), 'Codex shows the exact expiry and advice', codexLine);
    const restart = codex.reset_value;
    h.check(await codexCard.locator('.quota-reset-value').innerText()
      === `Reset teraz oszczędzi ${Math.round(restart.saves_hours)} h czekania. Planowy reset przesunie się z ${stamp(restart.next_reset_before)} na ${stamp(restart.next_reset_after)}.`,
    'Codex shows the hours saved and both weekly reset times');
    await codexCard.evaluate(card => card.scrollIntoView({ block: 'center', behavior: 'instant' }));
    await h.shot('codex-reset-grant');

    const claude = pools.find(p => p.pool === 'claude');
    const claudeCard = h.page.locator('.quota-card').filter({ has: h.page.getByRole('heading', { name: /Claude$/ }) });
    const [claudeGrant] = claude.reset_grants;
    const claudeLine = await claudeCard.locator('.quota-grants li').innerText();
    h.check(claudeLine.includes('Reset tygodniowy')
      && claudeLine.includes(`ważny do ${date.format(Date.parse(claudeGrant.expires_at))} (początek dnia)`)
      && claudeLine.includes(`zostało ${claudeGrant.days_left} dni`)
      && claudeGrant.source === 'manual', 'Claude shows the manual grant with a date-only cutoff', claudeLine);
    const keep = claude.reset_value;
    h.check(await claudeCard.locator('.quota-reset-value').innerText()
      === `Reset teraz odda ${keep.regains_pct} % do ${stamp(keep.usable_until)}.`,
    'Claude shows the restored percentage and fixed reset time');
    h.check(await h.eval(() => window.__h.hscroll()) === 0, 'grant lines fit the viewport');
    await claudeCard.evaluate(card => card.scrollIntoView({ block: 'center', behavior: 'instant' }));
    await h.shot('claude-reset-grant');
  },
};
