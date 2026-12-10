#!/usr/bin/env node
/* Andvari's browser harness: the real page in Chromium against the REAL FastAPI app on a synthetic
 * ledger (server/fixture.py), never the owner's database. Shaped like Huginn's (tools/harness there).
 * See README.md here and docs/frontend-test-cases.md.
 *
 *   node harness.mjs                 every case on every device profile it names
 *   node harness.mjs I5 C*           some cases (an exact id, or a prefix with *)
 *   node harness.mjs tag:smoke       by tag (CI runs this one on every push)
 *   node harness.mjs --failed        only what failed in the previous run
 *   node harness.mjs --list          every case with its tags and devices
 *   node harness.mjs --serve         one server left running, to poke at by hand
 *
 * Options: --device phone|desktop · --workers N · --timeout S (per case, 90) · --headed
 *          --slow N (every page's CPU throttled N×) · --latency MS (every /api/ answer MS late)
 *
 * Each run writes out/runs/<stamp>/ (results.json, summary.md, server logs, a folder per case with
 * its screenshots, zz_failure.png when it failed). out/latest points at the newest run.
 */
import { chromium, devices } from 'playwright';
import { cpus } from 'os';
import { existsSync, mkdirSync, readdirSync, readFileSync, rmSync, symlinkSync, unlinkSync, writeFileSync } from 'fs';
import { dirname, join } from 'path';
import { fileURLToPath, pathToFileURL } from 'url';
import { sleep, startServer, stopServer, useDataset } from './lib/servers.mjs';
import { closeTheBox } from './lib/browser.mjs';
import { helpers, probes } from './lib/helpers.mjs';

const DIR = dirname(fileURLToPath(import.meta.url));
const REPO = join(DIR, '..', '..');

// Device profiles. The phone is the owner's: a Pixel 7/8-class Android in Chrome (viewport, DPR,
// touch, mobile user agent from Playwright's own descriptor). The desktop is a plain laptop window.
const DEVICES = {
  phone: { ...devices['Pixel 7'] },
  desktop: { viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1, isMobile: false, hasTouch: false },
};

// --- arguments ------------------------------------------------------------------------------------
const argv = process.argv.slice(2);
const opt = (name, dflt) => { const i = argv.indexOf(name); return i >= 0 ? argv[i + 1] : dflt; };
const flag = name => argv.includes(name);
const valued = new Set(['--workers', '--timeout', '--port', '--slow', '--latency', '--device']);
const selectors = argv.filter((a, i) => !a.startsWith('--') && !valued.has(argv[i - 1]));
const TIMEOUT_S = parseInt(opt('--timeout', '90'), 10);
const SLOW = Math.max(1, parseFloat(opt('--slow', '1')) || 1);
const LATENCY = Math.max(0, parseInt(opt('--latency', '0'), 10) || 0);
// Upper bounds (a case's time limit, a waitFor) stretch with an emulated slow run; fixed pauses do not.
const STRETCH = SLOW * (1 + LATENCY / 1000);
const ONLY_DEVICE = opt('--device', null);
if (ONLY_DEVICE && !DEVICES[ONLY_DEVICE]) { console.error(`--device: one of ${Object.keys(DEVICES).join(', ')}`); process.exit(2); }

// --- cases ----------------------------------------------------------------------------------------
async function loadCases() {
  const all = [], seen = new Map(), problems = [];
  for (const f of readdirSync(join(DIR, 'cases')).filter(f => f.endsWith('.mjs')).sort()) {
    const c = (await import(pathToFileURL(join(DIR, 'cases', f)).href)).default;
    if (!c || !c.id || !c.title || typeof c.run !== 'function') { problems.push(`${f}: a case needs id, title and run`); continue; }
    if (seen.has(c.id)) problems.push(`${f}: duplicate id ${c.id} (also in ${seen.get(c.id)})`);
    seen.set(c.id, f);
    c.file = f;
    c.devices ||= ['phone', 'desktop'];
    for (const d of c.devices) if (!DEVICES[d]) problems.push(`${c.id}: unknown device ${d}`);
    all.push(c);
  }
  if (problems.length) { console.error('Case definitions are invalid:\n  ' + problems.join('\n  ')); process.exit(2); }
  return all.sort((a, b) => a.id.localeCompare(b.id, 'en', { numeric: true }));
}

