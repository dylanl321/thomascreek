// The floor plan's drag page (hub/routes/wallmap.py). The hub draws; this moves rooms and dots and sends each move.
const $ = id => document.getElementById(id), NS = 'http://www.w3.org/2000/svg', svg = $('map');
let plan = null, floor = null, drag = null, picked = null;

function el(tag, attrs, into, text) {
  const n = document.createElementNS(NS, tag);
  for (const k in attrs) n.setAttribute(k, attrs[k]);
  if (text != null) n.textContent = text;
  into.appendChild(n);
  return n;
}
const say = text => { $('said').textContent = text; };
const box = r => {
  const xs = r.outline.map(p => p[0]), zs = r.outline.map(p => p[1]);
  return {x: Math.min(...xs), z: Math.min(...zs), w: Math.max(...xs) - Math.min(...xs), d: Math.max(...zs) - Math.min(...zs)};
};

async function load() {
  const r = await fetch(PATH + '/plan');
  if (!r.ok) return say(r.status === 401 ? 'Sign in again: reload this page.' : 'The hub did not answer. Reload to try again.');
  plan = await r.json();
  if (!plan.floors.some(f => f.id === floor)) floor = plan.start;
  draw();
}

async function save(change) {
  const body = new FormData();
  body.set('csrf', CSRF);
  body.set('doc', JSON.stringify(change));
  say('Saving…');
  let why = 'The hub did not answer. Nothing was saved.';
  try {
    const r = await fetch(PATH + '/save', {method: 'POST', body});
    if (r.ok) { await load(); return say('Saved. The tablets show it the next time the map opens.'); }
    why = (await r.json()).message || why;
  } catch (e) { /* the reason below */ }
  await load();
  say(why);
}

function draw() {
  $('floors').replaceChildren(...plan.floors.map(f => {
    const b = document.createElement('button');
    b.textContent = f.name;
    b.className = f.id === floor ? 'on' : '';
    b.onclick = () => { floor = f.id; picked = null; draw(); };
    return b;
  }));
  svg.replaceChildren();
  const f = plan.floors.find(f => f.id === floor);
  if (!f) return say(plan.message || '');
  const [x0, z0, x1, z1] = f.bounds, m = 2;
  svg.setAttribute('viewBox', `${x0 - m} ${z0 - m} ${x1 - x0 + 2 * m} ${z1 - z0 + 2 * m}`);
  const big = Math.max(1, (z1 - z0) / 16, (x1 - x0) / 24);      // names and dots stay readable on a large floor
  for (const r of f.rooms) {
    const g = el('g', {}, svg), poly = r.outline.map(p => p.join(',')).join(' '), real = r.drawn !== 'sketch' && r.drawn !== 'yard';
    const shape = el('polygon', {points: poly, fill: 'var(--card)', stroke: picked === r ? 'var(--acc)' : 'var(--dim)',
      'stroke-width': picked === r ? .12 : .05, ...(real ? {} : {'stroke-dasharray': '.3 .2'})}, g);
    for (const w of r.walls || []) el('line', {x1: w[0], y1: w[1], x2: w[2], y2: w[3], stroke: 'var(--fg)', 'stroke-width': .12}, g);
    for (const o of r.furniture || []) el('polygon', {points: o.map(p => p.join(',')).join(' '), fill: 'var(--line)'}, g);
    el('text', {x: r.label[0], y: r.label[1], 'font-size': .5 * big, 'text-anchor': 'middle', fill: 'var(--fg)', 'pointer-events': 'none'}, g, r.name);
    const move = r.drawn === 'sketch' || r.drawn === 'model';
    shape.style.cursor = move ? 'move' : 'pointer';
    shape.onpointerdown = e => start(e, {room: r, g, at: box(r), move});
    if (r.drawn === 'sketch') {
      const b = box(r), h = el('rect', {x: b.x + b.w - .5, y: b.z + b.d - .5, width: .5, height: .5, fill: 'var(--acc)'}, g);
      h.style.cursor = 'nwse-resize';
      h.onpointerdown = e => start(e, {room: r, g, shape, h, at: b, size: true});
    }
    r.g = g;
  }
  for (const r of f.rooms) for (const p of r.pins) {
    const c = el('circle', {cx: p.at[0], cy: p.at[1], r: .24 * big, stroke: 'var(--card)', 'stroke-width': .06,
      fill: p.placed ? 'var(--acc)' : 'var(--warn)'}, r.g);
    el('title', {}, c, `${p.name} (${p.kind})`);
    c.style.cursor = 'grab';
    c.onpointerdown = e => start(e, {pin: p, room: r, c, at: {x: p.at[0], z: p.at[1]}});
  }
  pick();
}

