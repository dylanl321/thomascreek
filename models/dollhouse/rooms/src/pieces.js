// The furniture of the room kit. Every piece takes one object: x, z (the middle of its footprint), dir (where it looks:
// n, s, e, w or degrees), w, d, h in metres, y to stand on something, and its colours. Bodies are simple and soft; the
// detail is in what a person would name when asked what stands there.
import * as THREE from 'three';

export function furnish(R) {
  const { W, m, shade, put, pick, r } = R;
  const P = (name, defaults, fn) => { R[name] = (o = {}) => { const v = { dir: 's', ...defaults, ...o }; return put(v.name ?? name, v, (p, lamp) => fn(p, v, lamp)); }; };
  const legs = (p, mat, w, d, h, t = 0.045, inset = 0.03) => { for (const sx of [-1, 1]) for (const sz of [-1, 1]) p.b(mat, sx * (w / 2 - inset) - t / 2, sx * (w / 2 - inset) + t / 2, 0, h, sz * (d / 2 - inset) - t / 2, sz * (d / 2 - inset) + t / 2); };
  const knob = (p, x, y, z, color = W.brass) => p.s(m(color, 0.35, 0.7), 0.016, x, y, z);
  const pull = (p, x, y, z, len, color = W.brass, up = false) => (up ? p.b(m(color, 0.35, 0.7), x - 0.008, x + 0.008, y - len / 2, y + len / 2, z, z + 0.026) : p.b(m(color, 0.35, 0.7), x - len / 2, x + len / 2, y - 0.008, y + 0.008, z, z + 0.026));
  /** A framed door or drawer front on the plane z. */
  const front = (p, color, x0, x1, y0, y1, z, flat) => {
    p.b(m(color, 0.55), x0, x1, y0, y1, z, z + 0.018);
    if (!flat && x1 - x0 > 0.14 && y1 - y0 > 0.14) p.b(m(shade(color, -0.035), 0.6), x0 + 0.055, x1 - 0.055, y0 + 0.055, y1 - 0.055, z + 0.012, z + 0.02);
  };
  const BOOKS = ['#7a2f2b', '#2f4a63', '#c9b48a', '#3f5a43', '#8a5a34', '#d8cfbd', '#4a3a55', '#b0713a', '#26313a', '#a34a3a'];
  /** Books along x between x0 and x1, standing on y. */
  const books = (p, x0, x1, y, z, tall = 0.24, deep = 0.16, colors = BOOKS) => {
    let x = x0;
    while (x < x1 - 0.05) { const t = Math.min(0.05 + r() * 0.07, x1 - x), h = tall * (0.72 + r() * 0.28); p.b(pick(colors), x + 0.002, x + t - 0.002, y, y + h, z - deep / 2, z + deep / 2); x += t; if (r() < 0.12) x += 0.06; }
  };
  R.parts = { legs, knob, pull, front, books, BOOKS };

  // ---------------------------------------------------------------- doors and windows (called by the walls)
  R.hole = (p, h, w, colors) => {
    const x0 = w.x(h.from), x1 = w.x(h.to), wide = x1 - x0, xm = (x0 + x1) / 2, trim = m(h.trim ?? colors.trim, 0.6), k = 0.085;
    const deep = R.wallTarget ? 0.05 : 0.12;
    p.b(trim, x0 - k, x0, h.low > 0.05 ? h.low - 0.02 : 0, h.top + k, 0, 0.028); p.b(trim, x1, x1 + k, h.low > 0.05 ? h.low - 0.02 : 0, h.top + k, 0, 0.028);
    p.b(trim, x0 - k, x1 + k, h.top, h.top + k, 0, 0.03);
    if (h.kind === 'opening' || h.style === 'open') return;
    const color = h.color ?? colors.door ?? W.white, out = -deep;
    if (h.kind === 'window') {
      p.b(trim, x0 - k - 0.03, x1 + k + 0.03, h.low - 0.045, h.low, 0, 0.07);
      R.panes(p, x0, x1, h.low, h.top, out, h.grid ?? [2, 3], colors.sash ?? W.white, h.arch);
      if (h.blind) p.b(m(h.blind, 0.95), x0 + 0.01, x1 - 0.01, h.top - (h.top - h.low) * (h.drop ?? 0.3), h.top, out + 0.02, out + 0.045);
    } else {
      const leaves = h.style === 'double' || h.leaves === 2 ? 2 : 1, each = wide / leaves;
      for (let i = 0; i < leaves; i++) {
        const a = x0 + each * i + 0.006, b = a + each - 0.012, top = h.top - 0.006, z = out;
        if (h.glass) {          // 1: glass from top to bottom, 0.5: the upper half
          const low = 0.12 + (1 - h.glass) * (top - 0.3), s = 0.1;
          p.b(m(color, 0.55), a, a + s, 0.01, top, z, z + 0.04); p.b(m(color, 0.55), b - s, b, 0.01, top, z, z + 0.04);
          p.b(m(color, 0.55), a + s, b - s, top - s, top, z, z + 0.04); p.b(m(color, 0.55), a + s, b - s, 0.01, low, z, z + 0.04);
          if (h.glass < 0.9) front(p, color, a + s, b - s, 0.14, low - 0.08, z + 0.03);
          R.panes(p, a + s, b - s, low, top - s, z + 0.005, h.grid ?? [2, 4], color);
        } else {
          p.b(m(color, 0.55), a, b, 0.01, top, z, z + 0.035);
          if (h.style !== 'flat') {
            const cols = b - a > 0.55 ? 2 : 1, q = (b - a - 0.1 * (cols + 1)) / cols, rows = [[0.2, 0.82], [0.92, 1.56], [1.66, top - 0.1]];
            for (let c = 0; c < cols; c++) for (const [y0, y1] of rows) if (y1 - y0 > 0.1) p.b(m(shade(color, -0.045), 0.6), a + 0.1 + c * (q + 0.1), a + 0.1 + c * (q + 0.1) + q, y0, y1, z + 0.03, z + 0.041);
          }
        }
        const kx = leaves === 2 ? (i ? a + 0.06 : b - 0.06) : h.hinge === 'left' ? b - 0.07 : a + 0.07;
        p.s(m(h.knob ?? W.brass, 0.35, 0.7), 0.03, kx, 0.98, z + 0.075);
        if (h.flap) { p.b('#d8d4ca', (a + b) / 2 - 0.14, (a + b) / 2 + 0.14, 0.1, 0.46, z + 0.03, z + 0.055); p.b('#4b4a48', (a + b) / 2 - 0.1, (a + b) / 2 + 0.1, 0.14, 0.42, z + 0.05, z + 0.06); }
      }
    }
    if (h.curtain) R.curtainOn(p, x0, x1, h.top, h.curtain, h.low);
  };
  R.panes = (p, x0, x1, y0, y1, z, [cols, rows], color, arch) => {
    const glass = R.wallTarget ? m(W.glass, 0.3) : (R.glassMat ??= new THREE.MeshStandardMaterial({ color: '#cfe2e8', transparent: true, opacity: 0.3, roughness: 0.05 }));
    p.b(glass, x0, x1, y0, y1, z, z + 0.012, 0, 'glass_pane');
    const f = 0.045, c = m(color, 0.5);
    p.b(c, x0, x0 + f, y0, y1, z, z + 0.04); p.b(c, x1 - f, x1, y0, y1, z, z + 0.04); p.b(c, x0, x1, y0, y0 + f, z, z + 0.04); p.b(c, x0, x1, y1 - f, y1, z, z + 0.04);
    for (let i = 1; i < cols; i++) { const x = x0 + ((x1 - x0) * i) / cols; p.b(c, x - 0.011, x + 0.011, y0, y1, z, z + 0.028); }
    for (let i = 1; i < rows; i++) { const y = y0 + ((y1 - y0) * i) / rows, t = i * 2 === rows ? 0.022 : 0.011; p.b(c, x0, x1, y - t, y + t, z, z + 0.03); }
    if (arch) for (const s of [-1, 1]) {       // corners that turn a square window into an arched one
      const rad = (x1 - x0) / 2, cx = (x0 + x1) / 2, pts = [[cx + s * rad, y1 + 0.001]];
      for (let i = 0; i <= 8; i++) { const a = (Math.PI / 2) * (i / 8); pts.push([cx + s * rad * Math.cos(a), y1 - rad + rad * Math.sin(a)]); }
      p.slab(m(R.def.colors?.wall ?? '#c9c1b4', 0.92), s > 0 ? pts : pts.reverse(), z + 0.03, 0.03);
    }
  };
  /** Two hanging lengths beside a window: { color, rod, wide, sheer, closed, low } */
  R.curtainOn = (p, x0, x1, top, c, sill = 0) => {
    const o = { wide: 0.32, rod: W.iron, low: 0.03, over: 0.16, ...c }, y1 = Math.min(top + 0.16, R.H - 0.08), z = 0.09;
    p.rod(m(o.rod, 0.4, 0.5), [x0 - o.over - 0.08, y1, z], [x1 + o.over + 0.08, y1, z], 0.013);
    for (const s of [x0 - o.over - 0.08, x1 + o.over + 0.08]) p.s(m(o.rod, 0.4, 0.5), 0.028, s, y1, z);
    const len = (a, b, mat, zz) => { const n = Math.max(2, Math.round((b - a) / 0.075)); for (let i = 0; i < n; i++) { const q = (b - a) / n; p.b(i % 2 ? mat : m(shade(o.color, -0.03), 0.95), a + q * i, a + q * (i + 1), o.low, y1 - 0.02, zz - 0.03 - (i % 2) * 0.018, zz + 0.02 + (i % 2) * 0.018, 0.018); } };
    if (o.sheer) p.b(m(o.sheer, 1), x0 - 0.04, x1 + 0.04, Math.max(o.low, sill - 0.5), y1 - 0.03, 0.05, 0.058);
    if (o.closed) len(x0 - o.over, x1 + o.over, m(o.color, 0.95), z);
    else { if (o.side !== 'right') len(x0 - o.over, x0 - o.over + o.wide, m(o.color, 0.95), z); if (o.side !== 'left') len(x1 + o.over - o.wide, x1 + o.over, m(o.color, 0.95), z); }
  };
  P('curtains', { wall: true, w: 1.2, top: 2.15 }, (p, o) => R.curtainOn(p, -o.w / 2, o.w / 2, o.top, o));

  // ---------------------------------------------------------------- floors and walls
  P('rug', { w: 2, d: 1.4, color: '#a8583f', border: null, inner: null, y: 0.001 }, (p, o) => {
    const T = 0.012;
    if (o.round) { p.c(o.color, o.w / 2, o.w / 2, T, 0, 0, 0, 36); if (o.border) p.c(o.border, o.w / 2 - 0.09, o.w / 2 - 0.09, T + 0.004, 0, 0, 0, 36); if (o.inner) p.c(o.inner, o.w / 4, o.w / 4, T + 0.008, 0, 0, 0, 28); return; }
    p.b(o.color, -o.w / 2, o.w / 2, 0, T, -o.d / 2, o.d / 2);
    const e = Math.min(0.11, o.w * 0.09), a = o.w / 2 - e, b = o.d / 2 - e;
    if (o.border) { p.b(o.border, -a, a, 0, T + 0.004, -b, b); if (o.inner) p.b(o.inner, -a + 0.05, a - 0.05, 0, T + 0.008, -b + 0.05, b - 0.05); }
    const top = T + (o.border ? (o.inner ? 0.008 : 0.004) : 0), aw = a - 0.1, bd = b - 0.1;
    if (o.medallion) {
      const s = Math.min(aw, bd) * 0.85, k = o.w > o.d ? [1.5, 1] : [1, 1.5];
      p.flat(o.medallion, [[-s * k[0], 0], [0, -s * k[1]], [s * k[0], 0], [0, s * k[1]]], top - 0.002, 0.005);
      p.flat(o.border ?? o.color, [[-s * k[0] * 0.55, 0], [0, -s * k[1] * 0.55], [s * k[0] * 0.55, 0], [0, s * k[1] * 0.55]], top, 0.006);
      for (const sx of [-1, 1]) for (const sz of [-1, 1]) p.flat(o.medallion, [[sx * aw, sz * bd], [sx * (aw - s * 0.55), sz * bd], [sx * aw, sz * (bd - s * 0.55)]].slice()[sx * sz > 0 ? 'reverse' : 'slice'](), top - 0.002, 0.005);
    }
    if (o.flowers) {           // a woven lattice of small diamonds, light ones between the coloured ones
      const step = 1 / Math.sqrt((o.many ?? 5) * 1.6), nx = Math.max(1, Math.round((aw * 2) / step)), nz = Math.max(1, Math.round((bd * 2) / step)), sx = (aw * 2) / nx, sz = (bd * 2) / nz, big = Math.min(sx, sz);
      for (let i = 0; i < nx; i++) for (let k = 0; k < nz; k++) {
        const s = big * ((i + k) % 2 ? 0.16 : 0.3), x = -aw + sx * (i + 0.5), z = -bd + sz * (k + 0.5);
        p.flat((i + k) % 2 ? (o.leaves ?? [o.border ?? o.color])[0] : o.flowers[(i + 2 * k) % o.flowers.length], [[x, z - s], [x + s, z], [x, z + s], [x - s, z]], top - 0.001, 0.005);
      }
    }
    if (o.stripes) { const n = o.stripes.n ?? 8, long = o.stripes.along === 'z'; for (let i = 0; i < n; i += 2) { const q = ((long ? aw : bd) * 2 + 0.2) / n, s = -(long ? aw : bd) - 0.1 + q * i; if (long) p.b(o.stripes.color, s, s + q, 0, top + 0.003, -o.d / 2 + 0.02, o.d / 2 - 0.02); else p.b(o.stripes.color, -o.w / 2 + 0.02, o.w / 2 - 0.02, 0, top + 0.003, s, s + q); } }
    if (o.fringe) for (const s of [-1, 1]) p.b(o.fringe, s > 0 ? o.w / 2 : -o.w / 2 - 0.05, s > 0 ? o.w / 2 + 0.05 : -o.w / 2, 0, 0.006, -o.d / 2, o.d / 2);
  });
  P('picture', { wall: true, w: 0.5, h: 0.65, y: 1.5, frame: W.black, mat: '#f4f0e6', art: ['#7d8f7a', '#c9b48a'], t: 0.022 }, (p, o) => {
    const f = o.t, a = o.w / 2, b = o.h / 2;
    p.b(m(o.frame, 0.45, o.metal ? 0.6 : 0), -a, a, -b, b, 0.004, 0.028);
    if (o.mat) p.b(o.mat, -a + f, a - f, -b + f, b - f, 0.02, 0.031);
    const g = o.mat ? f + Math.min(o.w, o.h) * 0.13 : f, x = a - g, y = b - g;
    p.b(o.art[0], -x, x, -y, y, 0.02, 0.034);
    if (o.art[1]) p.slab(o.art[1], [[-x, -y], [x, -y], [x, -y * 0.2], [x * 0.35, y * 0.15], [-x * 0.2, -y * 0.3], [-x, y * 0.05]], 0.03, 0.007);
    if (o.art[2]) p.c(o.art[2], y * 0.24, y * 0.24, 0.006, x * 0.45, y * 0.5, 0.036, 16).rotation.x = Math.PI / 2;
  });
  P('mirror', { wall: true, w: 0.6, h: 0.9, y: 1.5, frame: W.brass }, (p, o) => {
    const g = m('#cfdadd', 0.06, 0.35), f = m(o.frame, 0.4, 0.5);
    if (o.round || o.oval) { const a = p.c(f, o.w / 2, o.w / 2, 0.02, 0, -0.01, 0.014, 32), b = p.c(g, o.w / 2 - 0.025, o.w / 2 - 0.025, 0.022, 0, -0.01, 0.018, 32); for (const q of [a, b]) { q.rotation.x = Math.PI / 2; q.position.y = 0; q.scale.z = o.h / o.w; } return; }
    if (o.pill) { const s = (w, h, mat, z) => { p.b(mat, -w / 2, w / 2, -h / 2 + w / 2, h / 2 - w / 2, z, z + 0.016); for (const y of [-1, 1]) { const q = p.c(mat, w / 2, w / 2, 0.016, 0, 0, 0, 20); q.rotation.x = Math.PI / 2; q.position.set(0, y * (h / 2 - w / 2), z + 0.008); } }; s(o.w, o.h, f, 0.004); s(o.w - 0.04, o.h - 0.04, g, 0.01); return; }
    p.b(f, -o.w / 2, o.w / 2, -o.h / 2, o.h / 2, 0.004, 0.03); p.b(g, -o.w / 2 + 0.03, o.w / 2 - 0.03, -o.h / 2 + 0.03, o.h / 2 - 0.03, 0.02, 0.034);
  });

  // ---------------------------------------------------------------- seats
  P('sofa', { w: 2.1, d: 0.92, h: 0.84, color: '#8b8f93', seats: 0, legs: W.dark, arm: 0.17, pillows: null }, (p, o) => {
    const c = m(o.color, 0.95), hi = m(shade(o.color, 0.03), 0.95), a = o.w / 2, d = o.d / 2, n = o.seats || Math.max(1, Math.round((o.w - 2 * o.arm) / 0.75)), s = 0.44;
    p.b(c, -a, a, 0.09, 0.3, -d, d, 0.04); p.b(c, -a, a, 0.12, o.h, -d, -d + 0.2, 0.07);
    for (const k of [-1, 1]) p.b(c, k > 0 ? a - o.arm : -a, k > 0 ? a : -a + o.arm, 0.1, 0.62, -d + 0.02, d, 0.07);
    const q = (o.w - 2 * o.arm) / n;
    for (let i = 0; i < n; i++) { const x = -a + o.arm + q * i; p.b(hi, x + 0.006, x + q - 0.006, 0.28, s, -d + 0.18, d + 0.02, 0.05); p.b(hi, x + 0.012, x + q - 0.012, s - 0.02, o.h + 0.04, -d + 0.16, -d + 0.36, 0.07); }
    if (o.legs) for (const x of [-a + 0.09, a - 0.09]) for (const z of [-d + 0.09, d - 0.09]) p.b(o.legs, x - 0.03, x + 0.03, 0, 0.1, z - 0.03, z + 0.03);
    (o.pillows ?? []).forEach((color, i, all) => { const x = all.length === 1 ? 0 : -a + o.arm + 0.22 + ((o.w - 2 * o.arm - 0.44) * i) / (all.length - 1); p.sub(x, s, -d + 0.42, (r() - 0.5) * 24, (q2) => { const b = q2.b(m(color, 0.95), -0.2, 0.2, 0, 0.38, -0.06, 0.06, 0.055); b.rotation.x = -0.28; }); });
    if (o.throw) { p.b(o.throw, a - o.arm - 0.02, a + 0.012, 0.3, 0.645, -0.2, 0.24, 0.02); }
  });
  P('armchair', { w: 0.84, d: 0.86, h: 0.92, color: '#8c6f58' }, (p, o) => {
    const c = m(o.color, 0.95), hi = m(shade(o.color, 0.03), 0.95), a = o.w / 2, d = o.d / 2;
    p.b(c, -a, a, 0.1, 0.32, -d, d, 0.05); p.b(c, -a + 0.03, a - 0.03, 0.15, o.h, -d, -d + 0.2, 0.09);
    for (const k of [-1, 1]) p.b(c, k > 0 ? a - 0.15 : -a, k > 0 ? a : -a + 0.15, 0.1, 0.6, -d + 0.04, d - 0.02, 0.07);
    p.b(hi, -a + 0.14, a - 0.14, 0.28, 0.46, -d + 0.18, d + 0.01, 0.06);
    if (o.recliner) p.b(hi, -a + 0.14, a - 0.14, 0.22, 0.36, d - 0.03, d + 0.34, 0.06);
    legs(p, o.legs ?? W.dark, o.w, o.d, 0.11, 0.05, 0.08);
    if (o.pillow) { const b = p.b(o.pillow, -0.19, 0.19, 0.46, 0.82, -d + 0.2, -d + 0.32, 0.055); b.rotation.x = -0.2; }
  });
  P('tufted', { w: 0.78, d: 0.78, h: 0.95, color: '#2f7f86' }, (p, o) => {       // a buttoned wing chair on short legs
    const c = m(o.color, 0.9), a = o.w / 2, d = o.d / 2, dark = m(shade(o.color, -0.07), 0.9);
    p.b(c, -a, a, 0.16, 0.44, -d, d, 0.07); p.b(c, -a, a, 0.3, o.h, -d, -d + 0.17, 0.08);
    for (const k of [-1, 1]) p.b(c, k > 0 ? a - 0.13 : -a, k > 0 ? a : -a + 0.13, 0.3, 0.66, -d + 0.05, d - 0.1, 0.06);
    for (const y of [0.58, 0.74]) for (const x of [-0.2, 0, 0.2]) p.s(dark, 0.018, x + (y > 0.6 ? 0.09 : 0) - 0.045, y, -d + 0.172);
    legs(p, o.legs ?? W.dark, o.w, o.d, 0.17, 0.04, 0.09);
  });
  P('chair', { w: 0.46, d: 0.5, h: 0.92, color: W.walnut, seat: null, back: 'slats' }, (p, o) => {
    const c = m(o.color, 0.6), a = o.w / 2, d = o.d / 2, s = o.sit ?? 0.46;
    if (o.back === 'full') { p.b(m(o.seat ?? o.color, 0.9), -a, a, s - 0.1, s, -d, d, 0.03); p.b(m(o.seat ?? o.color, 0.9), -a, a, s, o.h, -d, -d + 0.08, 0.035); }
    else {
      p.b(m(o.seat ?? o.color, 0.8), -a, a, s - 0.045, s, -d + 0.02, d, 0.018);
      for (const x of [-a + 0.02, a - 0.02]) p.b(c, x - 0.02, x + 0.02, s, o.h, -d, -d + 0.035);
      p.b(c, -a, a, o.h - 0.09, o.h, -d, -d + 0.03, 0.01);
      if (o.back === 'slats') for (let i = 1; i < 5; i++) { const x = -a + (o.w * i) / 5; p.b(c, x - 0.012, x + 0.012, s, o.h - 0.08, -d + 0.005, -d + 0.022); }
      else p.b(c, -a, a, s + 0.18, s + 0.25, -d, -d + 0.025);
    }
    legs(p, c, o.w, o.d, s - 0.045, 0.036, 0.022);
  });
  P('shell', { w: 0.52, d: 0.52, h: 0.82, color: '#7d8287', legs: W.black }, (p, o) => {
    const c = m(o.color, 0.7), a = o.w / 2;
    p.b(c, -a + 0.03, a - 0.03, 0.42, 0.47, -0.2, 0.25, 0.024); const b = p.b(c, -a, a, 0.46, o.h, -0.25, -0.2, 0.024); b.rotation.x = -0.12;
    for (const k of [-1, 1]) p.b(c, k * (a - 0.025) - 0.02, k * (a - 0.025) + 0.02, 0.45, 0.62, -0.2, 0.12, 0.018);
    for (const sx of [-1, 1]) for (const sz of [-1, 1]) p.rod(o.legs, [sx * 0.12, 0.43, sz * 0.12], [sx * 0.21, 0, sz * 0.21], 0.013);
  });
  P('deskchair', { color: '#2b2c30', accent: null }, (p, o) => {
    for (let i = 0; i < 5; i++) { const a = (i * 2 * Math.PI) / 5; p.rod(W.black, [0, 0.09, 0], [Math.cos(a) * 0.29, 0.05, Math.sin(a) * 0.29], 0.02); p.s(W.black, 0.03, Math.cos(a) * 0.29, 0.03, Math.sin(a) * 0.29); }
    p.c(W.black, 0.025, 0.03, 0.34, 0, 0.09, 0, 10); p.b(o.color, -0.25, 0.25, 0.43, 0.53, -0.24, 0.26, 0.045); p.b(o.color, -0.23, 0.23, 0.56, 1.18, -0.29, -0.2, 0.045);
    if (o.accent) { p.b(o.accent, -0.06, 0.06, 0.6, 1.14, -0.21, -0.188); p.b(o.accent, -0.05, 0.05, 0.52, 0.536, -0.18, 0.22); }
    for (const k of [-1, 1]) { p.b(W.black, k * 0.29 - 0.03, k * 0.29 + 0.03, 0.68, 0.71, -0.14, 0.16, 0.012); p.b(W.black, k * 0.29 - 0.015, k * 0.29 + 0.015, 0.47, 0.69, -0.02, 0.03); }
  });
  P('stool', { w: 0.36, h: 0.62, color: W.walnut, seat: null }, (p, o) => { p.c(m(o.seat ?? o.color, 0.8), o.w / 2, o.w / 2, 0.05, 0, o.h - 0.05, 0, 24); for (const sx of [-1, 1]) for (const sz of [-1, 1]) p.rod(o.color, [sx * o.w * 0.26, o.h - 0.05, sz * o.w * 0.26], [sx * o.w * 0.42, 0, sz * o.w * 0.42], 0.014); });
  P('ottoman', { w: 0.9, d: 0.6, h: 0.42, color: '#8b8f93' }, (p, o) => { p.b(m(o.color, 0.95), -o.w / 2, o.w / 2, 0.05, o.h, -o.d / 2, o.d / 2, 0.05); if (o.lid) p.b(m(shade(o.color, 0.04), 0.95), -o.w / 2 - 0.005, o.w / 2 + 0.005, o.h - 0.1, o.h + 0.006, -o.d / 2 - 0.005, o.d / 2 + 0.005, 0.04); });
  P('bench', { w: 1.2, d: 0.42, h: 0.47, color: '#2e6b4f', legs: W.brass }, (p, o) => {
    p.b(m(o.color, 0.9), -o.w / 2, o.w / 2, o.h - 0.13, o.h, -o.d / 2, o.d / 2, 0.045);
    for (let i = 1; i < 6; i++) p.b(m(shade(o.color, -0.05), 0.9), -o.w / 2 + (o.w * i) / 6 - 0.004, -o.w / 2 + (o.w * i) / 6 + 0.004, o.h - 0.12, o.h + 0.002, -o.d / 2 + 0.02, o.d / 2 + 0.002);
    legs(p, m(o.legs, 0.4, 0.5), o.w, o.d, o.h - 0.12, 0.032, 0.05);
    if (o.cushion) p.sub(o.w * 0.28, o.h, -0.05, 14, (q) => { const b = q.b(o.cushion, -0.19, 0.19, 0, 0.34, -0.055, 0.055, 0.05); b.rotation.x = -0.3; });
  });

  // ---------------------------------------------------------------- tables
  P('table', { w: 1.6, d: 0.9, h: 0.75, color: W.walnut, t: 0.045, leg: 0.07 }, (p, o) => {
    p.b(m(o.color, 0.45), -o.w / 2, o.w / 2, o.h - o.t, o.h, -o.d / 2, o.d / 2, 0.012); p.b(m(shade(o.color, -0.03), 0.55), -o.w / 2 + 0.07, o.w / 2 - 0.07, o.h - o.t - 0.08, o.h - o.t, -o.d / 2 + 0.07, o.d / 2 - 0.07);
    if (o.trestle) for (const k of [-1, 1]) { const x = k * (o.w / 2 - 0.32); p.b(o.color, x - 0.05, x + 0.05, 0.05, o.h - 0.1, -0.09, 0.09); p.b(o.color, x - 0.05, x + 0.05, 0, 0.07, -o.d / 2 + 0.12, o.d / 2 - 0.12, 0.015); }
    else legs(p, m(o.legs ?? o.color, 0.55), o.w, o.d, o.h - o.t, o.leg, 0.07);
    if (o.runner) { p.b(o.runner, -o.w / 2 - 0.004, o.w / 2 + 0.004, o.h, o.h + 0.006, -0.17, 0.17); }
    if (o.shelf) p.b(o.color, -o.w / 2 + 0.06, o.w / 2 - 0.06, 0.16, 0.19, -o.d / 2 + 0.05, o.d / 2 - 0.05);
    if (o.drawers) for (let i = 0; i < o.drawers; i++) { const q = (o.w - 0.18) / o.drawers, x = -o.w / 2 + 0.09 + q * i; p.b(m(shade(o.color, 0.02), 0.55), x + 0.01, x + q - 0.01, o.h - o.t - 0.13, o.h - o.t - 0.005, o.d / 2 - 0.075, o.d / 2 - 0.05); knob(p, x + q / 2, o.h - o.t - 0.065, o.d / 2 - 0.04); }
  });
  P('round', { w: 1.1, h: 0.75, color: W.oak, cloth: null, sides: 40 }, (p, o) => {
    const rad = o.w / 2, seg = o.sides;
    if (o.cloth) {
      p.c(m(o.cloth, 0.95), rad + 0.02, rad + 0.02, 0.014, 0, o.h, 0, seg); p.c(m(shade(o.cloth, -0.025), 0.95), rad + 0.02, rad + 0.05, 0.24, 0, o.h - 0.24, 0, seg, undefined, true);
      if (o.flowers) for (let i = 0; i < 46; i++) { const a = r() * 6.283, q = Math.sqrt(r()) * (rad - 0.05), s = 0.02 + r() * 0.022; p.c(pick(o.flowers), s, s, 0.004, Math.cos(a) * q, o.h + 0.013, Math.sin(a) * q, 7); }
    } else p.c(m(o.color, 0.45), rad, rad, 0.045, 0, o.h - 0.045, 0, seg).rotation.y = Math.PI / seg;
    if (o.inset) p.c(m(o.inset, 0.9), rad * 0.72, rad * 0.72, 0.006, 0, o.h - 0.002, 0, seg).rotation.y = Math.PI / seg;
    p.c(m(o.color, 0.55), 0.055, 0.09, o.h - 0.1, 0, 0.06, 0, 16);
    for (let i = 0; i < 4; i++) { const a = (i * Math.PI) / 2 + 0.785; p.rod(m(o.color, 0.55), [0, 0.14, 0], [Math.cos(a) * rad * 0.62, 0.03, Math.sin(a) * rad * 0.62], 0.032); }
  });
  P('side', { w: 0.5, d: 0.45, h: 0.6, color: W.walnut, drawers: 1, pull: W.brass }, (p, o) => {          // a night stand or side table
    p.b(m(o.color, 0.5), -o.w / 2 - 0.01, o.w / 2 + 0.01, o.h - 0.03, o.h, -o.d / 2 - 0.005, o.d / 2 + 0.01, 0.008);
    const low = o.open ? 0.12 : 0.1, dh = Math.min(0.18, (o.h - 0.05 - low) / o.drawers);
    if (o.open) { p.b(o.color, -o.w / 2, o.w / 2, o.h - 0.03 - dh, o.h - 0.03, -o.d / 2, o.d / 2 - 0.01); p.b(o.color, -o.w / 2 + 0.01, o.w / 2 - 0.01, 0.16, 0.185, -o.d / 2 + 0.01, o.d / 2 - 0.01); legs(p, o.color, o.w, o.d, o.h - 0.03, 0.04, 0.02); }
    else { p.b(m(o.color, 0.55), -o.w / 2, o.w / 2, low, o.h - 0.03, -o.d / 2, o.d / 2 - 0.012); legs(p, o.legs ?? o.color, o.w, o.d, low, 0.04, 0.03); }
    for (let i = 0; i < o.drawers; i++) { const y1 = o.h - 0.045 - i * (o.open ? dh : (o.h - 0.05 - low) / o.drawers), y0 = y1 - (o.open ? dh : (o.h - 0.05 - low) / o.drawers) + 0.02; front(p, shade(o.color, 0.015), -o.w / 2 + 0.02, o.w / 2 - 0.02, y0, y1, o.d / 2 - 0.014, true); knob(p, 0, (y0 + y1) / 2, o.d / 2 + 0.014, o.pull); }
  });
  P('coffee', { w: 1.1, d: 0.6, h: 0.42, color: W.walnut }, (p, o) => { p.b(m(o.color, 0.45), -o.w / 2, o.w / 2, o.h - 0.05, o.h, -o.d / 2, o.d / 2, 0.012); p.b(o.color, -o.w / 2 + 0.05, o.w / 2 - 0.05, 0.12, 0.15, -o.d / 2 + 0.05, o.d / 2 - 0.05); legs(p, o.color, o.w, o.d, o.h - 0.05, 0.06, 0.05); });
  P('desk', { w: 1.5, d: 0.7, h: 0.75, color: W.dark, pedestals: 2 }, (p, o) => {
    p.b(m(o.color, 0.45), -o.w / 2, o.w / 2, o.h - 0.04, o.h, -o.d / 2, o.d / 2, 0.01);
    if (o.legsOnly) return legs(p, m(o.legs ?? W.black, 0.5), o.w, o.d, o.h - 0.04, 0.05, 0.05);
    const q = 0.4; p.b(m(shade(o.color, -0.02), 0.6), -o.w / 2 + 0.03, o.w / 2 - 0.03, 0.3, o.h - 0.04, -o.d / 2 + 0.03, -o.d / 2 + 0.05);
    for (const k of o.pedestals === 2 ? [-1, 1] : [o.side ?? 1]) { const x0 = k > 0 ? o.w / 2 - q : -o.w / 2 + 0.02, x1 = x0 + q - 0.02; p.b(m(o.color, 0.55), x0, x1, 0.03, o.h - 0.04, -o.d / 2 + 0.02, o.d / 2 - 0.04); for (let i = 0; i < 3; i++) { const y0 = 0.06 + i * 0.215; front(p, shade(o.color, 0.02), x0 + 0.015, x1 - 0.015, y0, y0 + 0.2, o.d / 2 - 0.04, true); pull(p, (x0 + x1) / 2, y0 + 0.12, o.d / 2 - 0.022, 0.12, o.pull ?? W.brass); } }
    if (o.pedestals !== 2) for (const z of [-o.d / 2 + 0.05, o.d / 2 - 0.05]) p.b(o.color, -(o.side ?? 1) * (o.w / 2 - 0.05) - 0.025, -(o.side ?? 1) * (o.w / 2 - 0.05) + 0.025, 0, o.h - 0.04, z - 0.025, z + 0.025);
  });

  // ---------------------------------------------------------------- cupboards and shelves
  /** rows, top to bottom: { h (share), doors | drawers | open: n, books } */
  P('cabinet', { w: 1.2, d: 0.45, h: 0.85, color: W.walnut, top: null, base: 0.08, rows: [{ h: 1, doors: 2 }], pull: W.brass, handle: 'knob', inside: null }, (p, o) => {
    const a = o.w / 2, d = o.d / 2, body = m(o.color, 0.55), t = o.top ? 0.035 : 0.025, y1 = o.h - t, all = o.rows.reduce((s, q) => s + q.h, 0);
    if (o.feet) legs(p, o.feet, o.w, o.d, o.base + 0.02, 0.05, 0.05); else p.b(m(shade(o.color, -0.05), 0.7), -a + 0.02, a - 0.02, 0, o.base, -d, d - 0.05);
    p.b(m(o.top ?? shade(o.color, 0.02), o.top ? 0.25 : 0.45), -a - 0.012, a + 0.012, y1, o.h, -d, d + 0.015, 0.006);
    let y = y1;
    for (const row of o.rows) {
      const yh = ((y1 - o.base) * row.h) / all, y0 = y - yh, n = row.doors ?? row.drawers ?? row.open ?? 1, q = o.w / n;
      if (row.open) {
        const c = m(o.inside ?? shade(o.color, -0.06), 0.8);
        p.b(c, -a, a, y0, y, -d, -d + 0.02); p.b(body, -a, a, y0, y0 + 0.022, -d, d);
        for (let i = 0; i <= n; i++) { const x = -a + q * i; p.b(body, Math.max(-a, x - 0.012), Math.min(a, x + 0.012), y0, y, -d, d); }
        if (row.books) for (let i = 0; i < n; i++) if (r() < row.books) books(p, -a + q * i + 0.03, -a + q * (i + 1) - 0.03 - r() * q * 0.35, y0 + 0.022, -0.02, Math.min(0.26, yh * 0.8), Math.min(0.18, o.d * 0.6), row.colors);
        else if (row.things) p.c(pick(row.things), 0.05, 0.035, Math.min(0.2, yh * 0.6), -a + q * (i + 0.5), y0 + 0.022, 0, 12);
      } else {
        p.b(body, -a, a, y0, y, -d, d - 0.018);
        for (let i = 0; i < n; i++) {
          const x0 = -a + q * i + 0.008, x1 = x0 + q - 0.016; front(p, o.face ?? shade(o.color, 0.015), x0, x1, y0 + 0.008, y - 0.008, d - 0.02, o.flat);
          if (row.glass) p.b(m(row.glass, 0.12), x0 + 0.05, x1 - 0.05, y0 + 0.06, y - 0.06, d - 0.004, d + 0.003);
          const doors = row.doors, right = i % 2 === 0, kx = doors ? (n === 1 ? x1 - 0.05 : right ? x1 - 0.045 : x0 + 0.045) : (x0 + x1) / 2, ky = doors ? (y > 1.4 ? y0 + 0.14 : y - 0.12) : (y0 + y) / 2;
          if (o.handle === 'pull') pull(p, kx, ky, d, doors ? 0.16 : Math.min(0.2, q * 0.4), o.pull, !!doors); else if (o.handle) knob(p, kx, ky, d + 0.014, o.pull);
        }
      }
      y = y0;
    }
    if (o.lamp) o.lamp(p);
  });
  P('shelves', { w: 0.9, d: 0.3, h: 1.9, color: W.black, rows: 5, cols: 1, back: true, fill: 0.8, colors: null, things: ['#c96f8f', '#5d8aa8', '#e0b64c', '#7aa36a', '#efe8dc'] }, (p, o) => {
    const a = o.w / 2, d = o.d / 2, c = m(o.color, 0.6), q = o.w / o.cols, yh = (o.h - 0.06) / o.rows;
    if (o.back) p.b(m(o.inside ?? shade(o.color, -0.03), 0.8), -a, a, 0.03, o.h, -d, -d + 0.012);
    for (let i = 0; i <= o.cols; i++) { const x = -a + q * i; p.b(c, Math.max(-a, x - 0.013), Math.min(a, x + 0.013), 0, o.h, -d, d); }
    for (let k = 0; k <= o.rows; k++) { const y = 0.04 + yh * k; p.b(c, -a, a, y - 0.022, y, -d, d); }
    for (let k = 0; k < o.rows; k++) for (let i = 0; i < o.cols; i++) {
      if (r() > o.fill) continue;
      const x0 = -a + q * i + 0.03, x1 = x0 + q - 0.06, y = 0.04 + yh * k;
      if (o.bins) p.b(pick(o.bins), x0 + 0.01, x1 - 0.01, y, y + yh * 0.62, -d + 0.03, d - 0.01, 0.015);
      else if (r() < (o.books ?? 0.6)) books(p, x0, x0 + (x1 - x0) * (0.5 + r() * 0.5), y, 0, Math.min(0.27, yh * 0.82), Math.min(0.19, o.d * 0.62), o.colors ?? undefined);
      else for (let j = 0; j < Math.max(1, Math.round((x1 - x0) / 0.24)); j++) { const s = 0.05 + r() * 0.045, x = x0 + 0.1 + j * 0.22; if (x + s > x1) break; r() < 0.5 ? p.b(pick(o.things), x - s, x + s, y, y + s * 2.2, -s, s, 0.02) : p.s(pick(o.things), s, x, y + s, 0.02); }
    }
  });
  P('arched', { w: 1.05, d: 0.42, h: 2.0, color: W.black, inside: '#b99a63' }, (p, o) => {          // a tall cabinet with a round head and glass doors
    const a = o.w / 2, d = o.d / 2, rise = 0.32, top = o.h - rise, pts = [[-a, 0], [a, 0], [a, top]];
    for (let i = 1; i < 12; i++) { const t = (Math.PI * i) / 12; pts.push([a * Math.cos(t), top + rise * Math.sin(t)]); } pts.push([-a, top]);
    const inner = pts.map(([x, y]) => [x * 0.9, 0.62 + (y - 0) * ((o.h - 0.07 - 0.62) / o.h)]);
    p.slab(m(o.color, 0.6), pts, -d, 0.02); p.slab(m(o.inside, 0.7), inner, -d + 0.02, 0.01);
    p.slab(m(o.color, 0.6), pts, d - 0.03, 0.03, undefined, inner.slice().reverse());
    for (const k of [-1, 1]) p.b(m(o.color, 0.6), k > 0 ? a - 0.02 : -a, k > 0 ? a : -a + 0.02, 0, top, -d, d);
    for (let i = 0; i < 8; i++) { const t0 = (Math.PI * i) / 8, t1 = (Math.PI * (i + 1)) / 8, A = [a * Math.cos(t0), top + rise * Math.sin(t0)], B = [a * Math.cos(t1), top + rise * Math.sin(t1)], L = Math.hypot(A[0] - B[0], A[1] - B[1]); const q = p.b(m(o.color, 0.6), -L / 2 - 0.01, L / 2 + 0.01, -0.02, 0, -d, d); q.position.set((A[0] + B[0]) / 2, (A[1] + B[1]) / 2 - 0.008, 0); q.rotation.z = Math.atan2(A[1] - B[1], A[0] - B[0]); }
    for (const y of [0.62, 1.0, 1.36]) { p.b(m(o.inside, 0.7), -a * 0.88, a * 0.88, y, y + 0.02, -d + 0.02, d - 0.04); for (const x of [-0.25, 0.02, 0.26]) p.c(pick(['#efe8dc', '#dcd2bf', '#b7a07a', '#d9c7b0']), 0.05, 0.035, 0.12 + r() * 0.08, x, y + 0.02, 0, 12); }
    p.b(m(o.color, 0.6), -0.012, 0.012, 0.62, o.h - 0.09, d - 0.02, d + 0.004); for (const y of [1.0, 1.36]) p.b(m(o.color, 0.6), -a * 0.9, a * 0.9, y - 0.008, y + 0.008, d - 0.02, d + 0.002);
    for (const k of [-1, 1]) { front(p, shade(o.color, 0.02), k > 0 ? 0.01 : -a + 0.03, k > 0 ? a - 0.03 : -0.01, 0.06, 0.56, d); knob(p, k * 0.05, 1.1, d + 0.012); knob(p, k * 0.05, 0.42, d + 0.026); }
  });
  /** Built in from the floor up: bays [{ w, kind: 'doors' | 'niche' | 'shelves', arch }] */
  P('builtin', { wall: true, d: 0.42, h: 2.3, color: '#4f3b3a', inside: '#2e2324', bays: [], pull: '#e6d6a8' }, (p, o) => {
    const wide = o.bays.reduce((s, b) => s + b.w, 0); let x = -wide / 2; const d = o.d, c = m(o.color, 0.4);
    p.b(c, -wide / 2 - 0.02, wide / 2 + 0.02, o.h, o.h + 0.09, 0, d + 0.05, 0.02); p.b(m(shade(o.color, -0.03), 0.5), -wide / 2, wide / 2, 0, 0.1, 0, d - 0.02);
    for (const b of o.bays) {
      const x1 = x + b.w;
      if (b.kind === 'doors') {
        p.b(c, x, x1, 0.1, o.h, 0, d - 0.02); const n = b.n ?? Math.max(1, Math.round(b.w / 0.5)), q = b.w / n;
        for (let i = 0; i < n; i++) for (const [y0, y1] of b.split ?? [[0.12, 1.14], [1.16, o.h - 0.02]]) { front(p, o.color, x + q * i + 0.01, x + q * (i + 1) - 0.01, y0, y1, d - 0.02); knob(p, i % 2 ? x + q * i + 0.05 : x + q * (i + 1) - 0.05, y0 < 1 ? y1 - 0.1 : y0 + 0.1, d + 0.014, o.pull); }
      } else {
        const low = b.low ?? 0.72, n = b.n ?? 2, q = b.w / n;
        p.b(c, x, x1, 0.1, low, 0, d - 0.02); for (let i = 0; i < n; i++) { front(p, o.color, x + q * i + 0.01, x + q * (i + 1) - 0.01, 0.12, low - 0.03, d - 0.02); knob(p, i % 2 ? x + q * i + 0.05 : x + q * (i + 1) - 0.05, low - 0.12, d + 0.014, o.pull); }
        p.b(c, x - 0.01, x1 + 0.01, low, low + 0.03, 0, d + 0.02); p.b(m(b.back ?? o.inside, 0.8), x, x1, low + 0.03, o.h, 0, 0.02);
        for (const s of [x, x1 - 0.04]) p.b(c, s, s + 0.04, low + 0.03, o.h, 0, d);
        const mid = (x + x1) / 2, top = o.h - 0.06;
        if (b.arch) for (const s of [-1, 1]) { const R0 = b.w / 2 - 0.04, rise = Math.min(R0, 0.5), pts = [[mid + s * R0, top + 0.06]]; for (let i = 0; i <= 10; i++) { const t = (Math.PI / 2) * (i / 10); pts.push([mid + s * R0 * Math.cos(t), top - rise + rise * Math.sin(t)]); } p.slab(c, s > 0 ? pts : pts.reverse(), d - 0.03, 0.03); } else p.b(c, x, x1, top, o.h, 0, d);
        const rows = b.rows ?? 3, step = ((b.arch ? top - 0.35 : top) - low - 0.03) / rows;
        for (let k = 0; k < rows; k++) { const y = low + 0.03 + step * k; if (k) p.b(c, x + 0.04, x1 - 0.04, y - 0.025, y, 0.02, d - 0.05); (b.fill ?? (() => {}))(p, x + 0.07, x1 - 0.07, y, k, step, d / 2); }
      }
      x = x1;
    }
  });
  R.toys = (p, x0, x1, y, step, z, colors) => { let x = x0; while (x < x1 - 0.12) { const w = 0.12 + r() * 0.16, h = Math.min(step * 0.75, 0.14 + r() * 0.2), c = pick(colors); if (x + w > x1) break; p.b(c, x, x + w, y, y + h * 0.7, z - 0.09, z + 0.09, 0.015); if (r() < 0.6) { const q = p.c(shade(c, 0.12), 0.001, w * 0.62, h * 0.34, x + w / 2, y + h * 0.7, z, 4); q.rotation.y = Math.PI / 4; } x += w + 0.05; } };
  P('rack', { w: 1.1, d: 0.45, h: 1.6, color: W.black, clothes: ['#33405a', '#d9d0c2', '#7b3f46', '#8d9a82', '#22252b', '#b9a58a'] }, (p, o) => {
    const a = o.w / 2; for (const k of [-1, 1]) { p.rod(o.color, [k * a, 0.04, -o.d / 2], [k * a, 0.04, o.d / 2], 0.014); p.rod(o.color, [k * a, 0, 0], [k * a, o.h, 0], 0.014); }
    p.rod(o.color, [-a, o.h, 0], [a, o.h, 0], 0.014); p.b(o.color, -a, a, 0.16, 0.18, -o.d / 2 + 0.04, o.d / 2 - 0.04);
    R.clothes(p, -a + 0.08, a - 0.12, o.h - 0.05, 0, o.clothes);
  });
  R.clothes = (p, x0, x1, top, z, colors, long = 0.85) => { let x = x0; while (x < x1) { const t = 0.05 + r() * 0.035, L = long * (0.7 + r() * 0.4); p.b(m(pick(colors), 0.95), x, x + t, top - L, top - 0.03, z - 0.2, z + 0.2, 0.02); x += t + 0.012; } };
  /** A closet's fittings along a wall: a rod with clothes, shelves, shoes. */
  P('closet', { w: 1.8, d: 0.5, h: 2.1, color: W.white, sections: ['hang', 'shelves', 'double'], clothes: ['#2d3650', '#e7e0d3', '#7f6a55', '#53616d', '#20242a', '#a5676b', '#c3b190'] }, (p, o) => {
    const a = o.w / 2, d = o.d / 2, q = o.w / o.sections.length, c = m(o.color, 0.7);
    p.b(c, -a, a, o.h - 0.32, o.h - 0.3, -d, d); for (let i = 0; i < Math.round(o.w / 0.4); i++) if (r() < 0.75) p.b(pick(['#c9b594', '#8c7a66', '#d9d3c8', '#5b6470']), -a + 0.05 + i * 0.4, -a + 0.05 + i * 0.4 + 0.3, o.h - 0.3, o.h - 0.3 + 0.12 + r() * 0.12, -d + 0.05, d - 0.05, 0.02);
    o.sections.forEach((kind, i) => {
      const x0 = -a + q * i, x1 = x0 + q; p.b(c, x0, x0 + 0.02, 0, o.h - 0.3, -d, d); if (i === o.sections.length - 1) p.b(c, x1 - 0.02, x1, 0, o.h - 0.3, -d, d);
      const rod = (y, long) => { p.rod(m(W.chrome, 0.3, 0.7), [x0 + 0.02, y, 0], [x1 - 0.02, y, 0], 0.013); R.clothes(p, x0 + 0.06, x1 - 0.1, y - 0.03, 0, o.clothes, long); };
      if (kind === 'hang') { rod(o.h - 0.4, 1.15); for (let k = 0; k < Math.floor(q / 0.24); k++) for (const s of [0, 0.1]) p.b(pick(['#2a2522', '#8a5a3a', '#c9c2b6', '#5a2f35']), x0 + 0.08 + k * 0.24 + s, x0 + 0.16 + k * 0.24 + s, 0, 0.09, -0.02, 0.24, 0.025); }
      if (kind === 'double') { rod(o.h - 0.4, 0.62); rod(0.98, 0.62); }
      if (kind === 'shelves') for (let k = 0; k < 6; k++) { const y = 0.08 + k * ((o.h - 0.5) / 6); p.b(c, x0, x1, y - 0.02, y, -d, d); if (k < 5 && r() < 0.95) { const n = Math.max(1, Math.floor(q / 0.34)); for (let j = 0; j < n; j++) for (let s = 0; s < 1 + Math.floor(r() * 3); s++) p.b(pick(o.clothes), x0 + 0.05 + j * 0.33, x0 + 0.32 + j * 0.33, y + s * 0.055, y + 0.05 + s * 0.055, -0.16, 0.18, 0.02); } }
      if (kind === 'drawers') { p.b(c, x0, x1, 0, 0.9, -d, d - 0.02); for (let k = 0; k < 4; k++) { front(p, o.color, x0 + 0.03, x1 - 0.03, 0.06 + k * 0.21, 0.25 + k * 0.21, d - 0.02); knob(p, (x0 + x1) / 2, 0.155 + k * 0.21, d + 0.012, W.chrome); } rod(o.h - 0.4, 0.6); }
    });
  });

  // ---------------------------------------------------------------- beds
  P('bed', { w: 1.6, d: 2.1, frame: W.walnut, sheet: '#f3efe6', duvet: '#8d7a86', pillows: ['#f6f2ea', '#f6f2ea'], cushions: [], head: 1.15, throw: null, headboard: 'panel' }, (p, o) => {
    const a = o.w / 2, d = o.d / 2, f = m(o.frame, 0.6), back = o.headboard === 'none' ? 0 : 0.07;
    p.b(f, -a, a, 0.1, 0.32, -d + back, d, 0.02); legs(p, f, o.w, o.d, 0.12, 0.07, 0.05);
    p.b(m(o.sheet, 0.95), -a + 0.03, a - 0.03, 0.3, 0.55, -d + back + 0.01, d - 0.03, 0.07);
    p.b(m(o.duvet, 0.96), -a - 0.02, a + 0.02, 0.3, 0.6, -d + 0.68, d - 0.005, 0.07); p.b(m(shade(o.duvet, 0.07), 0.96), -a - 0.022, a + 0.022, 0.4, 0.612, -d + 0.6, -d + 0.84, 0.05);
    if (o.headboard === 'panel') { p.b(f, -a, a, 0.1, o.head, -d, -d + back, 0.02); for (let i = 0; i < 3; i++) p.b(m(shade(o.frame, 0.03), 0.6), -a + 0.08 + (i * (o.w - 0.1)) / 3, -a - 0.02 + ((i + 1) * (o.w - 0.1)) / 3, 0.62, o.head - 0.08, -d + back - 0.005, -d + back + 0.012); }
    if (o.headboard === 'soft') { p.b(m(o.frame, 0.95), -a - 0.03, a + 0.03, 0.1, o.head, -d, -d + 0.1, 0.05); for (let i = 1; i < 6; i++) p.b(m(shade(o.frame, -0.05), 0.95), -a + (o.w * i) / 6 - 0.005, -a + (o.w * i) / 6 + 0.005, 0.5, o.head - 0.05, -d + 0.09, -d + 0.106); }
    if (o.posts) for (const sx of [-1, 1]) for (const sz of [-1, 1]) { p.c(f, 0.03, 0.045, sz < 0 ? 1.75 : o.posts, sx * (a - 0.03), 0, sz * (d - 0.04), 12); p.s(f, 0.05, sx * (a - 0.03), (sz < 0 ? 1.75 : o.posts) + 0.03, sz * (d - 0.04)); }
    if (o.foot) p.b(f, -a, a, 0.1, o.foot, d - 0.05, d + 0.01, 0.015);
    const n = o.pillows.length; o.pillows.forEach((c, i) => { const q = (o.w - 0.12) / n, x = -a + 0.06 + q * i; const b = p.b(m(c, 0.96), x + 0.02, x + q - 0.02, 0.56, 0.72, -d + back + 0.04, -d + back + 0.44, 0.07); b.rotation.x = 0.3; });
    o.cushions.forEach((c, i, all) => { const x = (i - (all.length - 1) / 2) * 0.42; const b = p.b(m(c, 0.96), x - 0.19, x + 0.19, 0.6, 0.94, -d + 0.5, -d + 0.61, 0.055); b.rotation.x = -0.32; });
    if (o.throw) p.b(m(o.throw, 0.98), -a - 0.03, a + 0.03, 0.32, 0.622, d - 0.62, d - 0.2, 0.05);
  });

  // ---------------------------------------------------------------- lamps: `dev` names the device they belong to
  const glow = (o, y, more) => { const a = o.dir === undefined ? 0 : typeof o.dir === 'number' ? (o.dir * Math.PI) / 180 : { s: 0, e: Math.PI / 2, n: Math.PI, w: -Math.PI / 2 }[o.dir], f = more?.out ?? 0; R.shine(o.dev, o.x + Math.sin(a) * f, (o.y ?? 0) + y, o.z + Math.cos(a) * f, { ...more, ...(o.light ?? {}) }); };
  const plain = (o) => ({ bulb: m('#efe2c8', 0.8), shade: m(o.shade ?? '#efe2c8', 0.9) });
  P('lamp', { h: 0.62, base: W.brass, body: null, w: 0.34 }, (p, o, dev) => {        // a table lamp
    const L = dev ?? plain(o), h = o.h, sh = h * 0.42, n = o.dev;
    p.c(m(o.base, 0.45, o.metal ?? 0.3), o.w * 0.24, o.w * 0.27, 0.022, 0, 0, 0, 20);
    if (o.body) { p.s(m(o.body, 0.3), o.w * 0.3, 0, h * 0.27, 0, undefined, 1.25); p.c(m(o.base, 0.45, 0.4), 0.012, 0.012, h * 0.3, 0, h * 0.42, 0, 8); } else { p.c(m(o.base, 0.45, o.metal ?? 0.3), 0.014, 0.022, h - sh * 0.6, 0, 0.02, 0, 10); p.s(m(o.base, 0.45, o.metal ?? 0.3), 0.04, 0, h * 0.24, 0); }
    p.s(L.bulb, 0.04, 0, h - sh * 0.55, 0, `${n}_bulb`); p.c(L.shade, o.w * (o.cone ?? 0.36), o.w / 2, sh, 0, h - sh, 0, 24, `${n}_shade`, true);
    if (dev) glow(o, h - sh * 0.4, { power: 2, reach: 2.8, pool: 1.3 });
  });
  P('floorlamp', { h: 1.62, base: W.black, w: 0.42 }, (p, o, dev) => {
    const L = dev ?? plain(o), n = o.dev; p.c(m(o.base, 0.5, 0.3), 0.14, 0.15, 0.025, 0, 0, 0, 24); p.c(m(o.base, 0.5, 0.3), 0.013, 0.013, o.h - 0.1, 0, 0.02, 0, 8);
    if (o.up) { p.c(L.shade, 0.17, 0.05, 0.13, 0, o.h - 0.13, 0, 24, `${n}_shade`, true); p.s(L.bulb, 0.045, 0, o.h - 0.06, 0, `${n}_bulb`); } else { p.c(L.shade, o.w * 0.34, o.w / 2, 0.28, 0, o.h - 0.28, 0, 24, `${n}_shade`, true); p.s(L.bulb, 0.045, 0, o.h - 0.16, 0, `${n}_bulb`); }
    if (dev) glow(o, o.h - 0.12, { power: 2.6, reach: 3.6, pool: 1.7 });
  });
  P('sconce', { wall: true, y: 1.6, metal: W.brass, arms: 1, up: true }, (p, o, dev) => {
    const L = dev ?? plain(o), n = o.dev, c = m(o.metal, 0.4, 0.5); p.b(c, -0.05, 0.05, -0.09, 0.09, 0, 0.02, 0.01);
    for (let i = 0; i < o.arms; i++) { const x = o.arms === 1 ? 0 : (i - (o.arms - 1) / 2) * 0.22; p.rod(c, [x * 0.2, -0.02, 0.015], [x, -0.02, 0.11], 0.009); if (o.capsule) p.b(L.shade, x - 0.05, x + 0.05, -0.02, 0.14, 0.06, 0.16, 0.045, `${n}_shade`); else p.c(L.shade, 0.045, 0.07, 0.13, x, 0, 0.11, 16, `${n}_shade`, true); p.s(L.bulb, 0.028, x, 0.055, 0.11, `${n}_bulb`); }
    if (dev) glow(o, 0.06, { power: 1.4, reach: 2.4, pool: 0, out: 0.2 });
  });
  P('vanitylight', { wall: true, y: 2.0, w: 0.6, n: 3, metal: W.black }, (p, o, dev) => {
    const L = dev ?? plain(o); p.b(m(o.metal, 0.4, 0.4), -o.w / 2, o.w / 2, -0.03, 0.03, 0, 0.035, 0.008);
    for (let i = 0; i < o.n; i++) { const x = (i - (o.n - 1) / 2) * (o.w / o.n); p.c(L.shade, 0.045, 0.06, 0.13, x, -0.15, 0.09, 16, `${o.dev}_shade`, true); p.s(L.bulb, 0.03, x, -0.09, 0.09, `${o.dev}_bulb`); p.rod(m(o.metal, 0.4, 0.4), [x, 0, 0.03], [x, -0.02, 0.09], 0.01); }
    if (dev) glow(o, -0.1, { power: 2.2, reach: 3, pool: 0, out: 0.25 });
  });
  P('chandelier', { w: 0.8, y: 1.75, arms: 6, metal: W.brass, drop: 0.5, shades: true, crystal: null }, (p, o, dev) => {
    const L = dev ?? plain(o), c = m(o.metal, 0.35, 0.6), n = o.dev, q = o.w / 2; p.c(c, 0.01, 0.01, o.drop, 0, 0.18, 0, 8); p.c(c, 0.06, 0.06, 0.02, 0, 0.18 + o.drop, 0, 20);
    p.s(c, 0.055, 0, 0.02, 0); p.c(c, 0.02, 0.035, 0.2, 0, 0, 0, 12);
    for (let i = 0; i < o.arms; i++) { const a = (i * 2 * Math.PI) / o.arms, X = Math.cos(a), Z = Math.sin(a); p.rod(c, [X * 0.03, 0.03, Z * 0.03], [X * q * 0.6, -0.05, Z * q * 0.6], 0.009); p.rod(c, [X * q * 0.6, -0.05, Z * q * 0.6], [X * q, 0.05, Z * q], 0.009); p.c(m('#f2ead8', 0.8), 0.012, 0.012, 0.07, X * q, 0.05, Z * q, 8); if (o.shades) p.c(L.shade, 0.035, 0.065, 0.1, X * q, 0.1, Z * q, 14, `${n}_shade`, true); p.s(L.bulb, 0.026, X * q, 0.14, Z * q, `${n}_bulb`, 1.4); if (o.crystal) for (const t of [0.62, 0.85]) p.s(m(o.crystal, 0.1, 0.2), 0.02, X * q * t, -0.08 + (t - 0.6) * 0.2, Z * q * t); }
    if (o.crystal) { p.t(m(o.crystal, 0.1, 0.2), q * 0.45, 0.016, 0, -0.06, 0).rotation.x = Math.PI / 2; p.s(m(o.crystal, 0.1, 0.2), 0.05, 0, -0.12, 0); }
    if (dev) glow(o, 0.02, { power: 5, reach: 5.5, pool: 2.4 });
  });
  P('drum', { w: 0.45, y: 2.0, h: 0.2, drop: 0.25, crystal: null, metal: W.chrome }, (p, o, dev) => {            // a drum or pendant
    const L = dev ?? plain(o), c = m(o.metal, 0.35, 0.6), n = o.dev; p.c(c, 0.009, 0.009, o.drop, 0, o.h, 0, 8); p.c(c, 0.06, 0.06, 0.02, 0, o.h + o.drop, 0, 20);
    p.c(L.shade, o.w * (o.cone ?? 0.5), o.w / 2, o.h, 0, 0, 0, 28, `${n}_shade`, true); p.s(L.bulb, 0.05, 0, o.h * 0.45, 0, `${n}_bulb`); if (o.metalrim ?? true) { p.t(c, o.w / 2, 0.008, 0, 0, 0).rotation.x = Math.PI / 2; }
    if (o.crystal) for (let i = 0; i < 14; i++) { const a = (i * Math.PI) / 7; p.c(m(o.crystal, 0.1, 0.2), 0.012, 0.004, 0.09, Math.cos(a) * o.w * 0.36, -0.08, Math.sin(a) * o.w * 0.36, 6); }
    if (dev) glow(o, 0, { power: 3.6, reach: 4.5, pool: 2 });
  });
  P('flush', { w: 0.36, y: 2.4, metal: W.brass }, (p, o, dev) => { const L = dev ?? plain(o); p.c(m(o.metal, 0.4, 0.5), o.w * 0.3, o.w * 0.3, 0.03, 0, 0.05, 0, 24); p.s(L.shade, o.w / 2, 0, 0.05, 0, `${o.dev}_shade`, 0.45); p.s(L.bulb, 0.05, 0, 0.02, 0, `${o.dev}_bulb`); if (dev) glow(o, -0.12, { power: 3.4, reach: 4.5, pool: 2 }); });
  /** Lights set in the ceiling: spots [[x, z], …]. Nothing holds them up in a house without a ceiling, so only their light shows on the tablets (the device's name says downlight). */
  R.downlights = (dev, spots, { y = R.H - 0.04, ...more } = {}) => spots.forEach(([x, z]) => {
    if (!R.wallTarget) put('can', { x, z, y, dev }, (p, lamp) => { p.c(m('#f4f0e6', 0.6), 0.085, 0.085, 0.02, 0, 0.004, 0, 24); p.c(lamp.bulb, 0.06, 0.06, 0.01, 0, -0.004, 0, 20, `${dev}_bulb`); });
    R.shine(dev, x, y - 0.05, z, { power: 7 / Math.sqrt(spots.length + 1), reach: 4, pool: 1.5, ...more });
  });
  P('fan', { w: 1.32, y: 2.12, blades: 5, color: W.dark, metal: W.black, drop: 0.24 }, (p, o, dev) => {
    const c = m(o.metal, 0.4, 0.4), n = o.dev; p.c(c, 0.015, 0.015, o.drop, 0, 0.12, 0, 8); p.c(c, 0.07, 0.07, 0.03, 0, 0.12 + o.drop, 0, 20); p.c(c, 0.1, 0.12, 0.13, 0, 0, 0, 24);
    for (let i = 0; i < o.blades; i++) p.sub(0, 0.06, 0, (360 * i) / o.blades + 12, (q) => { q.b(c, 0.1, 0.2, 0, 0.012, -0.02, 0.02); const b = q.b(m(o.color, 0.55), 0.17, o.w / 2, 0, 0.012, -0.065, 0.065, 0.005); b.rotation.x = 0.16; });
    const L = dev ?? plain(o); if (o.light !== false) { p.s(L.shade, 0.11, 0, -0.02, 0, `${n}_shade`, 0.6); p.s(L.bulb, 0.045, 0, -0.04, 0, `${n}_bulb`); if (dev) glow({ ...o, light: undefined }, -0.18, { power: 4, reach: 5, pool: 2.2 }); }
  });

  // ---------------------------------------------------------------- hearths, screens, music
  P('mantel', { w: 1.6, d: 0.35, h: 1.25, color: W.white, stone: '#9a938a', fire: '#17161a', box: 0.8, dev: null }, (p, o) => {
    const a = o.w / 2, d = o.d / 2, c = m(o.color, 0.5), b = o.box / 2, by = o.boxh ?? 0.68, leg = o.leg ?? 0.2;
    p.b(m(o.stone, 0.4), -a + leg - 0.02, a - leg + 0.02, 0, o.h - 0.24, -d, d - 0.05); p.b(m(o.fire, 0.95), -b, b, 0.02, by, d - 0.06, d - 0.042);
    for (const k of [-1, 1]) { p.b(c, k > 0 ? a - leg : -a, k > 0 ? a : -a + leg, 0, o.h - 0.2, -d, d); p.b(m(shade(o.color, -0.03), 0.5), k * (a - leg / 2) - leg * 0.3, k * (a - leg / 2) + leg * 0.3, 0.16, o.h - 0.34, d - 0.004, d + 0.012); p.b(c, k > 0 ? a - leg - 0.015 : -a - 0.015, k > 0 ? a + 0.015 : -a + leg + 0.015, 0, 0.12, -d, d + 0.018); }
    p.b(c, -a, a, o.h - 0.26, o.h - 0.05, -d, d); p.b(m(shade(o.color, -0.03), 0.5), -a + leg + 0.05, a - leg - 0.05, o.h - 0.22, o.h - 0.1, d - 0.004, d + 0.01);
    p.b(c, -a - 0.05, a + 0.05, o.h - 0.05, o.h, -d, d + 0.07, 0.01); if (o.hearth) p.b(m(o.hearth, 0.5), -a - 0.02, a + 0.02, 0, 0.03, d, d + 0.42);
    for (let i = 0; i < 3; i++) p.rod('#4a3325', [-0.2, 0.08 + i * 0.045, d - 0.02 - (i % 2) * 0.01], [0.2, 0.1 + i * 0.04, d - 0.02], 0.03);
    if (o.screen) { for (const [x, t] of [[-b * 0.86, 24], [0, 0], [b * 0.86, -24]]) p.sub(x, 0, d + 0.2, t, (q) => { const g = m(o.screen, 0.4, 0.6), s = b * 0.46; q.b(m('#3a3228', 0.8), -s, s, 0.04, 0.68, -0.004, 0.004); q.b(g, -s, s, 0.02, 0.045, -0.01, 0.01); q.b(g, -s, s, 0.68, 0.705, -0.01, 0.01); q.b(g, -s, -s + 0.016, 0.02, 0.7, -0.01, 0.01); q.b(g, s - 0.016, s, 0.02, 0.7, -0.01, 0.01); }); }
  });
  P('tv', { wall: true, w: 1.25, h: 0.72, y: 1.45 }, (p, o) => { p.b(m('#141416', 0.3), -o.w / 2, o.w / 2, -o.h / 2, o.h / 2, 0.02, 0.055, 0.008); p.b(m('#1d232c', 0.08, 0.2), -o.w / 2 + 0.014, o.w / 2 - 0.014, -o.h / 2 + 0.014, o.h / 2 - 0.014, 0.05, 0.058); });
  P('screen', { w: 0.62, h: 0.36, y: 0.75, glow: '#26384a' }, (p, o) => { p.b(W.black, -0.11, 0.11, 0, 0.012, -0.08, 0.08); p.b(W.black, -0.02, 0.02, 0, 0.2, -0.03, -0.01); p.b(W.black, -o.w / 2, o.w / 2, 0.12, 0.12 + o.h, -0.015, 0.012, 0.006); p.b(m(o.glow, 0.15), -o.w / 2 + 0.012, o.w / 2 - 0.012, 0.132, 0.108 + o.h, 0.008, 0.015); });
  P('keyboard', { y: 0.75, color: '#2a2b2e' }, (p, o) => { p.b(o.color, -0.21, 0.21, 0, 0.018, -0.065, 0.065, 0.005); p.b(shade(o.color, 0.08), -0.2, 0.2, 0.016, 0.022, -0.055, 0.055); p.b(o.color, 0.27, 0.33, 0, 0.025, -0.045, 0.045, 0.012); });

  // ---------------------------------------------------------------- bathrooms
  P('vanity', { w: 1.1, d: 0.55, h: 0.86, color: W.espresso, top: '#f2f0ea', pull: W.chrome, basins: 1, doors: 2, drawers: 0, handle: 'pull' }, (p, o) => {
    const a = o.w / 2, d = o.d / 2; p.b(m(shade(o.color, -0.03), 0.7), -a + 0.02, a - 0.02, 0, 0.09, -d, d - 0.06); p.b(m(o.color, 0.5), -a, a, 0.09, o.h - 0.035, -d, d - 0.018);
    p.b(m(o.top, 0.2), -a - 0.01, a + 0.01, o.h - 0.035, o.h, -d, d + 0.012, 0.006); p.b(m(o.top, 0.2), -a - 0.01, a + 0.01, o.h, o.h + 0.08, -d, -d + 0.018);
    const n = o.doors + o.drawers, q = o.w / n; let x = -a;
    for (let i = 0; i < n; i++) { const isD = o.drawers && i >= Math.floor(o.doors / 2) && i < Math.floor(o.doors / 2) + o.drawers; if (isD) for (let k = 0; k < 3; k++) { const y0 = 0.11 + k * 0.235; front(p, o.color, x + 0.008, x + q - 0.008, y0, y0 + 0.225, d - 0.02); pull(p, x + q / 2, y0 + 0.13, d, Math.min(0.16, q * 0.5), o.pull); } else { front(p, o.color, x + 0.008, x + q - 0.008, 0.11, o.h - 0.05, d - 0.02); pull(p, i % 2 ? x + 0.055 : x + q - 0.055, 0.6, d, 0.15, o.pull, true); } x += q; }
    for (let i = 0; i < o.basins; i++) { const c = o.basins === 1 ? o.basin ?? 0 : (i - (o.basins - 1) / 2) * (o.w / o.basins); const b = p.c(m('#ffffff', 0.15), 0.2, 0.16, 0.012, c, o.h - 0.004, 0.02, 28); b.scale.z = 0.72; const e = p.c(m('#d5d9da', 0.2), 0.165, 0.12, 0.004, c, o.h + 0.007, 0.02, 28); e.scale.z = 0.72; const f = m(o.tap ?? o.pull, 0.25, 0.7); p.c(f, 0.013, 0.016, 0.16, c, o.h, -d + 0.1, 10); p.rod(f, [c, o.h + 0.155, -d + 0.1], [c, o.h + 0.13, -d + 0.22], 0.011); for (const s of [-0.09, 0.09]) p.c(f, 0.012, 0.016, 0.05, c + s, o.h, -d + 0.1, 8); }
  });
  P('toilet', { w: 0.42, d: 0.7 }, (p, o) => { const c = m('#f6f6f3', 0.2), d = o.d / 2; p.b(c, -0.21, 0.21, 0.38, 0.76, -d, -d + 0.2, 0.03); p.b(c, -0.22, 0.22, 0.75, 0.79, -d - 0.005, -d + 0.215, 0.015); p.c(c, 0.15, 0.11, 0.36, 0, 0, -0.02, 20).scale.z = 1.4; const b = p.c(c, 0.19, 0.15, 0.08, 0, 0.34, 0.06, 26); b.scale.z = 1.32; const l = p.c(m('#fbfbf8', 0.25), 0.195, 0.195, 0.03, 0, 0.42, 0.06, 26); l.scale.z = 1.32; p.b(m(W.chrome, 0.3, 0.7), -0.17, -0.11, 0.68, 0.7, -d + 0.2, -d + 0.22); });
  P('tub', { w: 1.65, d: 0.75, h: 0.54, color: '#f6f6f3' }, (p, o) => {
    const c = m(o.color, 0.2), a = o.w / 2, d = o.d / 2; if (o.standing) { const u = p.c(c, 0.5, 0.42, o.h, 0, 0, 0, 40); u.scale.set(o.w, 1, o.d); const i = p.c(m('#dfe9ec', 0.15), 0.44, 0.44, 0.01, 0, o.h - 0.004, 0, 40); i.scale.set(o.w, 1, o.d); const f = m(o.tap ?? W.chrome, 0.25, 0.7); p.c(f, 0.018, 0.018, 0.92, o.tapx ?? 0, 0, -d - 0.1, 10); p.rod(f, [o.tapx ?? 0, 0.9, -d - 0.1], [o.tapx ?? 0, 0.86, -d + 0.12], 0.014); return; }
    p.b(c, -a, a, 0, o.h, d - 0.09, d, 0.02); p.b(c, -a, a, 0, o.h, -d, -d + 0.07); p.b(c, -a, -a + 0.09, 0, o.h, -d, d); p.b(c, a - 0.09, a, 0, o.h, -d, d); p.b(m('#dfe9ec', 0.15), -a + 0.08, a - 0.08, 0.02, 0.16, -d + 0.06, d - 0.08);
    const f = m(o.tap ?? W.chrome, 0.25, 0.7), s = o.end ?? 1; p.rod(f, [s * (a - 0.02), o.h + 0.12, 0], [s * (a - 0.16), o.h + 0.1, 0], 0.018);
  });
  /** Tiles on a wall, as thin courses: { w, h, y, color, tile: [w, h] } */
  P('tiles', { wall: true, w: 1.5, h: 2, y: 0, color: '#3f6a62', tile: [0.3, 0.1], tones: 4, stagger: 0.5, t: 0.014 }, (p, o) => {
    const [tw, th] = o.tile, rows = Math.round(o.h / th), hh = o.h / rows, cols = Math.max(1, Math.round(o.w / tw)), ww = o.w / cols, set = Array.from({ length: o.tones }, (_, i) => m(shade(o.color, (i - o.tones / 2) * 0.014), 0.25));
    p.b(m(shade(o.color, 0.05), 0.8), -o.w / 2, o.w / 2, 0, o.h, 0, o.t * 0.6);
    for (let k = 0; k < rows; k++) { const off = k % 2 ? ww * o.stagger : 0; for (let i = -1; i <= cols; i++) { const x0 = Math.max(-o.w / 2, -o.w / 2 + i * ww + off + 0.003), x1 = Math.min(o.w / 2, -o.w / 2 + (i + 1) * ww + off - 0.003); if (x1 - x0 > 0.02) p.b(pick(set), x0, x1, k * hh + 0.003, (k + 1) * hh - 0.003, 0.002, o.t); } }
  });
  P('showerset', { wall: true, metal: W.black, y: 0 }, (p, o) => { const f = m(o.metal, 0.35, 0.5); p.rod(f, [0, 2.05, 0], [0, 2.0, 0.28], 0.012); p.c(f, 0.1, 0.1, 0.018, 0, 1.97, 0.3, 24); p.c(f, 0.045, 0.045, 0.02, 0, 1.1, 0.012, 20).rotation.x = Math.PI / 2; p.rod(f, [0.18, 1.0, 0.04], [0.18, 1.7, 0.04], 0.01); p.b(f, 0.15, 0.21, 1.55, 1.75, 0.03, 0.08, 0.02); });
  P('glasswall', { w: 0.9, h: 2.0, y: 0, metal: W.black }, (p, o) => { const f = m(o.metal, 0.35, 0.5); p.b(f, -o.w / 2, o.w / 2, 0, 0.03, -0.012, 0.012); p.b(f, -o.w / 2, o.w / 2, o.h - 0.025, o.h, -0.012, 0.012); for (const k of [-1, 1]) p.b(f, k * o.w / 2 - 0.012, k * o.w / 2 + 0.012, 0, o.h, -0.012, 0.012); if (!R.wallTarget) p.b(R.glassMat ??= new THREE.MeshStandardMaterial({ color: '#cfe2e8', transparent: true, opacity: 0.18, roughness: 0.05 }), -o.w / 2, o.w / 2, 0.03, o.h - 0.02, -0.004, 0.004, 0, 'glass_shower'); });
  P('towel', { wall: true, y: 1.15, w: 0.55, color: '#8a9a72', metal: W.brass }, (p, o) => { p.rod(m(o.metal, 0.35, 0.6), [-o.w / 2, 0, 0.07], [o.w / 2, 0, 0.07], 0.011); for (const k of [-1, 1]) p.rod(m(o.metal, 0.35, 0.6), [k * o.w / 2, 0, 0], [k * o.w / 2, 0, 0.07], 0.011); p.b(m(o.color, 0.98), -o.w * 0.38, o.w * 0.38, -0.48, 0.02, 0.05, 0.1, 0.02); });
  P('basket', { w: 0.36, h: 0.36, color: '#b08d5e' }, (p, o) => { p.c(m(o.color, 0.9), o.w / 2, o.w * 0.42, o.h, 0, 0, 0, 20); p.c(m(shade(o.color, -0.08), 0.95), o.w * 0.45, o.w * 0.45, 0.01, 0, o.h - 0.004, 0, 20); if (o.fill) p.s(m(o.fill, 0.98), o.w * 0.42, 0, o.h - 0.02, 0, undefined, 0.45); });

  // ---------------------------------------------------------------- stairs
  /** Rises along its own +z from the front: steps, rise and tread; `rail` 'left', 'right' or 'both'. */
  P('stairs', { w: 1.0, n: 13, rise: 0.19, run: 0.25, tread: W.dark, riser: '#ece5d8', rail: 'right', post: W.white, bars: W.black, top: 99 }, (p, o) => {
    const a = o.w / 2, L = o.n * o.run, z0 = L / 2, tr = m(o.tread, 0.5), ri = m(o.riser, 0.7);
    for (let i = 0; i < o.n; i++) { const y = o.rise * (i + 1), z = z0 - o.run * i; if (y > o.top) break; p.b(ri, -a, a, 0, y - 0.03, z - o.run, z); p.b(tr, -a - 0.015, a + 0.015, y - 0.032, y, z - o.run, z + 0.025, 0.008); if (o.carpet) p.b(m(o.carpet, 0.98), -a * 0.62, a * 0.62, y - 0.001, y + 0.008, z - o.run, z + 0.027); }
    const N = Math.min(o.n, Math.floor(o.top / o.rise)), sides = o.rail === 'both' ? [-1, 1] : o.rail === 'left' ? [-1] : o.rail === 'right' ? [1] : [];
    for (const s of sides) { const x = s * (a - 0.03); for (let i = 0; i < N; i++) for (const t of [0.3, 0.75]) { const y = o.rise * (i + 1), z = z0 - o.run * (i + t); p.b(m(o.bars, 0.5), x - 0.008, x + 0.008, y, y + 0.82 + (t - 0.3) * o.rise * 0.9, z - 0.008, z + 0.008); } p.rod(tr, [x, o.rise + 0.86, z0 - 0.02], [x, o.rise * N + 0.92, z0 - o.run * N + 0.05], 0.028); p.b(m(o.post, 0.5), x - 0.045, x + 0.045, 0, 1.12, z0 - 0.02, z0 + 0.07); p.b(m(o.post, 0.5), x - 0.06, x + 0.06, 1.12, 1.16, z0 - 0.035, z0 + 0.085); p.s(m(o.post, 0.5), 0.05, x, 1.2, z0 + 0.025); }
  });

  // ---------------------------------------------------------------- small things
  P('plant', { w: 0.7, h: 1.5, pot: '#e6ddcf', leaf: W.green, potw: 0.3 }, (p, o) => {
    p.c(m(o.pot, 0.6), o.potw / 2, o.potw * 0.38, 0.3, 0, 0, 0, 20); p.c('#3a2a1e', o.potw * 0.44, o.potw * 0.44, 0.01, 0, 0.285, 0, 16);
    const n = Math.round(9 + o.w * 14); for (let i = 0; i < n; i++) { const a = i * 2.4, t = (i + 1) / n, q = (o.w / 2) * (0.45 + 0.55 * r()), y = 0.45 + (o.h - 0.55) * t, X = Math.cos(a) * q, Z = Math.sin(a) * q; p.rod('#5a4a30', [0, 0.28 + (y - 0.28) * 0.35, 0], [X * 0.8, y, Z * 0.8], 0.008); const l = p.s(m(shade(o.leaf, (r() - 0.5) * 0.08), 0.8), 0.1 + r() * 0.05, X * 0.95, y, Z * 0.95); l.scale.set(1.25, 0.28, 0.75); l.rotation.set((r() - 0.5) * 0.9, -a, (r() - 0.5) * 0.9 - 0.3); }
  });
  P('vase', { h: 0.26, color: '#c9d2cf', flowers: null, leaf: '#6f8a5c' }, (p, o) => { p.c(m(o.color, 0.3), o.h * 0.16, o.h * 0.24, o.h, 0, 0, 0, 16); if (o.flowers) for (let i = 0; i < 11; i++) { const a = i * 2.4, q = o.h * (0.2 + 0.35 * r()), y = o.h * (1.25 + r() * 0.65); p.rod(o.leaf, [0, o.h * 0.9, 0], [Math.cos(a) * q, y, Math.sin(a) * q], 0.004); p.s(pick(o.flowers), o.h * 0.13, Math.cos(a) * q, y, Math.sin(a) * q); } });
  P('stack', { n: 3 }, (p, o) => { let y = 0; for (let i = 0; i < o.n; i++) p.sub(0, y, 0, (r() - 0.5) * 30, (q) => { q.b(pick(BOOKS), -0.13, 0.13, 0, 0.032, -0.09, 0.09); y += 0.033; }); });
  P('bowl', { w: 0.28, color: '#d8c7a8', fill: null }, (p, o) => { p.c(m(o.color, 0.5), o.w / 2, o.w * 0.25, 0.09, 0, 0, 0, 24); if (o.fill) for (let i = 0; i < 6; i++) p.s(o.fill, 0.045, Math.cos(i * 1.05) * o.w * 0.25, 0.1, Math.sin(i * 1.05) * o.w * 0.25); });
  P('hooks', { wall: true, y: 1.65, w: 1.0, color: W.white, coats: ['#33405a', '#a6493f', '#6f7a55', '#22252b'], n: 5 }, (p, o) => { p.b(m(o.color, 0.6), -o.w / 2, o.w / 2, -0.06, 0.06, 0, 0.022); for (let i = 0; i < o.n; i++) { const x = -o.w / 2 + (o.w * (i + 0.5)) / o.n; p.rod(W.black, [x, 0, 0.02], [x, 0.02, 0.07], 0.008); if (o.coats[i]) p.b(m(o.coats[i], 0.97), x - 0.11, x + 0.11, -0.72 - r() * 0.15, -0.02, 0.03, 0.15, 0.05); } });
  P('shoes', { w: 0.8, d: 0.3, h: 0.5, color: W.walnut, rows: 3 }, (p, o) => { const a = o.w / 2, d = o.d / 2; for (const k of [-1, 1]) p.b(o.color, k > 0 ? a - 0.02 : -a, k > 0 ? a : -a + 0.02, 0, o.h, -d, d); for (let i = 0; i < o.rows; i++) { const y = 0.06 + (i * (o.h - 0.08)) / (o.rows - 1); p.b(o.color, -a, a, y - 0.015, y, -d, d); for (let x = -a + 0.08; x < a - 0.14; x += 0.24) if (r() < 0.8) { const c = pick(['#2a2522', '#e9e4da', '#b2574a', '#4d6a86', '#8a6a48']); for (const s of [0, 0.09]) p.b(c, x + s, x + s + 0.075, y, y + 0.075, -d + 0.03, d - 0.01, 0.025); } } });
  P('cattree', { h: 1.5, color: '#b9a88f', post: '#c9b48e' }, (p, o) => { p.b(m(o.color, 0.98), -0.28, 0.28, 0, 0.05, -0.22, 0.22, 0.015); p.c(o.post, 0.045, 0.045, o.h - 0.1, -0.14, 0.05, -0.08, 14); p.c(o.post, 0.045, 0.045, 0.75, 0.16, 0.05, 0.08, 14); p.b(m(o.color, 0.98), 0, 0.32, 0.78, 0.83, -0.08, 0.24, 0.02); p.b(m(o.color, 0.98), -0.3, 0.04, 0.42, 0.72, -0.24, 0.1, 0.03); p.c('#3a3028', 0.08, 0.08, 0.01, 0, 0, 0, 18).rotation.x = Math.PI / 2; p.g.children.at(-1).position.set(-0.13, 0.57, 0.1); p.b(m(o.color, 0.98), -0.32, 0.04, o.h - 0.07, o.h, -0.26, 0.1, 0.03); p.t(m(shade(o.color, 0.05), 0.98), 0.14, 0.04, -0.14, o.h, -0.08).rotation.x = Math.PI / 2; });
  P('standfan', { h: 1.2, color: '#e9e8e4' }, (p, o) => { const c = m(o.color, 0.5); p.c(c, 0.18, 0.2, 0.03, 0, 0, 0, 24); p.c(c, 0.014, 0.018, o.h - 0.2, 0, 0.03, 0, 10); const t = p.t(c, 0.2, 0.012, 0, o.h, 0.05); for (const a of [0, 60, 120]) p.rod(c, [-0.2 * Math.cos((a * Math.PI) / 180), o.h - 0.2 * Math.sin((a * Math.PI) / 180), 0.07], [0.2 * Math.cos((a * Math.PI) / 180), o.h + 0.2 * Math.sin((a * Math.PI) / 180), 0.07], 0.004); const h = p.c(m(shade(o.color, -0.1), 0.6), 0.07, 0.07, 0.12, 0, 0, 0, 16); h.rotation.x = Math.PI / 2; h.position.set(0, o.h, 0); return t; });
}