// A run is one case on one device: "I5@phone".
function select(all) {
  const runs = all.flatMap(c => c.devices.filter(d => !ONLY_DEVICE || d === ONLY_DEVICE).map(d => ({ c, device: d, key: `${c.id}@${d}` })));
  if (flag('--failed')) {
    const prev = join(DIR, 'out', 'latest', 'results.json');
    if (!existsSync(prev)) { console.error('--failed: there is no previous run'); process.exit(2); }
    const keys = new Set(JSON.parse(readFileSync(prev, 'utf8')).cases.filter(r => r.failed.length).map(r => r.key));
    if (!keys.size) { console.log('The previous run had no failures.'); process.exit(0); }
    return runs.filter(r => keys.has(r.key));
  }
  if (!selectors.length) return runs;
  return runs.filter(({ c }) => selectors.some(s =>
    s.startsWith('tag:') ? (c.tags || []).includes(s.slice(4))
      : s.endsWith('*') ? c.id.startsWith(s.slice(0, -1)) : c.id === s));
}

// --- one case on one device -----------------------------------------------------------------------
async function runCase(browser, server, { c, device, key }, runDir) {
  const ctx = { dir: join(runDir, 'cases', key), n: 1, shots: [], asserts: [] };
  const dataset = c.dataset || 'synthetic';
  await useDataset(server.base, dataset);
  const context = await browser.newContext({
    ...DEVICES[device], locale: 'pl-PL', timezoneId: 'Europe/Warsaw',
    colorScheme: c.colorScheme || 'dark', reducedMotion: c.reducedMotion || 'no-preference',
  });
  const blocked = [];
  await closeTheBox(context, { base: server.base, dir: DIR, blocked, latency: LATENCY });
  await context.addInitScript(probes);
  if (c.storage) {
    // Seeded once per tab, so a reload inside the case sees what the page itself stored.
    await context.addInitScript(s => {
      if (sessionStorage.getItem('__seeded')) return;
      for (const [k, v] of Object.entries(s)) localStorage.setItem(k, v);
      sessionStorage.setItem('__seeded', '1');
    }, c.storage);
  }
  // Requests in flight: the case ends only when the page is quiet, so a late error is still seen.
  const inflight = new Set();
  context.on('request', r => inflight.add(r));
  context.on('requestfinished', r => inflight.delete(r));
  context.on('requestfailed', r => inflight.delete(r));
  if (SLOW > 1) {
    context.on('page', async p => {
      try { await (await context.newCDPSession(p)).send('Emulation.setCPUThrottlingRate', { rate: SLOW }); }
      catch { /* a page that closed at once */ }
    });
  }
  const page = await context.newPage();
  if (SLOW > 1) await (await context.newCDPSession(page)).send('Emulation.setCPUThrottlingRate', { rate: SLOW }).catch(() => {});
  const errors = [], httpErrors = [];
  const expectedHttpError = (url, status) => c.expectedHttpError
    && url === server.base + c.expectedHttpError.path && status === c.expectedHttpError.status;
  page.on('pageerror', e => errors.push('pageerror: ' + String(e).slice(0, 200)));
  page.on('console', m => {
    if (m.type() !== 'error') return;
    const status = /^Failed to load resource: the server responded with a status of (\d+)/.exec(m.text());
    if (!status || !expectedHttpError(m.location().url, Number(status[1]))) errors.push('console: ' + m.text().slice(0, 200));
  });
  page.on('response', r => {
    if (r.status() >= 400 && r.url().startsWith(server.base) && !expectedHttpError(r.url(), r.status())) {
      httpErrors.push(`${r.status()} ${r.url()}`);
    }
  });
  const fx = server.health.datasets[dataset];
  const t0 = Date.now();
  try {
    const limit = Math.round((c.timeout || TIMEOUT_S) * STRETCH);
    let timer;
    await Promise.race([
      c.run(helpers({ page, ctx, base: server.base, fx, device, stretch: STRETCH })),
      new Promise((_, rej) => { timer = setTimeout(() => rej(new Error(`case timed out after ${limit} s`)), limit * 1000); }),
    ]).finally(() => clearTimeout(timer));
    const q0 = Date.now();
    while (inflight.size && Date.now() - q0 < 10000 * STRETCH) await sleep(50);
  } catch (e) {
    if (/Target page, context or browser has been closed|Browser closed|crashed/i.test(String(e))) throw e;
    ctx.asserts.push({ desc: 'the case ran to its end', ok: false, val: String(e).split('\n')[0].slice(0, 300) });
  }
  if (errors.length) ctx.asserts.push({ desc: 'no page errors and no console errors', ok: false, val: errors.join(' | ') });
  if (httpErrors.length && !c.allowHttpErrors) ctx.asserts.push({ desc: 'every request to the app answered < 400', ok: false, val: httpErrors.join(' | ') });
  if (blocked.length) ctx.asserts.push({ desc: 'the page reached for nothing outside the box', ok: false, val: blocked.slice(0, 3).join(' | ') });
  const failed = ctx.asserts.filter(a => !a.ok);
  if (failed.length) {
    // What the page looked like when it went wrong: the first thing anyone debugging asks for.
    try {
      mkdirSync(ctx.dir, { recursive: true });
      const f = join(ctx.dir, 'zz_failure.png');
      await page.screenshot({ path: f, fullPage: true, timeout: 10000 });
      ctx.shots.push(f);
    } catch { /* the page is gone */ }
  }
  await context.close().catch(() => {});
  return { key, id: c.id, device, title: c.title, file: c.file, ms: Date.now() - t0,
           passed: ctx.asserts.length - failed.length, failed, shots: ctx.shots };
}

