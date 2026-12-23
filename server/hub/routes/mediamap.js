/* Media pipeline map (/admin/media). Draws the map from /admin/media/map.json; every outside string goes in through
   textContent or an attribute, never as markup. */
(function () {
  "use strict";
  var root = document.getElementById("pm");
  if (!root) return;
  var CSRF = root.getAttribute("data-csrf") || "";
  var SVGNS = "http://www.w3.org/2000/svg";
  var REDUCED = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var W = 1200, H = 296, PAD = 92;
  var GLYPHS = {
    ask: "M-7 -6h14v9h-7l-5 4v-4h-2z",
    find: "M-2 -2m-6 0a6 6 0 1 0 12 0a6 6 0 1 0 -12 0M3 3l6 6",
    fetch: "M0 -8v12M-5 -1l5 5 5 -5M-8 8h16",
    bring: "M-9 1l9 -8 9 8M-6 -1v8h12v-8M-2 7v-4h4v4",
    file: "M-8 -6h6l2 2h8v10h-16zM-8 -2h16",
    library: "M-9 -7h18v12h-18zM-3 9h6M0 5v4M-2 -4l5 3 -5 3z",
    watch: "M-5 -7l12 7 -12 7z"
  };
  var STATUS_WORD = {ok: "Flowing", slow: "Slow", stuck: "Stuck", off: "Off", unknown: "Can't see"};
  var TITLE_WORD = {moving: "Moving", waiting: "Waiting", slow: "Slow", stuck: "Stuck", done: "Done"};
  var HUES = [168, 200, 260, 320, 20, 40, 140, 280];

  var state = {map: null, demo: false, sel: null, filter: "all", q: "", fixes: null, lastFetch: 0, busy: false};
  var nodes = [], segPaths = [], samples = [], dots = {}, sparks = [];

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function sv(tag, attrs, parent) {
    var e = document.createElementNS(SVGNS, tag);
    for (var k in attrs) if (attrs[k] != null) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function ago(ts) {
    if (!ts) return "";
    var s = Math.max(0, Math.round(Date.now() / 1000 - ts));
    if (s < 45) return "just now";
    if (s < 3600) return Math.round(s / 60) + " min ago";
    if (s < 86400) return Math.round(s / 3600) + " h ago";
    return Math.round(s / 86400) + " d ago";
  }
  function forHow(ts) {
    if (!ts) return "";
    var s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 3600) return "for " + Math.max(1, Math.round(s / 60)) + " min";
    if (s < 172800) return "for " + Math.round(s / 3600) + " h";
    return "for " + Math.round(s / 86400) + " days";
  }
  function hue(name) {
    var h = 0;
    for (var i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0;
    return HUES[h % HUES.length];
  }
  function initial(name) {
    var m = String(name || "?").replace(/^(the|a|an)\s+/i, "").match(/[A-Za-z0-9]/);
    return m ? m[0].toUpperCase() : "?";
  }
  function stepById(id) {
    var s = state.map && state.map.steps;
    for (var i = 0; s && i < s.length; i++) if (s[i].id === id) return s[i];
    return null;
  }
  function stepIndex(id) {
    var s = state.map.steps;
    for (var i = 0; i < s.length; i++) if (s[i].id === id) return i;
    return 0;
  }
  function issueById(id) {
    var l = state.map.issues || [];
    for (var i = 0; i < l.length; i++) if (l[i].id === id) return l[i];
    return null;
  }
  var posterOk = {};
  function loadPoster(url, done) {
    // A poster is shown only once it has loaded; a missing one keeps the placeholder and is not asked for again.
    if (posterOk[url] === true) return done();
    if (posterOk[url] === false) return;
    var img = new Image();
    img.onload = function () { posterOk[url] = true; done(); };
    img.onerror = function () { posterOk[url] = false; };
    img.src = url;
  }
  function posterStyle(div, t) {
    var h = hue(t.name || "");
    div.style.backgroundImage = "linear-gradient(150deg,hsl(" + h + " 55% 42%),hsl(" + ((h + 40) % 360) + " 60% 20%))";
    var letter = document.createTextNode(initial(t.name));
    div.appendChild(letter);
    if (!t.poster) return;
    var url = t.poster.replace(/["\\]/g, "");
    loadPoster(url, function () {
      div.style.backgroundImage = "linear-gradient(180deg,transparent 55%,rgba(0,0,0,.55)),url(\"" + url + "\")";
      if (letter.parentNode) letter.parentNode.removeChild(letter);
    });
  }

  /* ---------- layout ---------- */
  var top = el("div", "top");
  var left = el("div");
  var h1 = el("h1");
  var orb = el("span", "orb");
  h1.appendChild(orb);
  h1.appendChild(document.createTextNode("Media pipeline"));
  var headline = el("div", "headline");
  var sub = el("div", "sub");
  left.appendChild(h1); left.appendChild(headline); left.appendChild(sub);
  var tools = el("div", "tools");
  var search = el("input");
  search.type = "search"; search.placeholder = "Where's my film?"; search.setAttribute("aria-label", "Find a title");
  var recheck = el("button", "ghost", "Read everything now");
  var demoBtn = el("button", "ghost", "Show an example");
  tools.appendChild(search); tools.appendChild(recheck); tools.appendChild(demoBtn);
  top.appendChild(left); top.appendChild(tools);
  var demoNote = el("div", "demo-note", "Example: the real jam from Dec 21-22 (seedbox full, one transfer at a time). Buttons here only pretend; nothing on the hub changes.");

  var stage = el("div", "stage");
  var svg = sv("svg", {viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "The seven steps from asked for to ready to watch"});
  var defs = sv("defs", {}, svg);
  var glow = sv("filter", {id: "pmglow", x: "-20%", y: "-50%", width: "140%", height: "200%"}, defs);
  sv("feGaussianBlur", {stdDeviation: "3.5", result: "b"}, glow);
  var merge = sv("feMerge", {}, glow);
  sv("feMergeNode", {"in": "b"}, merge); sv("feMergeNode", {"in": "SourceGraphic"}, merge);
  var gTrack = sv("g", {}, svg), gSeg = sv("g", {}, svg), gFlow = sv("g", {}, svg), gSpark = sv("g", {}, svg),
      gNode = sv("g", {}, svg), gDot = sv("g", {}, svg), gBadge = sv("g", {}, svg);
  stage.appendChild(svg);
  var tip = el("div", "tip");
  stage.appendChild(tip);
  var foot = el("div", "stagefoot");
  var legend = el("div", "legend");
  ["ok", "slow", "stuck", "unknown"].forEach(function (k) {
    var s = el("span", k); s.appendChild(el("i")); s.appendChild(document.createTextNode(STATUS_WORD[k])); legend.appendChild(s);
  });
  var footNote = el("div", null, "Tap a step or a title to see why and fix it.");
  foot.appendChild(legend); foot.appendChild(footNote);
  stage.appendChild(foot);

  function section(title, note) {
    var s = el("div", "sec"); s.appendChild(el("h2", null, title));
    var n = el("span", "s", note || ""); s.appendChild(n);
    return {head: s, note: n};
  }
  var secFix = section("Fix it here", "");
  var issuesBox = el("div", "issues");
  var secHist = section("Last 24 hours", "Each square is half an hour");
  var ribbon = el("div", "ribbon");
  var secTitles = section("Titles on the way", "");
  var filters = el("div", "filters");
  var grid = el("div", "grid");
  var moreBtn = el("button", "ghost more", "Show all");
  var secAuto = section("Fixes that run by themselves", "");
  var autoBox = el("div", "auto");

  var veil = el("div", "veil");
  var drawer = el("aside", "drawer");
  drawer.setAttribute("aria-hidden", "true");
  var modal = el("div", "modal");
  modal.setAttribute("role", "dialog");
  var toast = el("div", "toast");

  root.textContent = "";
  [top, demoNote, stage, secFix.head, issuesBox, secHist.head, ribbon, secTitles.head, filters, grid, moreBtn,
   secAuto.head, autoBox, veil, drawer, modal, toast].forEach(function (n) { root.appendChild(n); });

  /* ---------- the river ---------- */
  function nodeXY(i) {
    return {x: PAD + i * (W - 2 * PAD) / 6, y: 118 + 26 * Math.sin(i * 1.05 + 0.4)};
  }
  function buildRiver() {
    var n = state.map.steps.length, d = "";
    for (var i = 0; i < n; i++) {
      var p = nodeXY(i);
      if (i === 0) { d = "M" + p.x + " " + p.y; continue; }
      var q = nodeXY(i - 1), dx = (p.x - q.x) / 2;
      var c = " C" + (q.x + dx) + " " + q.y + " " + (p.x - dx) + " " + p.y + " " + p.x + " " + p.y;
      d += c;
      var seg = sv("path", {d: "M" + q.x + " " + q.y + c, "class": "seg"}, gSeg);
      var flow = sv("path", {d: "M" + q.x + " " + q.y + c, "class": "flow"}, gFlow);
      segPaths.push({seg: seg, flow: flow});
      var len = seg.getTotalLength(), pts = [];
      for (var k = 0; k <= 60; k++) { var pt = seg.getPointAtLength(len * k / 60); pts.push([pt.x, pt.y]); }
      samples.push(pts);
    }
    sv("path", {d: d, "class": "track"}, gTrack);
    for (var j = 0; j < n; j++) buildNode(j);
  }
  function buildNode(i) {
    var s = state.map.steps[i], p = nodeXY(i);
    var g = sv("g", {"class": "node", transform: "translate(" + p.x + " " + p.y + ")", tabindex: "0", role: "button"}, gNode);
    sv("circle", {r: 30, "class": "halo"}, g);
    sv("circle", {r: 30, "class": "disc"}, g);
    sv("circle", {r: 30, "class": "ring"}, g);
    sv("path", {d: GLYPHS[s.id] || "", "class": "glyph", transform: "scale(1.15)"}, g);
    // Counts sit above the title dots so a busy step still shows how many it holds.
    var badge = sv("g", {"class": "badge", transform: "translate(" + (p.x + 22) + " " + (p.y - 26) + ")"}, gBadge);
    var br = sv("rect", {x: -4, y: -10, rx: 9, height: 18, width: 20}, badge);
    var bt = sv("text", {x: 6, y: 3, "text-anchor": "middle"}, badge);
    var name = sv("text", {y: 58, "class": "lbl"}, g);
    var word = sv("text", {y: 76, "class": "word"}, g);
    var line = sv("text", {y: 94, "class": "lbl2"}, g);
    var line2 = sv("text", {y: 110, "class": "lbl2"}, g);
    g.addEventListener("click", function () { openStep(state.map.steps[i].id); });
    g.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openStep(state.map.steps[i].id); } });
    g.addEventListener("mouseenter", function () { showTip(g, state.map.steps[i].name, state.map.steps[i].headline); });
    g.addEventListener("mouseleave", hideTip);
    nodes.push({g: g, badge: badge, br: br, bt: bt, name: name, word: word, line: line, line2: line2});
  }
  function wrap2(text, n) {
    text = String(text || "");
    if (text.length <= n) return [text, ""];
    var cut = text.lastIndexOf(" ", n);
    if (cut < n * 0.5) cut = n;
    var rest = text.slice(cut).trim();
    return [text.slice(0, cut), rest.length > n ? rest.slice(0, n - 1) + "…" : rest];
  }
  function titlesAt(id) {
    return (state.map.titles || []).filter(function (t) { return t.step === id; });
  }
  function paintRiver() {
    var steps = state.map.steps, firstStuck = -1;
    steps.forEach(function (s, i) { if (s.status === "stuck" && firstStuck < 0) firstStuck = i; });
    steps.forEach(function (s, i) {
      var nd = nodes[i];
      nd.g.setAttribute("class", "node " + s.status + (state.sel === s.id ? " sel" : ""));
      nd.g.setAttribute("aria-label", s.name + ": " + (s.word || STATUS_WORD[s.status]) + ". " + s.headline);
      nd.name.textContent = s.name;
      nd.word.textContent = s.word || STATUS_WORD[s.status];
      nd.word.setAttribute("class", "word " + s.status);
      var l = wrap2(s.headline, 24);
      nd.line.textContent = l[0]; nd.line2.textContent = l[1];
      // Every title at the step, slow ones too, so the badge agrees with the issue cards and the Overview.
      var c = s.counts || {}, n = (c.stuck || 0) + (c.slow || 0) + (c.waiting || 0) + (c.moving || 0) || titlesAt(s.id).length;
      nd.badge.style.display = n ? "" : "none";
      nd.badge.setAttribute("class", "badge " + s.status);
      var txt = n > 999 ? Math.round(n / 100) / 10 + "k" : String(n);
      nd.bt.textContent = txt;
      nd.br.setAttribute("width", 12 + txt.length * 7);
      nd.bt.setAttribute("x", (12 + txt.length * 7) / 2 - 4);
    });
    segPaths.forEach(function (sp, i) {
      var st = steps[i].status, next = steps[i + 1].status;
      var cls = firstStuck >= 0 && i >= firstStuck ? "dead" : (next === "unknown" || next === "off") && st === "ok" ? "unknown" : st;
      sp.seg.setAttribute("class", "seg " + cls);
      sp.flow.setAttribute("class", "flow " + cls);
      sp.cls = cls;
    });
    if (firstStuck >= 0) {
      stage.classList.add("broken");
      stage.style.setProperty("--bx", Math.round(nodeXY(firstStuck).x / W * 100) + "%");
    } else stage.classList.remove("broken");
    paintDots();
  }

  /* ---------- titles on the river ---------- */
  function trackPoint(u) {
    var n = samples.length;
    if (u <= 0) return nodeXY(0);
    if (u >= n) return nodeXY(n);
    var s = Math.floor(u), t = u - s, pts = samples[s], f = t * 60, k = Math.floor(f), r = f - k;
    var a = pts[k], b = pts[Math.min(60, k + 1)];
    return {x: a[0] + (b[0] - a[0]) * r, y: a[1] + (b[1] - a[1]) * r};
  }
  function paintDots() {
    // At most PARK_MAX parked and MOVE_MAX moving dots per step, stuck ones first; the step's badge carries the
    // full count and the board below lists every title, so a busy step stays readable.
    var RANK_T = {stuck: 0, slow: 1, waiting: 2, moving: 3, done: 4}, PARK_MAX = 10, MOVE_MAX = 6;
    var all = (state.map.titles || []).slice().sort(function (a, b) {
      return (RANK_T[a.status] || 0) - (RANK_T[b.status] || 0);
    });
    var list = [], seen = {}, groups = {};
    all.forEach(function (t) {
      var idx = stepIndex(t.step);
      var parked = t.status === "stuck" || t.status === "slow" || t.status === "waiting" || (t.status === "done" && idx === 6);
      var gk = idx + (parked ? "p" : "m");
      if ((groups[gk] || 0) >= (parked ? PARK_MAX : MOVE_MAX)) return;
      groups[gk] = (groups[gk] || 0) + 1;
      t._slot = groups[gk] - 1; t._idx = idx; t._parked = parked; t._gk = gk;
      list.push(t);
    });
    list.forEach(function (t) { t._of = groups[t._gk]; });
    list.forEach(function (t) {
      seen[t.key] = true;
      var d = dots[t.key];
      if (!d) {
        var g = sv("g", {"class": "dot", tabindex: "0", role: "button"}, gDot);
        var face = sv("circle", {r: 11, "class": "face"}, g);
        var label = sv("text", {}, g);
        sv("circle", {r: 11, "class": "edge"}, g);
        var h = hue(t.name);
        face.setAttribute("fill", "hsl(" + h + " 55% 40%)");
        label.textContent = initial(t.name);
        if (t.poster) {
          (function (face, label, url) {
            loadPoster(url, function () {
              var pid = "pp" + Math.random().toString(36).slice(2, 9);
              var pat = sv("pattern", {id: pid, patternUnits: "objectBoundingBox", width: 1, height: 1}, defs);
              sv("image", {href: url, width: 22, height: 33, x: 0, y: -5, preserveAspectRatio: "xMidYMid slice"}, pat);
              face.setAttribute("fill", "url(#" + pid + ")");
              label.textContent = "";
            });
          })(face, label, t.poster);
        }
        var start = t._idx - (t._parked ? 0.6 : 0.2);
        d = dots[t.key] = {g: g, u: Math.max(0, start), ox: 0, oy: 0, phase: Math.random() * 6.28, t: t, born: performance.now()};
        g.style.opacity = "0";
        g.addEventListener("click", function () { openTitle(d.t.key); });
        g.addEventListener("keydown", function (e) { if (e.key === "Enter") openTitle(d.t.key); });
        g.addEventListener("mouseenter", function () { showTip(g, d.t.name + (d.t.year ? " (" + d.t.year + ")" : ""), d.t.note || TITLE_WORD[d.t.status]); });
        g.addEventListener("mouseleave", hideTip);
      }
      d.t = t;
      d.g.setAttribute("class", "dot " + t.status);
      d.g.setAttribute("aria-label", t.name + ": " + (t.note || TITLE_WORD[t.status]));
    });
    Object.keys(dots).forEach(function (k) {
      if (!seen[k]) { var d = dots[k]; d.leaving = performance.now(); }
    });
  }
  function dotTarget(d, now) {
    var t = d.t, i = t._idx, n = samples.length;
    if (t._parked) {
      // A ring of parked titles above the step, the newest on top; stuck ones tremble a little.
      var slot = t._slot, ring = slot < 6 ? 0 : 1, k = ring ? slot - 6 : slot;
      var per = ring ? Math.max(1, (t._of || 10) - 6) : Math.min(6, t._of || 6);
      var ang = -Math.PI / 2 + (k - (per - 1) / 2) * 0.42, r = 50 + ring * 24;
      var j = t.status === "stuck" && !REDUCED ? Math.sin(now / 90 + d.phase) * 0.8 : 0;
      return {u: i, ox: Math.cos(ang) * r + j, oy: Math.sin(ang) * r * 0.82 - 4};
    }
    if (i >= n) return {u: n, ox: Math.cos(now / 2400 + d.phase) * 46, oy: Math.sin(now / 2400 + d.phase) * 30 - 30};
    var p = typeof t.progress === "number" ? t.progress : null;
    var drift = REDUCED ? 0.4 : 0.4 + 0.25 * Math.sin(now / 3800 + d.phase);
    var along = p != null ? 0.18 + 0.64 * Math.max(0, Math.min(1, p)) : drift;
    var lane = ((t._slot % 3) - 1) * 13;
    return {u: i + along, ox: 0, oy: lane};
  }
  function frame(now) {
    // Titles glide along the river toward where they are now.
    Object.keys(dots).forEach(function (k) {
      var d = dots[k];
      if (d.leaving) {
        var a = 1 - (now - d.leaving) / 700;
        if (a <= 0) { d.g.remove(); delete dots[k]; return; }
        d.g.style.opacity = String(a);
        d.u += 0.01;
      } else {
        var tg = dotTarget(d, now), f = REDUCED ? 1 : 0.06;
        d.u += (tg.u - d.u) * f; d.ox += (tg.ox - d.ox) * f * 1.4; d.oy += (tg.oy - d.oy) * f * 1.4;
        d.g.style.opacity = String(Math.min(1, (now - d.born) / 600));
      }
      var p = trackPoint(d.u);
      d.g.setAttribute("transform", "translate(" + (p.x + d.ox).toFixed(1) + " " + (p.y + d.oy).toFixed(1) + ")");
    });
    // Light running down every part of the river that flows.
    if (!REDUCED && state.map) {
      var want = 0;
      segPaths.forEach(function (sp, i) {
        if (sp.cls !== "ok" && sp.cls !== "slow") return;
        var speed = sp.cls === "ok" ? 0.00022 : 0.00006;
        for (var q = 0; q < 3; q++) {
          var s = sparks[want] || (sparks[want] = sv("circle", {r: 2.2, "class": "spark"}, gSpark));
          var u = (now * speed + q / 3 + i * 0.17) % 1, pt = trackPoint(i + u);
          s.setAttribute("cx", pt.x.toFixed(1)); s.setAttribute("cy", pt.y.toFixed(1));
          s.setAttribute("opacity", (Math.sin(u * Math.PI) * 0.9).toFixed(2));
          s.style.display = "";
          want++;
        }
      });
      for (var z = want; z < sparks.length; z++) sparks[z].style.display = "none";
    }
    requestAnimationFrame(frame);
  }
  function showTip(target, title, text) {
    var r = target.getBoundingClientRect(), sr = stage.getBoundingClientRect();
    tip.textContent = "";
    tip.appendChild(el("b", null, title));
    if (text) tip.appendChild(el("span", null, text));
    tip.style.left = (r.left + r.width / 2 - sr.left) + "px";
    tip.style.top = (r.top - sr.top) + "px";
    tip.style.opacity = "1";
  }
  function hideTip() { tip.style.opacity = "0"; }

  /* ---------- header ---------- */
  function paintTop() {
    var m = state.map;
    orb.className = "orb " + m.status;
    headline.textContent = m.headline;
    sub.textContent = "";
    var live = el("span", state.demo ? "" : "live", state.demo ? "Example data" : "Live");
    sub.appendChild(live);
    var when = el("span", null, " · read " + ago(m.at));
    when.id = "pm-when";
    sub.appendChild(when);
    if (m.source === "fallback") sub.appendChild(document.createTextNode(" · basic view until the full pipeline reading is installed"));
    var c = m.counts || {};
    var parts = [[c.stuck, "stuck"], [c.slow, "slow"], [c.waiting, "waiting"], [c.moving, "moving"], [c.done_24h, "ready today"]]
      .filter(function (p) { return p[0]; }).map(function (p) { return p[0] + " " + p[1]; });
    if (parts.length) sub.appendChild(document.createTextNode(" · " + parts.join(", ")));
    root.classList.toggle("demo", state.demo);
    demoBtn.classList.toggle("on", state.demo);
    demoBtn.textContent = state.demo ? "Back to live" : "Show an example";
    document.title = (m.status === "stuck" ? "● " : "") + "Media pipeline · Thomas Creek Hub";
  }

  /* ---------- issues ---------- */
  function fixButton(issue, f, titleKey, primary) {
    var cls = "fix" + (primary ? "" : " alt") + (f.risk === "danger" ? " danger" : "");
    var b = el("button", cls);
    b.appendChild(document.createTextNode(f.label));
    if (f.risk !== "safe") b.appendChild(el("span", "risk", f.risk === "danger" ? "removes" : "asks first"));
    var cat = fixInfo(f.id);
    if (f.ready === false || (cat && cat.ready === false)) {
      b.disabled = true; b.classList.add("notready");
      b.title = f.not_ready || (cat && cat.not_ready) || "This fix can't run yet.";
      var wrap = el("span", "nr");
      wrap.appendChild(b); wrap.appendChild(el("small", null, b.title));
      return wrap;
    }
    b.addEventListener("click", function () { pressFix(issue, f, titleKey, b); });
    return b;
  }
  function fixInfo(id) {
    var l = (state.fixes && state.fixes.fixes) || [];
    for (var i = 0; i < l.length; i++) if (l[i].id === id) return l[i];
    return null;
  }
  function paintIssues() {
    var list = (state.map.issues || []).filter(function (i) { return i.status === "stuck" || i.status === "slow"; });
    issuesBox.textContent = "";
    secFix.note.textContent = list.length ? list.length + " thing" + (list.length === 1 ? "" : "s") + " to look at, worst first" : "";
    if (!list.length) {
      var calm = el("div", "calm");
      calm.innerHTML = "<svg viewBox='0 0 44 44' fill=none stroke=currentColor stroke-width=2.2 stroke-linecap=round><circle cx=22 cy=22 r=19 opacity=.35 /><path d='M13 22.5l6 6 12-13'/></svg>";
      var t = el("div");
      t.appendChild(el("b", null, state.map.status === "unknown" ? "Nothing to fix that the hub can see" : "Everything is flowing"));
      t.appendChild(el("span", null, "New problems show up here with a button to fix them."));
      calm.appendChild(t);
      issuesBox.appendChild(calm);
      return;
    }
    list.forEach(function (iss, n) {
      var card = el("div", "issue " + iss.status);
      card.style.animationDelay = (n * 50) + "ms";
      card.setAttribute("data-issue", iss.id);
      var st = stepById(iss.step);
      card.appendChild(el("div", "ptag", (st ? st.name : "Pipeline") + " · " + (iss.status === "stuck" ? "Stuck" : "Slow")));
      card.appendChild(el("h3", null, iss.title));
      if (iss.why) card.appendChild(el("p", null, iss.why));
      var meta = el("div", "meta");
      if (iss.count) meta.appendChild(el("span", null, iss.count + " title" + (iss.count === 1 ? "" : "s") + " held up"));
      if (iss.since) meta.appendChild(el("span", null, forHow(iss.since)));
      if (meta.childNodes.length) card.appendChild(meta);
      if (iss.evidence && iss.evidence.length) {
        var ev = el("details", "ev");
        ev.appendChild(el("summary", null, "What the hub saw"));
        ev.appendChild(el("code", null, iss.evidence.join("\n")));
        card.appendChild(ev);
      }
      if (iss.titles && iss.titles.length) {
        var chips = el("div", "chips");
        iss.titles.slice(0, 6).forEach(function (name, k) {
          var c = el("span", "tchip", name);
          c.addEventListener("click", function () {
            var key = (iss.title_keys || [])[k] || findKey(name);
            if (key) openTitle(key);
          });
          chips.appendChild(c);
        });
        card.appendChild(chips);
      }
      var fx = el("div", "fixes");
      (iss.fixes || []).forEach(function (f, k) { fx.appendChild(fixButton(iss, f, null, k === 0)); });
      if (!state.demo) {
        var why = el("button", "fix alt", "Why?");
        why.addEventListener("click", function () { openStep(iss.step); });
        fx.appendChild(why);
      }
      card.appendChild(fx);
      issuesBox.appendChild(card);
    });
  }
  function findKey(name) {
    var t = (state.map.titles || []).filter(function (x) { return x.name === name; })[0];
    return t && t.key;
  }

  /* ---------- history ---------- */
  function paintRibbon() {
    var hist = state.map.history || [];
    ribbon.textContent = "";
    if (!hist.length) {
      ribbon.appendChild(el("div", "sub", "The hub keeps a picture every few minutes; the last day shows here once it has some."));
      return;
    }
    var cut = Date.now() / 1000 - 86400;
    hist = hist.filter(function (h) { return !h.at || h.at >= cut; });
    state.map.steps.forEach(function (s) {
      var row = el("div", "rrow");
      row.appendChild(el("span", null, s.name));
      var cells = el("div", "cells");
      hist.forEach(function (h) {
        var v = h.steps[s.id] || "unknown", i = el("i", v);
        i.title = new Date((h.at || 0) * 1000).toLocaleString([], {weekday: "short", hour: "numeric", minute: "2-digit"}) + ": " + (STATUS_WORD[v] || v);
        cells.appendChild(i);
      });
      row.appendChild(cells);
      ribbon.appendChild(row);
    });
    var axis = el("div", "raxis");
    axis.appendChild(el("span", null, "24 h ago")); axis.appendChild(el("span", null, "12 h ago")); axis.appendChild(el("span", null, "now"));
    ribbon.appendChild(axis);
  }

  /* ---------- titles board ---------- */
  var showAll = false;
  function paintFilters() {
    filters.textContent = "";
    var opts = [["all", "All"], ["stuck", "Stuck"]].concat(state.map.steps.map(function (s) { return [s.id, s.name]; }));
    opts.forEach(function (o) {
      var n = (state.map.titles || []).filter(function (t) { return o[0] === "all" || t.step === o[0] || (o[0] === "stuck" && (t.status === "stuck" || t.status === "slow")); }).length;
      if (o[0] !== "all" && o[0] !== "stuck" && !n) return;
      var b = el("button", "ghost" + (state.filter === o[0] ? " on" : ""), o[1] + (n ? " · " + n : ""));
      b.addEventListener("click", function () { state.filter = o[0]; paintFilters(); paintBoard(); });
      filters.appendChild(b);
    });
  }
  function visibleTitles() {
    var q = state.q.toLowerCase();
    return (state.map.titles || []).filter(function (t) {
      if (q && t.name.toLowerCase().indexOf(q) < 0) return false;
      if (state.filter === "all") return true;
      if (state.filter === "stuck") return t.status === "stuck" || t.status === "slow";
      return t.step === state.filter;
    });
  }
  function paintBoard() {
    var list = visibleTitles();
    grid.textContent = "";
    secTitles.note.textContent = (state.map.titles || []).length + " in the pipeline";
    if (!list.length) {
      grid.appendChild(el("div", "sub", state.q ? "Nothing on the way matches \"" + state.q + "\". If it's already on Plex it has left the pipeline." : "Nothing here right now."));
    }
    list.slice(0, showAll ? 200 : 24).forEach(function (t, n) {
      var c = el("div", "card");
      c.style.animationDelay = Math.min(n, 12) * 25 + "ms";
      c.tabIndex = 0;
      var p = el("div", "poster");
      posterStyle(p, t);
      p.appendChild(el("span", "st " + t.status, TITLE_WORD[t.status] || t.status));
      if (typeof t.progress === "number" && t.progress > 0) {
        var bar = el("div", "bar"), fill = el("i");
        fill.style.width = Math.round(t.progress * 100) + "%";
        bar.appendChild(fill); p.appendChild(bar);
      }
      c.appendChild(p);
      var cap = el("div", "cap");
      cap.appendChild(el("b", null, t.name + (t.year ? " (" + t.year + ")" : "")));
      var st = stepById(t.step);
      cap.appendChild(el("span", null, (st ? st.name : "") + (t.detail ? " · " + t.detail : "")));
      cap.appendChild(el("span", null, t.note || ""));
      c.appendChild(cap);
      c.addEventListener("click", function () { openTitle(t.key); });
      c.addEventListener("keydown", function (e) { if (e.key === "Enter") openTitle(t.key); });
      grid.appendChild(c);
    });
    moreBtn.style.display = !showAll && list.length > 24 ? "" : "none";
    moreBtn.textContent = "Show all " + list.length;
  }
  moreBtn.addEventListener("click", function () { showAll = true; paintBoard(); });

  /* ---------- fixes that run by themselves ---------- */
  function paintAuto() {
    autoBox.textContent = "";
    var f = state.fixes;
    if (state.demo || !f) {
      secAuto.head.style.display = autoBox.style.display = state.demo ? "none" : "";
      if (!f) autoBox.appendChild(el("div", "runs", ""));
      return;
    }
    secAuto.head.style.display = autoBox.style.display = "";
    if (!f.installed) {
      var r = el("div", "arow");
      r.appendChild(el("div", "grow", "Automatic fixes aren't installed on this hub yet. Buttons above still read everything again."));
      autoBox.appendChild(r);
      return;
    }
    secAuto.note.textContent = "Safe fixes can run on their own; anything that removes waits for you";
    if (f.auto != null) {
      var mrow = el("div", "arow"), mg = el("div", "grow");
      mg.appendChild(el("b", null, "Let the hub fix things by itself"));
      mg.appendChild(el("small", null, f.auto ? "On: the fixes switched on below run when their problem shows up" : "Off: every fix waits for a press"));
      mrow.appendChild(mg);
      var msw = el("button", "switch" + (f.auto ? " on" : ""));
      msw.setAttribute("role", "switch"); msw.setAttribute("aria-checked", f.auto ? "true" : "false");
      msw.setAttribute("aria-label", "Let the hub fix things by itself");
      msw.addEventListener("click", function () { setAuto({id: null}, !f.auto, msw); });
      mrow.appendChild(msw);
      autoBox.appendChild(mrow);
    }
    (f.fixes || []).forEach(function (x) {
      var row = el("div", "arow" + (x.ready === false ? " notready" : "")), g = el("div", "grow");
      g.appendChild(el("b", null, x.label || x.id));
      var bits = [];
      var st = x.step && stepById(x.step);
      if (st) bits.push(st.name);
      var lr = x.last_run || x.last;
      var lt = lr && (lr.ended || lr.started || lr.at);
      if (lt) bits.push("last ran " + ago(lt) + (lr.auto ? " by itself" : lr.by ? " by " + lr.by : "") + (lr.message ? ": " + lr.message : ""));
      if (x.ready === false && x.not_ready) bits.push(x.not_ready);
      if (x.paused) bits.push("paused");
      if (x.auto_runs_24h) bits.push(x.auto_runs_24h + " run" + (x.auto_runs_24h === 1 ? "" : "s") + " by itself today");
      g.appendChild(el("small", null, bits.join(" · ")));
      row.appendChild(g);
      row.appendChild(el("span", "risk-" + (x.risk || "asks"), x.risk === "safe" ? "safe" : x.risk === "danger" ? "removes data" : "asks first"));
      var canAuto = x.can_auto !== false && x.risk !== "danger";
      if (canAuto) {
        var on = !!(x.auto || x.auto_on || x.runs_by_itself);
        var sw = el("button", "switch" + (on ? " on" : ""));
        sw.setAttribute("role", "switch"); sw.setAttribute("aria-checked", on ? "true" : "false");
        sw.setAttribute("aria-label", "Run " + (x.label || x.id) + " by itself");
        sw.addEventListener("click", function () { setAuto(x, !on, sw); });
        row.appendChild(sw);
      }
      autoBox.appendChild(row);
    });
    var runs = f.runs || [];
    if (runs.length) {
      var box = el("div", "runs");
      var hd = el("div"); hd.appendChild(el("b", null, "Recent fixes")); box.appendChild(hd);
      runs.slice(0, 8).forEach(function (r) {
        var line = (r.label || r.fix || "") + " · " + (r.auto ? "ran by itself" : r.by || "") + " · " + ago(r.ended || r.started || r.at) + " · " + (r.message || r.state || "") + (r.verified ? " ✓" : "");
        box.appendChild(el("div", null, line));
      });
      autoBox.appendChild(box);
    }
  }
  function setAuto(x, on, sw) {
    post("/admin/media/auto", {fix: x.id, on: on}).then(function (r) {
      say(r.message, r.ok);
      if (r.ok) { sw.classList.toggle("on", on); loadFixes(); }
    });
  }

  /* ---------- drawer: a step or a title ---------- */
  function openDrawer() { drawer.classList.add("open"); veil.classList.add("open"); drawer.setAttribute("aria-hidden", "false"); }
  function closeAll() {
    drawer.classList.remove("open"); veil.classList.remove("open"); modal.classList.remove("open");
    drawer.setAttribute("aria-hidden", "true"); state.sel = null; if (state.map) paintRiver();
  }
  veil.addEventListener("click", closeAll);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeAll(); });
  function drawerHead(title, sub1, artFor) {
    drawer.textContent = "";
    var head = el("div", "dhead"), x = el("button", "ghost x", "Close");
    x.addEventListener("click", closeAll);
    head.appendChild(x);
    var art = el("div", "art");
    if (artFor) { var mini = el("div", "mini"); posterStyle(mini, artFor); art.appendChild(mini); }
    var t = el("div"); t.appendChild(el("h2", null, title)); if (sub1) t.appendChild(el("div", "sub", sub1));
    art.appendChild(t); head.appendChild(art); drawer.appendChild(head);
    var body = el("div", "dbody"); drawer.appendChild(body);
    return body;
  }
  function openStep(id) {
    var s = stepById(id);
    if (!s) return;
    state.sel = id; paintRiver();
    var body = drawerHead(s.name, s.about + (s.service ? " · " + s.service : ""));
    var chip = el("span", "chip " + ({ok: "ok", slow: "warn", stuck: "bad"}[s.status] || "off"), s.word || STATUS_WORD[s.status]);
    body.appendChild(chip);
    body.appendChild(el("p", null, s.headline));
    if (s.meter && s.meter.total) {
      var pct = Math.min(100, Math.round(s.meter.used / s.meter.total * 100));
      var m = el("div", "meter" + (pct >= 97 ? " full" : pct >= 85 ? " high" : "")), fill = el("i");
      fill.style.width = "0%"; m.appendChild(fill); body.appendChild(m);
      requestAnimationFrame(function () { fill.style.width = pct + "%"; });
      body.appendChild(el("div", "sub", s.meter.used + " of " + s.meter.total + " " + (s.meter.unit || "") + " (" + pct + "%)"));
    }
    var c = s.counts || {}, kv = el("div", "kv");
    [["moving", "moving"], ["waiting", "waiting"], ["stuck", "stuck"], ["done_24h", "done today"]].forEach(function (k) {
      if (c[k[0]] == null) return;
      var d = el("div"); d.appendChild(el("b", null, String(c[k[0]]))); d.appendChild(el("span", null, k[1])); kv.appendChild(d);
    });
    if (s.rate) { var d2 = el("div"); d2.appendChild(el("b", null, (s.rate / 1048576).toFixed(1))); d2.appendChild(el("span", null, "MB/s")); kv.appendChild(d2); }
    if (kv.childNodes.length) body.appendChild(kv);
    (state.map.issues || []).filter(function (i) { return i.step === id; }).forEach(function (iss) {
      var box = el("div", "issue " + iss.status);
      box.style.margin = "12px 0";
      box.appendChild(el("h3", null, iss.title));
      if (iss.why) box.appendChild(el("p", null, iss.why));
      var fx = el("div", "fixes");
      (iss.fixes || []).forEach(function (f, k) { fx.appendChild(fixButton(iss, f, null, k === 0)); });
      box.appendChild(fx);
      body.appendChild(box);
    });
    var hist = (state.map.history || []).slice(-48);
    if (hist.length) {
      body.appendChild(el("h3", null, "Last day"));
      var cells = el("div", "cells");
      hist.forEach(function (h) { cells.appendChild(el("i", h.steps[id] || "unknown")); });
      body.appendChild(cells);
    }
    var ts = titlesAt(id);
    body.appendChild(el("h3", null, ts.length ? "Titles here (" + ts.length + ")" : "No titles here right now"));
    var ul = el("ul", "dlist");
    ts.slice(0, 60).forEach(function (t) {
      var li = el("li");
      li.appendChild(el("b", null, t.name));
      li.appendChild(el("span", null, t.note || TITLE_WORD[t.status]));
      li.addEventListener("click", function () { openTitle(t.key); });
      ul.appendChild(li);
    });
    body.appendChild(ul);
    openDrawer();
  }
  function openTitle(key) {
    var t = (state.map.titles || []).filter(function (x) { return x.key === key; })[0];
    var body = drawerHead(t ? t.name : "Loading…", t ? [t.year, t.kind === "show" ? "Show" : "Film", t.detail].filter(Boolean).join(" · ") : "", t);
    var holder = el("div", "sub", "Reading its journey…");
    body.appendChild(holder);
    openDrawer();
    fetchJSON("/admin/media/title.json?key=" + encodeURIComponent(key)).then(function (j) {
      holder.remove();
      if (j.error) { body.appendChild(el("p", null, j.error)); return; }
      if (j.note) body.appendChild(el("p", null, j.note));
      var jr = el("div", "journey");
      (j.journey || []).forEach(function (s) {
        var row = el("div", "jstep " + s.status), dot = el("div", "jdot", s.status === "ok" ? "✓" : s.status === "stuck" ? "!" : s.status === "now" ? "●" : "");
        row.appendChild(dot);
        var txt = el("div");
        txt.appendChild(el("b", null, s.name || (stepById(s.step) || {}).name || s.step));
        txt.appendChild(el("span", null, (s.note || "") + (s.at ? " · " + ago(s.at) : "")));
        row.appendChild(txt);
        jr.appendChild(row);
      });
      body.appendChild(jr);
      if (j.why) body.appendChild(el("p", null, j.why));
      var iss = j.issue ? issueById(j.issue) : null;
      var fixes = j.fixes && j.fixes.length ? j.fixes : iss ? iss.fixes : [];
      if (fixes && fixes.length) {
        var fx = el("div", "fixes");
        fixes.forEach(function (f, k) { fx.appendChild(fixButton(iss || {id: j.issue || ""}, f, key, k === 0)); });
        body.appendChild(fx);
      }
    });
  }

  /* ---------- pressing a fix ---------- */
  function openModal() { modal.classList.add("open"); veil.classList.add("open"); }
  function closeModal() { modal.classList.remove("open"); if (!drawer.classList.contains("open")) veil.classList.remove("open"); }
  function pressFix(issue, f, titleKey, btn) {
    if (state.demo) return demoFix(issue, f, btn);
    if (f.risk === "safe") return runFix(issue, f, titleKey, btn, null, false);
    btn.disabled = true;
    post("/admin/media/fix", {fix: f.id, issue: issue.id, title: titleKey, dry_run: true}).then(function (r) {
      btn.disabled = false;
      showPreview(issue, f, titleKey, r, btn);
    });
  }
  function showPreview(issue, f, titleKey, r, btn) {
    modal.textContent = "";
    modal.appendChild(el("h3", null, f.label));
    var pv = r.preview || {};
    modal.appendChild(el("p", null, pv.summary || f.confirm || r.message || "This changes things on the server."));
    if (pv.items && pv.items.length) {
      var ul = el("ul");
      pv.items.slice(0, 200).forEach(function (it) {
        var li = el("li"); li.appendChild(el("b", null, it.name || "")); li.appendChild(el("span", null, it.detail || "")); ul.appendChild(li);
      });
      modal.appendChild(ul);
    }
    if (r.ok === false && r.state !== "needs_confirm" && r.state !== "preview") {
      modal.appendChild(el("p", null, r.message || "This fix can't run right now."));
    }
    var act = el("div", "mact"), no = el("button", "ghost", "Not now"),
        go = el("button", "fix" + (f.risk === "danger" ? " danger" : ""), f.risk === "danger" ? "Yes, remove them" : "Do it");
    no.addEventListener("click", closeModal);
    go.addEventListener("click", function () { runFix(issue, f, titleKey, btn, r.token || null, true); });
    if (r.ok === false && r.state !== "needs_confirm" && r.state !== "preview") go.disabled = true;
    act.appendChild(no); act.appendChild(go); modal.appendChild(act);
    openModal();
  }
  function progress(f, r) {
    modal.textContent = "";
    modal.appendChild(el("h3", null, f.label));
    modal.appendChild(el("p", null, r.message || "Working…"));
    var ul = el("ul", "msteps");
    (r.steps || []).forEach(function (s) { ul.appendChild(el("li", s.state || "", s.text)); });
    if (!(r.steps || []).length) ul.appendChild(el("li", "running", "Working on it"));
    modal.appendChild(ul);
    var act = el("div", "mact"), close = el("button", "ghost", "Close (it keeps going)");
    close.addEventListener("click", closeModal);
    act.appendChild(close); modal.appendChild(act);
    openModal();
  }
  function runFix(issue, f, titleKey, btn, token, fromModal) {
    btn.disabled = true;
    var old = btn.firstChild.textContent;
    btn.firstChild.textContent = "Working…";
    if (fromModal) progress(f, {message: "Starting…"});
    post("/admin/media/fix", {fix: f.id, issue: issue.id, title: titleKey, confirm: token}).then(function (r) {
      btn.disabled = false; btn.firstChild.textContent = old;
      if (r.state === "needs_confirm" || r.state === "preview") return showPreview(issue, f, titleKey, r, btn);
      if (r.state === "running" && r.run) { progress(f, r); return poll(r.run, f, issue); }
      finish(r, f, issue);
    });
  }
  function poll(id, f, issue) {
    setTimeout(function () {
      fetchJSON("/admin/media/run.json?id=" + encodeURIComponent(id)).then(function (r) {
        if (r.error) return finish({ok: false, message: r.error}, f, issue);
        if (r.state === "done" || r.state === "failed") return finish(r, f, issue);
        if (modal.classList.contains("open")) progress(f, r);
        poll(id, f, issue);
      });
    }, 1500);
  }
  function finish(r, f, issue) {
    var good = r.ok !== false && r.state !== "failed";
    if (modal.classList.contains("open")) {
      progress(f, r);
      setTimeout(closeModal, good ? 1400 : 4000);
    }
    say(r.message || (good ? "Done." : "That didn't work."), good);
    if (good) {
      var card = issuesBox.querySelector("[data-issue=\"" + (issue.id || "").replace(/["\\]/g, "") + "\"]");
      if (card) card.classList.add("fixed");
    }
    if (r.map) apply(r.map); else load(false);
    loadFixes();
  }

  /* Example mode: the fix pretends, the map heals, so the page can be seen working without touching anything. */
  function demoFix(issue, f, btn) {
    var go = function () {
      progress(f, {message: "Example only: nothing on the hub changes.", steps: [
        {text: "Read what is there", state: "done"}, {text: f.label, state: "running"}, {text: "Check it worked", state: ""}]});
      setTimeout(function () {
        var m = state.map;
        m.issues = m.issues.filter(function (i) { return i.id !== issue.id; });
        var others = m.issues.some(function (i) { return i.step === issue.step; });
        m.steps.forEach(function (s) {
          if (s.id === issue.step && !others) { s.counts = {moving: (s.counts || {}).stuck || 0, stuck: 0}; s.status = "ok"; s.word = "Flowing"; s.headline = "Flowing again"; if (s.meter && s.meter.unit === "GB") s.meter.used = 951; }
        });
        var i = stepIndex(issue.step);
        m.titles.forEach(function (t) {
          if (t.issue === issue.id) { t.status = "moving"; t.step = m.steps[Math.min(6, i + 1)].id; t.note = "On its way again"; t.issue = null; t.progress = 0.1; }
        });
        var worst = m.steps.reduce(function (a, s) { return ({stuck: 4, slow: 3}[s.status] || 0) > ({stuck: 4, slow: 3}[a.status] || 0) ? s : a; }, m.steps[0]);
        m.status = worst.status === "stuck" || worst.status === "slow" ? worst.status : "ok";
        m.headline = m.issues.length ? m.issues[0].title : "Everything is flowing";
        finish({ok: true, message: "Example: " + f.label + ". Done.", steps: [
          {text: "Read what is there", state: "done"}, {text: f.label, state: "done"}, {text: "Check it worked", state: "done"}], map: m}, f, issue);
      }, 1800);
    };
    if (f.risk === "safe") return go();
    modal.textContent = "";
    modal.appendChild(el("h3", null, f.label));
    modal.appendChild(el("p", null, f.confirm || "This changes things on the server."));
    var act = el("div", "mact"), no = el("button", "ghost", "Not now"), yes = el("button", "fix" + (f.risk === "danger" ? " danger" : ""), "Do it (example)");
    no.addEventListener("click", closeModal); yes.addEventListener("click", go);
    act.appendChild(no); act.appendChild(yes); modal.appendChild(act);
    openModal();
  }

  var toastTimer;
  function say(text, good) {
    toast.textContent = text;
    toast.className = "toast show " + (good ? "good" : "bad");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toast.className = "toast"; }, good ? 4000 : 7000);
  }

  /* ---------- data ---------- */
  function fetchJSON(url) {
    return fetch(url, {credentials: "same-origin", headers: {Accept: "application/json"}}).then(function (r) {
      if (r.status === 401) { location.reload(); return {error: "Sign in again"}; }
      return r.json();
    }).catch(function () { return {error: "The hub didn't answer. It may be restarting."}; });
  }
  function post(url, body) {
    return fetch(url, {method: "POST", credentials: "same-origin", headers: {"Content-Type": "application/json", "X-CSRF": CSRF},
                       body: JSON.stringify(body)}).then(function (r) { return r.json(); })
      .catch(function () { return {ok: false, message: "The hub didn't answer. It may be restarting."}; });
  }
  function apply(m) {
    if (!m || !m.steps) return;
    var first = !state.map;
    state.map = m;
    if (first) buildRiver();
    paintTop(); paintRiver(); paintIssues(); paintRibbon(); paintFilters(); paintBoard(); paintAuto();
  }
  function load(fresh) {
    if (state.busy) return Promise.resolve();
    state.busy = true;
    var url = "/admin/media/map.json" + (state.demo ? "?demo=1" : fresh ? "?fresh=1" : "");
    return fetchJSON(url).then(function (m) {
      state.busy = false; state.lastFetch = Date.now();
      if (m.error) { say(m.error, false); return; }
      apply(m);
    });
  }
  function loadFixes() {
    if (state.demo) return;
    fetchJSON("/admin/media/fixes.json").then(function (f) { if (!f.error) { state.fixes = f; if (state.map) paintAuto(); } });
  }
  recheck.addEventListener("click", function () {
    if (state.demo) { say("Example data doesn't change. Press Back to live first.", false); return; }
    recheck.disabled = true; recheck.textContent = "Reading…";
    load(true).then(function () { recheck.disabled = false; recheck.textContent = "Read everything now"; say("Read everything again.", true); });
  });
  demoBtn.addEventListener("click", function () {
    state.demo = !state.demo; closeAll();
    Object.keys(dots).forEach(function (k) { dots[k].leaving = performance.now(); });
    load(false);
    if (!state.demo) loadFixes();
  });
  search.addEventListener("input", function () {
    state.q = search.value.trim(); showAll = false; paintBoard();
    var q = state.q.toLowerCase();
    Object.keys(dots).forEach(function (k) {
      var d = dots[k]; d.g.style.filter = q && d.t.name.toLowerCase().indexOf(q) < 0 ? "opacity(.15)" : "";
    });
  });
  search.addEventListener("keydown", function (e) {
    if (e.key !== "Enter") return;
    var l = visibleTitles();
    if (l.length) openTitle(l[0].key);
    else say("It isn't on the way. If it's already on Plex it left the pipeline; if nobody asked for it, ask in the app.", false);
  });

  setInterval(function () {
    var w = document.getElementById("pm-when");
    if (w && state.map) w.textContent = " · read " + ago(state.map.at);
    if (!state.demo && !document.hidden && Date.now() - state.lastFetch > 15000) load(false);
  }, 5000);
  setInterval(loadFixes, 60000);

  try { apply(JSON.parse(document.getElementById("pm-boot").textContent)); state.lastFetch = Date.now(); }
  catch (e) { load(false); }
  loadFixes();
  if (/[?&]example=1/.test(location.search)) demoBtn.click();
  requestAnimationFrame(frame);
})();
