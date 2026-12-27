// Draw or export rooms made with src/kit.js, without a screen.
//
//   node tool.mjs shot   ROOMS.js all|id,id [phone|wall] [dollhouse,close,top,back] [all_on|all_off]   -> out/*.jpg
//   node tool.mjs export ROOMS.js all|id,id                                                           -> out/glb/<id>/
//
// ROOMS.js exports ROOMS, a list of rooms like example.js. A real home's rooms are private: keep that file and `out`
// outside the repository (OUT=folder). Needs `npm install` in models/dollhouse and Playwright with a Chromium.
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url)), HOUSE = path.dirname(HERE), OUT = process.env.OUT ?? path.join(HERE, 'out');
const need = (name) => {
  for (const from of [path.join(HOUSE, 'package.json'), process.env.NODE_PATH && path.join(process.env.NODE_PATH, 'x.js')].filter(Boolean)) {
    try { return createRequire(from)(name); } catch { /* the next place */ }
  }
  throw new Error(`${name} is not installed`);
};
const { chromium } = need('playwright');
const [cmd, file, ids, target = 'phone', views = 'dollhouse', state = 'all_on'] = process.argv.slice(2);
if (!ids) { console.log('node tool.mjs shot|export ROOMS.js all|id,id'); process.exit(1); }
const three = process.env.THREE_FOLDER ?? path.join(HOUSE, 'node_modules', 'three');
const from = { repo: HOUSE, rooms: path.dirname(path.resolve(file)), three };
const kind = (f) => (/\.m?js$/.test(f) ? 'text/javascript' : f.endsWith('.html') ? 'text/html' : 'application/octet-stream');
const server = http.createServer((q, s) => {
  const [first, ...rest] = q.url.split('?')[0].slice(1).split('/');
  const f = from[first] ? path.join(from[first], ...rest) : path.join(HERE, 'page.html');
  fs.readFile(f, (e, d) => { s.writeHead(e ? 404 : 200, { 'content-type': kind(f) }); s.end(d); });
}).listen(0, '127.0.0.1');
await new Promise(r => server.on('listening', r));
const home = `http://127.0.0.1:${server.address().port}/?rooms=${encodeURIComponent(path.basename(file))}`;
const { ROOMS } = await import(pathToFileURL(path.resolve(file)));
const list = ids === 'all' ? ROOMS.map(r => r.id) : ids.split(',');
const browser = await chromium.launch({ args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] });
const page = await browser.newPage({ viewport: { width: 1000, height: 750 } });
let bad = 0;
page.on('pageerror', e => { bad++; console.log('page:', e.message); });
if (cmd === 'export') { fs.mkdirSync(path.join(OUT, 'glb'), { recursive: true }); fs.writeFileSync(path.join(OUT, 'glb', 'order.json'), JSON.stringify(ROOMS.map(r => r.id))); }
for (const id of list) {
  await page.goto(home); await page.waitForFunction('window.ready');
  try {
    if (cmd === 'shot') {
      const got = await page.evaluate(([i, t]) => window.start(i, t, 1000, 750), [id, target]);
      console.log(id, target, `${got.tris} triangles, ${got.meshes} meshes`, got.devices.join(','));
      fs.mkdirSync(OUT, { recursive: true });
      for (const v of views.split(',')) {
        const url = await page.evaluate(([v_, s]) => { app.setView(v_); app.applyPreset(s); app.render(); return app.renderer.domElement.toDataURL('image/jpeg', 0.88); }, [v, state]);
        fs.writeFileSync(path.join(OUT, `${id}_${target}_${v}${state === 'all_on' ? '' : `_${state}`}.jpg`), Buffer.from(url.split(',')[1], 'base64'));
      }
    } else {
      const to = path.join(OUT, 'glb', id); fs.mkdirSync(to, { recursive: true });
      for (const t of ['phone', 'wall']) {
        const about = await page.evaluate(([i, t_]) => window.start(i, t_, 200, 150), [id, t]);
        const got = await page.evaluate(() => window.glb());
        fs.writeFileSync(path.join(to, `${t}.glb`), Buffer.from(got.glb, 'base64'));
        fs.writeFileSync(path.join(to, `${t}.json`), `${JSON.stringify({ ...about.room, views: about.views, devices: got.devices }, null, 1)}\n`);
        console.log(id, t, `${about.tris} triangles`, `${Math.round(got.glb.length * 0.75 / 1024)} KB`);
      }
    }
  } catch (e) { bad++; console.log(id, 'failed:', e.message.slice(0, 600)); }
}
await browser.close(); server.close(); process.exitCode = bad ? 1 : 0;