// --- --serve --------------------------------------------------------------------------------------
async function serveOnly() {
  const port = parseInt(opt('--port', '8811'), 10);
  const workdir = join(DIR, 'out', 'serve');
  mkdirSync(workdir, { recursive: true });
  const s = await startServer({ repo: REPO, port, workdir, log: join(DIR, 'out', 'serve.log') });
  console.log(`Andvari (harness) on ${s.base}: the real app on a synthetic ledger.
  datasets: ${Object.entries(s.health.datasets).map(([n, d]) => `${n} (${d.rows} rows)`).join(', ')}
  switch:   curl -X POST ${s.base}/__harness/dataset -H 'Content-Type: application/json' -d '{"name":"empty"}'
  log:      tools/harness/out/serve.log
Ctrl-C to stop.`);
  const stop = () => { stopServer(s); process.exit(0); };
  process.on('SIGINT', stop); process.on('SIGTERM', stop);
  await new Promise(() => {});
}

// --- the run --------------------------------------------------------------------------------------
(async () => {
  if (flag('--serve')) return serveOnly();
  const all = await loadCases();
  if (flag('--list')) {
    for (const c of all) console.log(`${c.id.padEnd(4)} ${(c.tags || []).join(',').padEnd(24)} ${c.devices.join(',').padEnd(14)} ${c.title}`);
    console.log(`\n${all.length} cases, ${all.reduce((n, c) => n + c.devices.length, 0)} case runs`);
    return;
  }
  const queue = select(all);
  if (!queue.length) { console.error('No case matches ' + (selectors.join(' ') || '(nothing selected)')); process.exit(2); }

  const stamp = new Date().toISOString().replace(/[-:]/g, '').replace('T', '-').slice(0, 15);
  const runDir = join(DIR, 'out', 'runs', stamp);
  mkdirSync(runDir, { recursive: true });
  const workers = Math.max(1, Math.min(queue.length,
    parseInt(opt('--workers', String(Math.max(1, Math.min(4, Math.floor(cpus().length / 3))))), 10)));
  console.log(`Harness: ${queue.length} case run(s) on ${workers} worker(s)${SLOW > 1 ? ` — pages ${SLOW}× slower` : ''}`
    + `${LATENCY ? ` — API +${LATENCY} ms` : ''} → ${runDir}`);

  const version = (readFileSync(join(REPO, 'pyproject.toml'), 'utf8').match(/^version = "([^"]+)"/m) || [])[1];
  const servers = [], results = [];
  const t0 = Date.now();
  for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { servers.forEach(x => x && stopServer(x)); process.exit(130); });
  try {
    // Preflight: each server runs THIS checkout on a non-empty synthetic ledger.
    await Promise.all([...Array(workers).keys()].map(async i => {
      const s = await startServer({ repo: REPO, workdir: join(runDir, `srv-${i}`), log: join(runDir, `server-${i}.log`) });
      if (s.health.version !== version) throw new Error(`server ${i} runs ${s.health.version}, the checkout is ${version}`);
      if (!(s.health.datasets.synthetic.rows > 0)) throw new Error(`server ${i} holds an empty synthetic ledger`);
      servers[i] = s;
    }));
    let next = 0;
    await Promise.all(servers.map(async server => {
      let browser = await chromium.launch({ headless: !flag('--headed') });
      while (next < queue.length) {
        const item = queue[next++];
        let r;
        try {
          r = await runCase(browser, server, item, runDir);
        } catch (e) {
          // The browser died under the case: that is the machine, not the page. One more go.
          await browser.close().catch(() => {});
          browser = await chromium.launch({ headless: !flag('--headed') });
          r = await runCase(browser, server, item, runDir).catch(err => ({ key: item.key, id: item.c.id, device: item.device,
            title: item.c.title, file: item.c.file, ms: 0, passed: 0, shots: [],
            failed: [{ desc: 'the browser crashed twice', ok: false, val: String(err).slice(0, 200) }] }));
        }
        results.push(r);
        console.log(`${r.failed.length ? '✗' : '✓'} ${r.key.padEnd(12)} ${String(r.passed).padStart(3)}/${r.passed + r.failed.length}`
          + `  ${(r.ms / 1000).toFixed(1).padStart(5)}s  ${r.title.slice(0, 80)}`);
        for (const f of r.failed) console.log(`      ✗ ${f.desc}${f.val !== undefined ? '  → ' + String(f.val).slice(0, 400) : ''}`);
      }
      await browser.close().catch(() => {});
    }));
  } catch (e) {
    console.error('\nThe harness could not run: ' + e.message);
    servers.forEach(s => s && stopServer(s));
    process.exit(2);
  }
  servers.forEach(stopServer);

  // --- report ------------------------------------------------------------------------------------
  const bad = results.filter(r => r.failed.length);
  const asserts = results.reduce((n, r) => n + r.passed + r.failed.length, 0);
  const failedAsserts = results.reduce((n, r) => n + r.failed.length, 0);
  const secs = Math.round((Date.now() - t0) / 1000);
  results.sort((a, b) => a.key.localeCompare(b.key, 'en', { numeric: true }));
  writeFileSync(join(runDir, 'results.json'), JSON.stringify({ version, stamp, seconds: secs, workers, slow: SLOW,
    latency: LATENCY, cases: results }, null, 1));
  const md = [`# Harness run ${stamp} — Andvari ${version}${SLOW > 1 ? ` (pages ${SLOW}× slower)` : ''}${LATENCY ? ` (API +${LATENCY} ms)` : ''}`, '',
    `${results.length} case runs · ${asserts - failedAsserts}/${asserts} asserts · ${bad.length} failing · ${secs} s on ${workers} workers`, ''];
  for (const r of bad) {
    md.push(`## ✗ ${r.key} — ${r.title}`, '', `\`${r.file}\``, '');
    for (const f of r.failed) md.push(`- ${f.desc}${f.val !== undefined ? `\n  \`\`\`\n  ${String(f.val).slice(0, 600)}\n  \`\`\`` : ''}`);
    if (r.shots.length) md.push('', 'Screenshots: ' + r.shots.map(s => s.replace(runDir + '/', '')).join(', '));
    md.push('');
  }
  writeFileSync(join(runDir, 'summary.md'), md.join('\n'));
  const latest = join(DIR, 'out', 'latest');
  try { unlinkSync(latest); } catch { /* none yet */ }
  try { symlinkSync(join('runs', stamp), latest); } catch { /* a filesystem without symlinks */ }
  const runs = readdirSync(join(DIR, 'out', 'runs')).sort();   // keep the last ten runs
  for (const old of runs.slice(0, Math.max(0, runs.length - 10))) rmSync(join(DIR, 'out', 'runs', old), { recursive: true, force: true });

  console.log(`\n${asserts - failedAsserts}/${asserts} asserts · ${results.length - bad.length}/${results.length} case runs green`
    + ` · ${secs} s → tools/harness/out/runs/${stamp}`);
  if (bad.length) console.log('Failing: ' + bad.map(r => r.key).join(' '));
  process.exit(bad.length ? 1 : 0);
})();
