/* The browser's side of the closed box. Every request a page makes is Andvari's own, one of two
 * outside services stood in for, or refused. A refused request fails the case: a page that reaches
 * the internet on its own is a finding, not noise.
 *
 * Stand-ins:
 *   - jsDelivr's ECharts 6.1.0: served from node_modules/echarts (the same version, pinned in
 *     package.json), so a run needs no network and always draws with the version the page names.
 *   - Google Fonts: served from a local cache (.cache/fonts). The cache fills on the first run with
 *     network; offline, the stylesheet is empty and the page falls back to its system fonts.
 */
import { createHash } from 'crypto';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'fs';
import { join } from 'path';

const ECHARTS = 'https://cdn.jsdelivr.net/npm/echarts@6.1.0/dist/echarts.min.js';

export async function closeTheBox(context, { base, dir, blocked, latency = 0 }) {
  const origin = new URL(base).origin;
  const fonts = join(dir, '.cache', 'fonts');
  mkdirSync(fonts, { recursive: true });
  await context.route('**/*', async route => {
    const url = route.request().url();
    if (url.startsWith(origin)) {
      // --latency: every API answer arrives late, the way a loaded server or a bad network answers.
      if (latency && new URL(url).pathname.startsWith('/api/')) await new Promise(r => setTimeout(r, latency));
      return route.continue().catch(() => {});   // the page may have closed meanwhile
    }
    if (url.startsWith('data:') || url.startsWith('blob:')) return route.continue();
    if (url === ECHARTS) {
      return route.fulfill({ status: 200, contentType: 'application/javascript',
        body: readFileSync(join(dir, 'node_modules/echarts/dist/echarts.min.js')) });
    }
    const u = new URL(url);
    if (u.hostname === 'fonts.googleapis.com' || u.hostname === 'fonts.gstatic.com') {
      const key = join(fonts, createHash('sha1').update(url).digest('hex'));
      const cors = { 'access-control-allow-origin': '*' };
      if (existsSync(key + '.bin')) {
        const meta = JSON.parse(readFileSync(key + '.json', 'utf8'));
        return route.fulfill({ status: 200, body: readFileSync(key + '.bin'), contentType: meta.type, headers: cors });
      }
      try {
        const r = await fetch(url, { headers: { 'user-agent': route.request().headers()['user-agent'] || 'Mozilla/5.0' },
          signal: AbortSignal.timeout(6000) });
        if (!r.ok) throw new Error(String(r.status));
        const buf = Buffer.from(await r.arrayBuffer());
        const type = r.headers.get('content-type') || 'text/css';
        writeFileSync(key + '.bin', buf);
        writeFileSync(key + '.json', JSON.stringify({ url, type }));
        return route.fulfill({ status: 200, body: buf, contentType: type, headers: cors });
      } catch {
        // Offline: an empty stylesheet, so the page uses its fallback fonts and logs no error.
        return route.fulfill({ status: 200, body: '', contentType: 'text/css', headers: cors });
      }
    }
    blocked.push(url.slice(0, 200));
    return route.abort('blockedbyclient');
  });
}
