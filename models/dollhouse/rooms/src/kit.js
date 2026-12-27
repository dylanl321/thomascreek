// Room kit: a room's floor, walls, doors and windows from its plan, and the furniture to put in it.
//
// A room is written in the house's own metres (x to the right, z towards the front door), so every room drawn with
// this kit stands in the house without being turned or stretched. One room makes two models:
//   target 'phone'  the cutaway of style.md: the two walls nearest the camera left out, turned so the kept corner is
//                   at the origin and the camera looks from (-x, +z).
//   target 'wall'   for the wall tablets, which walk all the way round: all walls, but only what shows from inside the
//                   room, so no wall ever stands in front of it.
// The real rooms are private and live outside this repository. `../example.js` is a made-up one.
import * as THREE from 'three';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { STYLE, std, rng, makeBaseTextures, makeKit } from '../../kitchen/src/common.js';

const SLAB = 0.30;
const THICK = 0.10;                   // hub/wallmodel.py THICK: a room's floor reaches half of this under its walls
const FACES = { s: 0, e: Math.PI / 2, n: Math.PI, w: -Math.PI / 2 };       // where a piece looks; s is +z
const TURN = { sw: 0, se: -Math.PI / 2, ne: Math.PI, nw: Math.PI / 2 };    // the camera's corner, turned to (-x, +z)
const FRONT = { sw: ['e', 'n'], se: ['w', 'n'], ne: ['w', 's'], nw: ['e', 's'] };   // walls left out look this way
const yaw = (dir) => (typeof dir === 'number' ? (dir * Math.PI) / 180 : FACES[dir ?? 's']);

export const W = {
  white: '#f1eee6', trim: '#efece4', cream: '#e6dcc8', black: '#201f21', iron: '#2b2a2c', brass: '#b8893a',
  chrome: '#c5cacd', oak: '#b98a56', walnut: '#5e3b24', dark: '#38241a', mahogany: '#6a3322', espresso: '#2c211d',
  linen: '#ddd4c4', green: '#4b7a45', glass: '#bcd4de',
};

/** Where a horizontal line at `t` runs inside the outline: pairs of [from, to]. */
function inside(poly, t) {
  const hits = [];
  poly.forEach((p, i) => {
    const q = poly[(i + 1) % poly.length];
    if ((p[1] > t) !== (q[1] > t)) hits.push(p[0] + ((t - p[1]) * (q[0] - p[0])) / (q[1] - p[1]));
  });
  hits.sort((a, b) => a - b);
  return hits.flatMap((x, i) => (i % 2 ? [[hits[i - 1], x]] : []));
}

/** The outline in strips `wide` metres: each a list of four corners. A strip ends where the outline turns. */
function strips(poly, wide) {
  const zs = [...new Set(poly.map(p => +p[1].toFixed(3)))].sort((a, b) => a - b), out = [];
  for (let k = 1; k < zs.length; k++) {
    const n = Math.max(1, Math.round((zs[k] - zs[k - 1]) / wide)), step = (zs[k] - zs[k - 1]) / n;
    for (let i = 0; i < n; i++) {
      const a = zs[k - 1] + i * step, b = a + step, up = inside(poly, a + 1e-4), low = inside(poly, b - 1e-4);
      up.forEach((u, j) => low[j] && out.push([[u[0], a], [u[1], a], [low[j][1], b], [low[j][0], b]]));
    }
  }
  return out;
}

function grown(poly, by) {
  const n = poly.length, turn = Math.sign(poly.reduce((s, p, i) => { const q = poly[(i + 1) % n]; return s + p[0] * q[1] - q[0] * p[1]; }, 0));
  const out = (a, b) => { const L = Math.hypot(b[0] - a[0], b[1] - a[1]); return [(turn * (b[1] - a[1])) / L, (-turn * (b[0] - a[0])) / L]; };
  return poly.map((p, i) => {
    const u = out(poly[(i - 1 + n) % n], p), v = out(p, poly[(i + 1) % n]);
    const mx = u[0] + v[0], mz = u[1] + v[1], k = by / Math.max(0.2, u[0] * mx + u[1] * mz);
    return [p[0] + mx * k, p[1] + mz * k];
  });
}