const r2 = v => Math.round(v * 10) / 10;
const point = e => {
  const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(svg.getScreenCTM().inverse());
  return {x: p.x, z: p.y};
};
function start(e, d) {
  e.preventDefault();
  e.stopPropagation();
  svg.setPointerCapture(e.pointerId);
  drag = {...d, from: point(e), dx: 0, dz: 0};
}
svg.onpointermove = e => {
  if (!drag) return;
  const p = point(e), d = drag;
  d.dx = p.x - d.from.x;
  d.dz = p.z - d.from.z;
  if (d.pin) { d.c.setAttribute('cx', d.at.x + d.dx); d.c.setAttribute('cy', d.at.z + d.dz); }
  else if (d.size) {
    const w = Math.max(1, d.at.w + d.dx), h = Math.max(1, d.at.d + d.dz), {x, z} = d.at;
    d.shape.setAttribute('points', `${x},${z} ${x + w},${z} ${x + w},${z + h} ${x},${z + h}`);
    d.h.setAttribute('x', x + w - .5);
    d.h.setAttribute('y', z + h - .5);
  } else if (d.move) d.g.setAttribute('transform', `translate(${d.dx} ${d.dz})`);
};
svg.onpointercancel = () => { drag = null; draw(); };
svg.onpointerup = () => {
  const d = drag;
  drag = null;
  if (!d) return;
  if (Math.hypot(d.dx, d.dz) < .1) { picked = d.pin || d.room; return draw(); }
  if (d.pin) {
    const x = d.at.x + d.dx, z = d.at.z + d.dz;
    if (d.room.drawn === 'house') return save({cameras: {[d.pin.id]: {x: r2(x), z: r2(z)}}});
    const b = box(d.room), keep = v => Math.min(1, Math.max(0, v));
    return save({pins: {[d.pin.id]: {fx: keep((x - b.x) / b.w), fz: keep((z - b.z) / b.d)}}});
  }
  const a = d.at;
  if (d.size) return save({rooms: {[d.room.id]: {x: r2(a.x), z: r2(a.z), w: r2(Math.max(1, a.w + d.dx)), d: r2(Math.max(1, a.d + d.dz))}}});
  if (d.move) return save({rooms: {[d.room.id]: {x: r2(a.x + d.dx), z: r2(a.z + d.dz), ...(d.room.drawn === 'sketch' ? {w: r2(a.w), d: r2(a.d)} : {})}}});
  draw();
};

function choice(label, options, value, done) {
  const l = document.createElement('label'), s = document.createElement('select');
  l.append(label + ' ', s);
  for (const [name, id] of options) s.add(new Option(name, id, false, id === value));
  s.onchange = () => done(s.value);
  return l;
}
function pick() {
  const p = picked, out = $('pick');
  if (!p) return out.replaceChildren('Press a room or a dot.');
  const b = document.createElement('button'), bits = [p.name];
  b.className = 'ghost';
  b.textContent = 'Put back';
  const undo = change => { b.onclick = () => { picked = null; save(change); }; bits.push(b); };
  if (p.at) {
    if (p.placed) undo(p.kind === 'camera' && floor === 'outside' ? {cameras: {[p.id]: null}} : {pins: {[p.id]: null}});
  } else if (p.drawn === 'sketch' || p.drawn === 'model') {
    if (p.drawn === 'model') {
      const t = document.createElement('button'), at = box(p);
      t.textContent = 'Turn';
      t.onclick = () => { picked = null; save({rooms: {[p.id]: {x: r2(at.x), z: r2(at.z), turn: (p.model.turn * 90 + 90) % 360}}}); };
      bits.push(t);
    }
    bits.push(choice('Floor', [...plan.floors.map(f => [f.name, f.id]).filter(f => f[1] !== 'outside')], floor,
      v => { picked = null; floor = v; save({rooms: {[p.id]: {floor: v}}}); }));
    undo({rooms: {[p.id]: null}});
  } else if (p.drawn === 'scan') {
    bits.push(choice('This scan is', [['no room in the app', ''], ...plan.areas], p.area || '',
      v => { picked = null; save({links: {[p.scan]: v}}); }));
  }
  out.replaceChildren(...bits);
}
load();
