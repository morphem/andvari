/* The runner owns its servers: one real Andvari per worker, each on a free port and its own
 * synthetic ledger (server/app_server.py). They stop when the runner stops, also on Ctrl-C or a
 * crash (the server exits when its stdin closes). */
import { spawn } from 'child_process';
import { createServer } from 'net';
import { createWriteStream, existsSync, readFileSync } from 'fs';
import { join } from 'path';

export const sleep = ms => new Promise(r => setTimeout(r, ms));

// The project's own environment (uv sync), else `uv run`, else a system python3 with the deps.
function python(repo) {
  if (process.env.HARNESS_PYTHON) return [process.env.HARNESS_PYTHON];
  const venv = join(repo, '.venv/bin/python');
  if (existsSync(venv)) return [venv];
  return ['uv', 'run', '--project', repo, 'python'];
}

// A port the system says is free right now.
function freePort() {
  return new Promise((resolve, reject) => {
    const srv = createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => { const { port } = srv.address(); srv.close(() => resolve(port)); });
  });
}

export async function startServer({ repo, workdir, log, port }) {
  for (let attempt = 1; ; attempt++) {
    const p = port || await freePort();
    try {
      return await startOn({ repo, workdir, log, port: p });
    } catch (e) {
      if (attempt >= 3 || port || !/address already in use/i.test(String(e.message))) throw e;
    }
  }
}

async function startOn({ repo, workdir, log, port }) {
  const out = createWriteStream(log);
  const [cmd, ...pre] = python(repo);
  const proc = spawn(cmd, [...pre, join(repo, 'tools/harness/server/app_server.py'),
    '--port', String(port), '--workdir', workdir], { cwd: repo, stdio: ['pipe', 'pipe', 'pipe'] });
  proc.stdout.pipe(out); proc.stderr.pipe(out);
  let exited = null;
  proc.on('exit', code => { exited = code; });
  const base = `http://127.0.0.1:${port}`;
  const t0 = Date.now();
  while (Date.now() - t0 < 60000) {
    if (exited !== null) {
      await sleep(100);
      throw new Error(`harness server on :${port} exited (${exited}) before it was ready — see ${log}\n`
        + readFileSync(log, 'utf8').split('\n').slice(-15).join('\n'));
    }
    try {
      const r = await fetch(base + '/__harness/health');
      if (r.ok) return { proc, base, port, health: await r.json() };
    } catch { /* not up yet */ }
    await sleep(150);
  }
  proc.kill('SIGKILL');
  throw new Error(`harness server on :${port} did not answer within 60 s — see ${log}`);
}

export async function useDataset(base, name) {
  const r = await fetch(base + '/__harness/dataset', { method: 'POST',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }) });
  if (!r.ok) throw new Error(`dataset ${name}: HTTP ${r.status}`);
}

export function stopServer(s) {
  try { s.proc.kill('SIGTERM'); } catch { /* gone */ }
}