/** def: { name, outline, openings, height, cam, colors, floor, build(R) } */
export function buildRoom(def, target = 'phone') {
  const wallTarget = target === 'wall';
  const T = makeBaseTextures();
  const root = new THREE.Group(); root.name = `room_${def.id}`;
  const K = makeKit(root, T);
  const H = def.height ?? 2.5, cam = def.cam ?? 'sw', cut = new Set(FRONT[cam]);
  const mats = new Map(), r = rng(def.seed ?? 7);
  const m = (color, rough = 0.75, metal = 0) => {
    const key = `${color}|${rough}|${metal}`;
    if (!mats.has(key)) mats.set(key, std(color, rough, metal));
    return mats.get(key);
  };
  const shade = (color, by) => `#${new THREE.Color(color).offsetHSL(0, 0, by).getHexString()}`;
  const pick = (list) => list[Math.floor(r() * list.length) % list.length];
  const G = { still: K.G('still'), walls: K.G('walls'), devices: K.G('devices') };
  const R = { H, W, m, r, pick, shade, wallTarget, def };
  const lamps = {};

  /** The drawing tools inside one piece: its own x across, z from its back (-) to its front (+), y up. */
  const tools = (g, tag) => {
    const add = (geo, mat, x, y, z, name) => {
      const o = new THREE.Mesh(geo, typeof mat === 'string' ? m(mat) : mat);
      o.position.set(x, y, z); o.name = name ?? tag; o.castShadow = o.receiveShadow = true; g.add(o); return o;
    };
    const p = {
      g, add,
      b: (mat, x0, x1, y0, y1, z0, z1, round = 0, name) => {
        const w = x1 - x0, h = y1 - y0, d = z1 - z0, rr = Math.min(round, w / 2 - 1e-3, h / 2 - 1e-3, d / 2 - 1e-3);
        return add(rr > 0.004 ? new RoundedBoxGeometry(w, h, d, 2, rr) : new THREE.BoxGeometry(w, h, d), mat,
          (x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2, name);
      },
      c: (mat, top, low, h, x, y, z, seg = 16, name, open = false) => add(new THREE.CylinderGeometry(top, low, h, seg, 1, open), mat, x, y + h / 2, z, name),
      s: (mat, rad, x, y, z, name, squash = 1) => { const o = add(new THREE.SphereGeometry(rad, 14, 10), mat, x, y, z, name); o.scale.y = squash; return o; },
      t: (mat, rad, tube, x, y, z, name) => add(new THREE.TorusGeometry(rad, tube, 8, 28), mat, x, y, z, name),
      /** a bar from one point to another */
      rod: (mat, a, b, rad = 0.012, name) => {
        const A = new THREE.Vector3(...a), B = new THREE.Vector3(...b), o = add(new THREE.CylinderGeometry(rad, rad, A.distanceTo(B), 8), mat, 0, 0, 0, name);
        o.position.copy(A).add(B).multiplyScalar(0.5); o.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), B.clone().sub(A).normalize()); return o;
      },
      /** a flat shape lying on top of something: points [x, z] */
      flat: (mat, pts, y, thick = 0.012, name) => {
        const o = add(new THREE.ExtrudeGeometry(new THREE.Shape(pts.map(([x, z]) => new THREE.Vector2(x, -z))), { depth: thick, bevelEnabled: false }), mat, 0, y, 0, name);
        o.rotation.x = -Math.PI / 2; return o;
      },
      /** the same upright, facing the front: points [x, y] */
      slab: (mat, pts, z, thick = 0.02, name, hole) => {
        const s = new THREE.Shape(pts.map(([x, y]) => new THREE.Vector2(x, y)));
        if (hole) s.holes.push(new THREE.Path(hole.map(([x, y]) => new THREE.Vector2(x, y))));
        return add(new THREE.ExtrudeGeometry(s, { depth: thick, bevelEnabled: false }), mat, 0, 0, z, name);
      },
      /** a part turned and moved on its own */
      sub: (x, y, z, deg, fn) => { const h = new THREE.Group(); h.position.set(x, y, z); h.rotation.y = (deg * Math.PI) / 180; g.add(h); fn(tools(h, tag)); return h; },
    };
    return p;
  };

  /** One piece: at.x, at.z is the middle of its footprint; at.dir where it looks. `wall: true` hangs it on that wall. */
  R.put = (name, at, fn) => {
    if (at.wall && !wallTarget && typeof at.dir === 'string' && cut.has(at.dir)) return null;
    const lamp = at.dev && R.dev(at.dev);
    const parent = lamp ? lamp.group : at.wall ? G.walls : G.still;
    const g = new THREE.Group(); g.name = name; g.position.set(at.x, at.y ?? 0, at.z); g.rotation.y = yaw(at.dir); parent.add(g);
    fn(tools(g, name), lamp);
    if (at.wall && wallTarget) strip(g, new THREE.Vector3(Math.sin(yaw(at.dir)), 0, Math.cos(yaw(at.dir))));
    return g;
  };

  // ---------------------------------------------------------------- lights
  // One device is one thing the house can switch; it may have several fixtures. Meshes named *_bulb and *_shade glow.
  R.device = (name, cfg) => {
    const group = new THREE.Group(); group.name = name; G.devices.add(group);
    lamps[name] = { name, type: 'light', group, lights: [], decals: [], emissive: [], show: [], ...cfg, bulb: K.lightMats().bulb, shade: null };
    const lamp = lamps[name];
    lamp.shade = std(cfg.shade ?? STYLE.shade, 0.9, 0, { side: THREE.DoubleSide, emissive: new THREE.Color(STYLE.warm), emissiveIntensity: 0 });
    lamp.emissive.push({ mat: lamp.bulb, on: cfg.type === 'media' ? 0 : 6 }, { mat: lamp.shade, on: 0.9 });
    return lamp;
  };
  R.dev = (name) => { if (!lamps[name]) throw new Error(`${def.id}: no device ${name}`); return lamps[name]; };
  /** The light a fixture gives, at x, y, z in the room, and its pool on the floor. */
  R.shine = (name, x, y, z, { power = 3, reach = 4, pool = 1.6, color = STYLE.warm } = {}) => {
    const lamp = R.dev(name), i = lamp.lights.length + 1;
    const light = K.pl(`light_${name}_${i}`, lamp.group, color, x, y, z, reach);
    lamp.lights.push({ light, on: power });
    if (pool && !wallTarget) lamp.decals.push(K.decal(`glow_${name}_${i}_floor`, lamp.group, T.glow, color, 0.32, pool, pool, x, 0.03, z, 'up'));
  };

  furnish(R);

  // ---------------------------------------------------------------- the shell
  const floorSpec = { kind: 'wood', color: '#8a5a38', wide: 0.17, ...def.floor };
  const outline = def.outline;
  const gather = new Map();
  const quad = (key, pts, y) => {
    if (!gather.has(key)) gather.set(key, []);
    const [a, b, c, d] = pts;
    gather.get(key).push(a[0], y, a[1], d[0], y, d[1], c[0], y, c[1], a[0], y, a[1], c[0], y, c[1], b[0], y, b[1]);
  };
  const slabShape = grown(outline, wallTarget ? THICK / 2 : 0.2);
  tools(G.still, 'floor_slab').flat(m(STYLE.slab, 0.9), slabShape, -SLAB, SLAB - 0.012, 'floor_slab');
  const swap = floorSpec.along === 'z', flip = (p) => (swap ? [p[1], p[0]] : p);
  const tones = floorSpec.tones ?? [0, 0.018, -0.02, 0.008, -0.012].map(d => shade(floorSpec.color, d));
  const tiles = floorSpec.kind === 'tile' || floorSpec.kind === 'check', wide = floorSpec.kind === 'carpet' ? 9 : floorSpec.wide;
  const laid = strips(outline.map(flip), wide);
  laid.forEach((s, i) => {
    const cells = [];
    if (tiles) {
      const n = Math.max(1, Math.round((s[1][0] - s[0][0]) / floorSpec.wide));
      const at = (e, u) => [e[0][0] + (e[1][0] - e[0][0]) * u, e[0][1]];
      for (let k = 0; k < n; k++) cells.push([at([s[0], s[1]], k / n), at([s[0], s[1]], (k + 1) / n), at([s[3], s[2]], (k + 1) / n), at([s[3], s[2]], k / n)]);
    } else cells.push(s);
    cells.forEach((c, k) => {
      const tone = floorSpec.kind === 'check' ? tones[(i + k) % 2] : pick(tones), pts = c.map(flip);
      quad(floorSpec.kind === 'carpet' ? floorSpec.color : tone, swap ? [pts[0], pts[3], pts[2], pts[1]] : pts, 0);
    });
  });
  let nth = 0;
  gather.forEach((v, color) => {
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(v, 3)); g.computeVertexNormals();
    g.setAttribute('uv', new THREE.Float32BufferAttribute(new Float32Array((v.length / 3) * 2), 2));
    const o = new THREE.Mesh(g, m(color, floorSpec.kind === 'carpet' ? 0.98 : 0.6)); o.name = `floor_top_${++nth}`; o.receiveShadow = true; G.still.add(o);
  });

  const area = outline.reduce((s, p, i) => { const q = outline[(i + 1) % outline.length]; return s + p[0] * q[1] - q[0] * p[1]; }, 0);
  const ring = area > 0 ? outline : [...outline].reverse();     // the room is on the right hand of every wall, walking it
  const colors = { wall: '#c9c1b4', trim: W.trim, ...def.colors };
  R.walls = ring.map((a, i) => {
    const b = ring[(i + 1) % ring.length], L = Math.hypot(b[0] - a[0], b[1] - a[1]), u = [(b[0] - a[0]) / L, (b[1] - a[1]) / L];
    const look = [-u[1], u[0]];       // into the room
    const deg = (Math.atan2(look[0], look[1]) * 180) / Math.PI;
    const dir = Math.abs(look[1]) > 0.9 ? (look[1] > 0 ? 's' : 'n') : Math.abs(look[0]) > 0.9 ? (look[0] > 0 ? 'e' : 'w') : deg;
    const holes = (def.openings ?? []).filter(o => [o.a, o.b].every(p => {
      const s = (p[0] - a[0]) * u[0] + (p[1] - a[1]) * u[1], off = Math.abs((p[0] - a[0]) * look[0] + (p[1] - a[1]) * look[1]);
      return off < 0.2 && s > -0.15 && s < L + 0.15;
    })).map(o => {
      const t = [o.a, o.b].map(p => Math.max(0, Math.min(L, (p[0] - a[0]) * u[0] + (p[1] - a[1]) * u[1]))).sort((p, q) => p - q);
      const plain = { door: [0, 2.05], opening: [0, 2.12], window: [0.85, 2.15] }[o.kind];
      return { style: o.kind, ...o, from: t[0], to: t[1], low: o.low ?? plain[0], top: Math.min(o.top ?? plain[1], H - 0.02) };
    }).sort((p, q) => p.from - q.from);
    return { a, b, L, u, look, dir, deg, holes, id: i };
  });
  R.walls.forEach((w, i, all) => {      // an outer corner is closed by both walls; at an inner one they stop
    const bends = (p, q) => p.u[0] * q.u[1] - p.u[1] * q.u[0] > 0;
    w.outer = [bends(all[(i - 1 + all.length) % all.length], w), bends(w, all[(i + 1) % all.length])];
  });
  const T_ = wallTarget ? 0.05 : 0.2;
  // Walls a room draws itself (a staircase's side): 'all', or [[x of the wall, z it passes]]
  const skipped = (w) => def.skip === 'all' || (def.skip ?? []).some(([x, z]) => Math.abs((w.a[0] - x) * w.look[0] + (w.a[1] - z) * w.look[1]) < 0.02 && (x - w.a[0]) * (x - w.b[0]) <= 0.0004 && (z - w.a[1]) * (z - w.b[1]) <= 0.0004);
  R.walls.filter(w => !skipped(w)).forEach((w) => {
    // seen from inside, the wall runs right to left along the ring, so its own x is measured from its middle
    const at = { x: (w.a[0] + w.b[0]) / 2, z: (w.a[1] + w.b[1]) / 2, dir: typeof w.dir === 'string' ? w.dir : w.deg, wall: true };
    if (!wallTarget && typeof w.dir !== 'string' && cut.has(Math.abs(w.look[0]) > Math.abs(w.look[1]) ? (w.look[0] > 0 ? 'e' : 'w') : (w.look[1] > 0 ? 's' : 'n'))) return;
    const color = colors[w.dir] ?? colors.wall, X = (s) => s - w.L / 2;
    const own = { ...w, x: X };
    R.put(`wall_${w.id}`, at, (p) => {
      const mat = m(color, 0.92), ends = w.outer.map(o => (o && !wallTarget ? 0.2 : 0));
      const spans = []; let at_ = 0;
      const solid = (s, e, y0, y1) => { if (e - s > 0.005 && y1 - y0 > 0.005) p.b(mat, X(s) - (s === 0 ? ends[0] : 0), X(e) + (e === w.L ? ends[1] : 0), y0, y1, -T_, 0); };
      w.holes.forEach(h => {
        if (h.from > at_) spans.push([at_, h.from]);
        solid(h.from, h.to, 0, h.low); solid(h.from, h.to, h.top, H); at_ = Math.max(at_, h.to);
      });
      if (at_ < w.L) spans.push([at_, w.L]);
      spans.forEach(([s, e]) => solid(s, e, 0, H));
      if (wallTarget) {         // a thick-looking top that leans into the room, so it can't be seen from behind
        const o = p.add(new THREE.PlaneGeometry(w.L, 0.13), m(STYLE.cut, 0.95), 0, H + 0.03, -0.045, 'top');
        o.rotation.x = -Math.PI / 9;
      } else p.b(m(STYLE.cut, 0.95), X(0) - ends[0], X(w.L) + ends[1], H, H + 0.014, -T_ - 0.002, 0.002, 0, 'top');
      const board = def.baseboard ?? 0.11;
      const low = [];           // where the wall reaches the floor
      let from = 0;
      w.holes.filter(h => h.low < 0.05).forEach(h => { if (h.from - from > 0.02) low.push([from, h.from]); from = Math.max(from, h.to); });
      if (w.L - from > 0.02) low.push([from, w.L]);
      if (board) low.forEach(([s, e]) => p.b(colors.trim, X(s) - (s === 0 ? ends[0] : 0), X(e) + (e === w.L ? ends[1] : 0), 0, board, 0, 0.016));
      const wain = def.wainscot && !(def.wainscot.not ?? []).includes(w.dir) && def.wainscot;
      if (wain) low.forEach(([s, e]) => {
        const c = m(wain.color, 0.5), d = m(shade(wain.color, 0.035), 0.5), n = Math.max(1, Math.round((e - s) / (wain.each ?? 0.62)));
        const top = Math.min(wain.h, ...w.holes.filter(h => h.low > 0.05 && h.from < e && h.to > s).map(h => h.low - 0.06));
        p.b(c, X(s), X(e), board, top, 0, 0.014); p.b(d, X(s), X(e), top, top + 0.045, 0, 0.05);
        for (let k = 0; k < n; k++) { const q = (e - s) / n; if (q > 0.25) p.b(d, X(s) + q * k + 0.07, X(s) + q * (k + 1) - 0.07, board + 0.09, top - 0.09, 0.01, 0.026); }
      });
      if (def.crown) p.b(colors.trim, X(0) - ends[0], X(w.L) + ends[1], H - 0.1, H, 0, 0.05);
      w.holes.forEach(h => R.hole(p, h, own, colors));
    });
  });

  // ---------------------------------------------------------------- finishing
  /** What looks away from the room is left out. */
  function strip(g, look) {
    g.updateWorldMatrix(true, true);
    const back = [];
    g.traverse(o => { if (o.isMesh) back.push(o); });
    const n = new THREE.Vector3(), q = new THREE.Matrix3();
    back.forEach(o => {
      const geo = o.geometry.index ? o.geometry.toNonIndexed() : o.geometry.clone();
      q.getNormalMatrix(o.matrixWorld);
      const pos = geo.attributes.position, keep = [];
      // Thin things (a wall, a door's panels, a frame) keep their face alone: from behind, their edges would hang in the air.
      const deep = new THREE.Box3().setFromObject(o).getSize(new THREE.Vector3()), least = Math.abs(deep.x * look.x) + Math.abs(deep.z * look.z) < 0.13 && o.name !== 'top' ? 0.2 : -0.2;
      const a = new THREE.Vector3(), b = new THREE.Vector3(), c = new THREE.Vector3();
      for (let i = 0; i < pos.count; i += 3) {
        a.fromBufferAttribute(pos, i); b.fromBufferAttribute(pos, i + 1); c.fromBufferAttribute(pos, i + 2);
        n.copy(b).sub(a).cross(c.sub(a)).applyMatrix3(q).normalize();
        if (n.dot(look) > least && !(o.name.startsWith('wall_') && n.y > 0.9 && Math.abs(Math.max(a.y, b.y) + o.position.y - H) < 0.01)) keep.push(i, i + 1, i + 2);
      }
      const out = new THREE.BufferGeometry();
      for (const k of ['position', 'normal', 'uv']) {
        const A = geo.attributes[k]; if (!A) continue;
        const v = new Float32Array(keep.length * A.itemSize);
        keep.forEach((i, j) => { for (let s = 0; s < A.itemSize; s++) v[j * A.itemSize + s] = A.array[i * A.itemSize + s]; });
        out.setAttribute(k, new THREE.BufferAttribute(v, A.itemSize));
      }
      if (keep.length) o.geometry = out; else o.removeFromParent();
    });
  }
  /** For the phone: everything that never changes, one mesh per material, so a room is a few dozen parts and not a thousand. */
  function merged() {
    root.updateMatrixWorld(true);
    const by = new Map(), gone = [];
    [G.still, G.walls].forEach(top => top.traverse(o => {
      if (!o.isMesh || o.name.includes('glass') || o.name.startsWith('floor_')) return;
      const geo = (o.geometry.index ? o.geometry.toNonIndexed() : o.geometry.clone()).applyMatrix4(o.matrixWorld);
      for (const k of Object.keys(geo.attributes)) if (!['position', 'normal', 'uv'].includes(k)) geo.deleteAttribute(k);
      const key = `${top.name}|${o.material.uuid}`;
      if (!by.has(key)) by.set(key, { mat: o.material, top, list: [] });
      by.get(key).list.push(geo); gone.push(o);
    }));
    gone.forEach(o => o.removeFromParent());
    let i = 0;
    by.forEach(({ mat, top, list }) => { const o = new THREE.Mesh(mergeGeometries(list), mat); o.name = `${top.name}_${++i}`; o.castShadow = o.receiveShadow = true; top.add(o); });
  }

  def.build(R);
  // A small room with many fixtures would wash out: together they give what a room of this size can take.
  const all = Object.values(lamps).flatMap(l => l.lights), sum = all.reduce((s, l) => s + l.on, 0), most = 1.5 + 0.8 * Math.abs(area / 2);
  if (sum > most) all.forEach(l => { l.on = +(l.on * most / sum).toFixed(3); });
  if (!wallTarget) merged();
  Object.values(lamps).forEach(l => {
    const seen = new Map();             // the apps find a glowing part by its name, so no two share one
    l.group.traverse(o => { if (!o.isMesh) return; const n = (seen.get(o.name) ?? 0) + 1; seen.set(o.name, n); if (n > 1) o.name += `_${n}`; });
    const box = new THREE.Box3().setFromObject(l.group), at = new THREE.Vector3();
    if (l.at) at.set(...l.at); else if (l.lights.length) at.copy(l.lights[0].light.position); else box.getCenter(at);
    K.register(l.name, { ...l, anchor: at });
  });
  // the phone's frame
  const box = new THREE.Box3();
  outline.forEach(p => box.expandByPoint(new THREE.Vector3(p[0], 0, p[1]))); box.max.y = H;
  if (!wallTarget) {
    const holder = new THREE.Group(); holder.name = root.name; root.name = 'house_frame';
    holder.add(root); root.rotation.y = TURN[cam]; root.updateMatrixWorld(true);
    const b = box.clone().applyMatrix4(root.matrixWorld);
    root.position.set(-b.max.x, 0, -b.min.z);
    holder.updateMatrixWorld(true);
    return { root: holder, inner: root, box: box.clone().applyMatrix4(root.matrixWorld), devices: K.devices, setDevice: K.setDevice, lamps, textures: T, openings: R.walls };
  }
  return { root, inner: root, box, devices: K.devices, setDevice: K.setDevice, lamps, textures: T, openings: R.walls };
}

import { furnish } from './pieces.js';
