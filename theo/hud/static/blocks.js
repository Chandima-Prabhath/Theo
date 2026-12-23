/* Block renderer: draws a validated block tree with DOM text nodes only (never HTML strings). */
(() => {
  const NS = "http://www.w3.org/2000/svg";
  const el = (tag, cls, s) => { const e = document.createElement(tag); if (cls) e.className = cls; if (s != null) e.textContent = s; return e; };
  const svg = (tag, attrs) => { const e = document.createElementNS(NS, tag); for (const k in attrs || {}) e.setAttribute(k, attrs[k]); return e; };
  const safeUrl = (u) => { try { const x = new URL(u); return (x.protocol === "http:" || x.protocol === "https:") ? x.href : ""; } catch (_) { return ""; } };
  const PALETTE = ["#5b9dff", "#a78bfa", "#ff7ac6", "#b6f35c", "#ffc857", "#ff6b6b"];
  const fmt = (n) => (Math.abs(n) >= 1000 ? Math.round(n).toLocaleString("en") : String(Math.round(n * 100) / 100));

  // **bold**, *italic*, `code`: parsed into elements, so no markup from the model is ever interpreted
  function inline(parent, text) {
    const rx = /(\*\*[^*]+\*\*|\*[^*\n]+\*|`[^`]+`)/g;
    String(text || "").split(rx).forEach((part) => {
      if (!part) return;
      if (part.startsWith("**") && part.endsWith("**") && part.length > 4) parent.append(el("strong", "", part.slice(2, -2)));
      else if (part.startsWith("`") && part.endsWith("`") && part.length > 2) parent.append(el("code", "", part.slice(1, -1)));
      else if (part.startsWith("*") && part.endsWith("*") && part.length > 2) parent.append(el("em", "", part.slice(1, -1)));
      else parent.append(document.createTextNode(part));
    });
    return parent;
  }

  function chart(b) {
    const wrap = el("div", "b-chart"), W = 420, H = 200, pad = 28;
    const kind = b.kind, series = b.series || [], labels = b.labels || [];
    const n = Math.max(labels.length, ...series.map(s => s.values.length), 1);
    if (kind === "pie") {
      const vals = (series[0] || { values: [] }).values.map(v => Math.max(0, v)), tot = vals.reduce((a, c) => a + c, 0) || 1;
      const s = svg("svg", { viewBox: "0 0 240 200" }); let a0 = -Math.PI / 2;
      vals.forEach((v, i) => {
        const a1 = a0 + (v / tot) * Math.PI * 2, big = a1 - a0 > Math.PI ? 1 : 0, r = 80, cx = 100, cy = 100;
        const p = svg("path", { d: `M${cx} ${cy} L${cx + r * Math.cos(a0)} ${cy + r * Math.sin(a0)} A${r} ${r} 0 ${big} 1 ${cx + r * Math.cos(a1)} ${cy + r * Math.sin(a1)} Z`, fill: PALETTE[i % 6], opacity: ".85", stroke: "#060811", "stroke-width": "2", class: "slice", style: "--k:" + i });
        const t = svg("title"); t.textContent = (labels[i] || "") + ": " + fmt(v); p.append(t); s.append(p); a0 = a1;
      });
      wrap.append(s); const lg = el("div", "legend");
      vals.forEach((v, i) => { const x = el("span"); const sw = el("span", "sw"); sw.style.background = PALETTE[i % 6]; x.append(sw, document.createTextNode((labels[i] || "") + " " + Math.round(v / tot * 100) + "%")); lg.append(x); });
      wrap.append(lg); return wrap;
    }
    const all = series.flatMap(s => s.values), max = Math.max(...all, 0, 1e-9), min = Math.min(...all, 0);
    const span = (max - min) || 1, y = (v) => H - pad - ((v - min) / span) * (H - pad * 2), x = (i) => pad + (n === 1 ? (W - pad * 2) / 2 : i * (W - pad * 2) / (n - 1));
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}` });
    if (kind !== "spark") {
      for (let g = 0; g <= 3; g++) { const gy = pad + g * (H - pad * 2) / 3; s.append(svg("line", { x1: pad, x2: W - pad, y1: gy, y2: gy, stroke: "rgba(150,180,255,.14)" }));
        const t = svg("text", { x: 2, y: gy + 3, fill: "#53627f", "font-size": "9" }); t.textContent = fmt(max - g * span / 3); s.append(t); }
      labels.forEach((l, i) => { if (n > 12 && i % 2) return; const t = svg("text", { x: kind === "bar" ? pad + (i + .5) * (W - pad * 2) / n : x(i), y: H - 8, "text-anchor": "middle", fill: "#8b9cc0", "font-size": "9" }); t.textContent = l.slice(0, 10); s.append(t); });
    }
    series.forEach((se, si) => {
      const col = PALETTE[si % 6];
      if (kind === "bar") {
        const bw = (W - pad * 2) / n / (series.length + .4);
        se.values.forEach((v, i) => { const bx = pad + i * (W - pad * 2) / n + si * bw + bw * .2, top = y(Math.max(v, 0)), r = svg("rect", { x: bx, y: top, width: Math.max(2, bw * .9), height: Math.max(1, y(Math.min(v, 0)) - top), rx: 3, fill: col, opacity: ".85", class: "cbar", style: "--k:" + i });
          const t = svg("title"); t.textContent = (labels[i] || "") + ": " + fmt(v) + (b.unit || ""); r.append(t); s.append(r); });
      } else {
        const pts = se.values.map((v, i) => [x(i), y(v)]);
        if (kind === "area" && pts.length > 1) s.append(svg("path", { d: `M${pts[0][0]} ${H - pad} ` + pts.map(p => `L${p[0]} ${p[1]}`).join(" ") + ` L${pts[pts.length - 1][0]} ${H - pad} Z`, fill: col, opacity: ".18", class: "area" }));
        s.append(svg("polyline", { points: pts.map(p => p.join(",")).join(" "), fill: "none", stroke: col, "stroke-width": kind === "spark" ? "2" : "2.5", "stroke-linejoin": "round", "stroke-linecap": "round", pathLength: "1" }));
        if (kind !== "spark") pts.forEach((p, i) => { const c = svg("circle", { cx: p[0], cy: p[1], r: 3, fill: col, class: "pt", style: "--k:" + i }); const t = svg("title"); t.textContent = (labels[i] || "") + ": " + fmt(se.values[i]) + (b.unit || ""); c.append(t); s.append(c); });
      }
    });
    wrap.append(s);
    if (series.length > 1 || (series[0] && series[0].name)) { const lg = el("div", "legend"); series.forEach((se, i) => { const x = el("span"); const sw = el("span", "sw"); sw.style.background = PALETTE[i % 6]; x.append(sw, document.createTextNode(se.name)); lg.append(x); }); wrap.append(lg); }
    return wrap;
  }

  function gauge(b) {
    const w = el("div", "b-gauge"), frac = Math.max(0, Math.min(1, b.value / (b.max || 100))), r = 38, C = 2 * Math.PI * r;
    const s = svg("svg", { viewBox: "0 0 100 100" });
    s.append(svg("circle", { cx: 50, cy: 50, r, fill: "none", stroke: "rgba(150,180,255,.16)", "stroke-width": 9 }));
    s.append(svg("circle", { cx: 50, cy: 50, r, fill: "none", stroke: "var(--accent)", "stroke-width": 9, "stroke-linecap": "round", "stroke-dasharray": `0 ${C}`, transform: "rotate(-90 50 50)", style: "transition: stroke-dasharray 1.1s cubic-bezier(.22,.9,.24,1)", filter: "drop-shadow(0 0 5px var(--accent))" }));
    const fg = s.lastChild; requestAnimationFrame(() => requestAnimationFrame(() => fg.setAttribute("stroke-dasharray", `${C * frac} ${C}`)));
    const t = svg("text", { x: 50, y: 56, "text-anchor": "middle", fill: "#e8f0ff", "font-size": "20", "font-weight": "700" }); t.textContent = fmt(b.value) + (b.unit || ""); s.append(t);
    w.append(s, el("span", "gl", b.label)); return w;
  }

  // numbers count up from zero the first time a stat appears
  function countUp(node, text) {
    const m = /^(-?)(\d[\d,]*)(\.\d+)?$/.exec(String(text).trim());
    if (!m || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const to = parseFloat(String(text).replace(/,/g, "")), dec = m[3] ? m[3].length - 1 : 0, t0 = performance.now(), dur = 900;
    const step = (t) => { const k = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - k, 3), n = to * e;
      node.firstChild.nodeValue = (dec ? n.toFixed(dec) : Math.round(n).toLocaleString("en")).replace(/,/g, m[2].includes(",") ? "," : "");
      if (k < 1) requestAnimationFrame(step); else node.firstChild.nodeValue = String(text); };
    requestAnimationFrame(step);
  }
  const ICON = {
    sunny: () => [svg("circle", { class: "sun", cx: 36, cy: 36, r: 13 }), ...[0, 45, 90, 135, 180, 225, 270, 315].map(a => svg("line", { x1: 36 + 20 * Math.cos(a * Math.PI / 180), y1: 36 + 20 * Math.sin(a * Math.PI / 180), x2: 36 + 27 * Math.cos(a * Math.PI / 180), y2: 36 + 27 * Math.sin(a * Math.PI / 180), stroke: "#ffc857", "stroke-width": 3, "stroke-linecap": "round" }))],
    cloud: () => [svg("path", { class: "cloud", d: "M20 52a12 12 0 0 1 2-24 16 16 0 0 1 30 4 10 10 0 0 1-2 20z" })],
    night: () => [svg("path", { class: "moon", d: "M44 14a24 24 0 1 0 14 40A20 20 0 0 1 44 14z" })],
    wind: () => [svg("path", { class: "line", d: "M10 28h38a8 8 0 1 0-8-8" }), svg("path", { class: "line", d: "M10 42h46a8 8 0 1 1-8 8", style: "animation-delay:.4s" })],
    rain: () => [...ICON.cloud().map(x => (x.setAttribute("transform", "translate(0 -8)"), x)), ...[24, 36, 48].map((x, i) => svg("line", { class: "drop", x1: x, y1: 50, x2: x - 3, y2: 58, style: "animation-delay:" + i * .25 + "s" }))],
    storm: () => [...ICON.cloud().map(x => (x.setAttribute("transform", "translate(0 -8)"), x)), svg("path", { class: "bolt", d: "M38 44l-8 12h7l-3 12 12-16h-8l4-8z", transform: "translate(0 -6)" })],
    snow: () => [...ICON.cloud().map(x => (x.setAttribute("transform", "translate(0 -8)"), x)), ...[24, 36, 48].map((x, i) => svg("circle", { class: "flake", cx: x, cy: 52, r: 2.5, style: "animation-delay:" + i * .5 + "s" }))],
    fog: () => [20, 32, 44].map((y, i) => svg("line", { class: "line", x1: 12 + i * 4, y1: y, x2: 60 - i * 4, y2: y, style: "animation-delay:" + i * .3 + "s" })),
  };
  const wicon = (c, cls) => { const s = svg("svg", { viewBox: "0 0 72 72", class: cls || "wi" }); (ICON[c === "cloudy" ? "cloud" : c] || ICON.cloud)().forEach(n => s.append(n)); return s; };
  const pad2s = (n) => String(n).padStart(2, "0");
  const fmtT = (s) => (s >= 3600 ? pad2s(Math.floor(s / 3600)) + ":" : "") + pad2s(Math.floor(s % 3600 / 60)) + ":" + pad2s(Math.floor(s % 60));

  function timer(b) {
    const d = el("div", "b-timer"), ring = el("div", "ring"), sv = svg("svg", { viewBox: "0 0 100 100" }), R = 44, C = 2 * Math.PI * R;
    const bg = svg("circle", { class: "bgc", cx: 50, cy: 50, r: R }), fg = svg("circle", { class: "fg", cx: 50, cy: 50, r: R, "stroke-dasharray": C, "stroke-dashoffset": 0 });
    sv.append(bg, fg); const t = el("div", "t"), lab = el("div", "l", b.label || (b.mode === "pomodoro" ? "focus" : b.mode)), ctl = el("div", "ctl");
    ring.append(sv, t); const go = el("button", "b-btn", "Start"), reset = el("button", "b-btn", "Reset"); go.type = reset.type = "button"; ctl.append(go, reset); d.append(ring, lab, ctl);
    let phase = "work", total = b.mode === "pomodoro" ? b.work * 60 : b.seconds, left = total, elapsed = 0, run = false, last = 0, id = 0;
    const draw = () => { const shown = b.mode === "stopwatch" ? elapsed : left; t.textContent = fmtT(shown);
      fg.setAttribute("stroke-dashoffset", String(b.mode === "stopwatch" ? C * (1 - (elapsed % 60) / 60) : C * (1 - left / total))); d.classList.toggle("rest", phase === "rest"); };
    const stop = () => { run = false; clearInterval(id); go.textContent = "Start"; d.classList.remove("running"); };
    const tick = () => { const now = performance.now(), dt = (now - last) / 1000; last = now;
      if (b.mode === "stopwatch") elapsed += dt; else { left -= dt;
        if (left <= 0) { if (b.mode === "pomodoro") { phase = phase === "work" ? "rest" : "work"; total = left = (phase === "work" ? b.work : b.rest) * 60; lab.textContent = phase === "work" ? "focus" : "break"; } else { left = 0; stop(); d.classList.add("done"); lab.textContent = "time!"; } } }
      draw(); };
    go.onclick = () => { if (run) return stop(); d.classList.remove("done"); run = true; last = performance.now(); id = setInterval(tick, 250); go.textContent = "Pause"; d.classList.add("running"); };
    reset.onclick = () => { stop(); d.classList.remove("done"); phase = "work"; total = left = b.mode === "pomodoro" ? b.work * 60 : b.seconds; elapsed = 0; lab.textContent = b.label || (b.mode === "pomodoro" ? "focus" : b.mode); draw(); };
    draw(); return d;
  }
  function weather(b) {
    const d = el("div", "b-weather"), now = el("div", "now"), mid = el("div");
    now.append(wicon(b.condition), mid); const big = el("div", "big", b.temp + "°"); big.append(el("small", "", b.unit)); mid.append(big, el("div", "where", b.place), el("div", "cond", b.condition === "night" ? "clear night" : b.condition));
    d.append(now); const meta = el("div", "meta"); [["H", b.high && b.high + "°"], ["L", b.low && b.low + "°"], ["Humidity", b.humidity && b.humidity + "%"], ["Wind", b.wind]].forEach(([k, v]) => { if (v) meta.append(el("span", "", k + " " + v)); }); if (meta.children.length) d.append(meta);
    if (b.forecast && b.forecast.length) { const fc = el("div", "fc"); b.forecast.forEach(f => { const c = el("div"); c.append(el("div", "", f.day), wicon(f.condition, "wi"), el("div", "", f.temp + "°")); fc.append(c); }); d.append(fc); }
    return d;
  }
  function terminal(b) {
    const w = el("div", "b-term"), out = el("div", "out"); if (b.title) w.append(el("div", "tt", b.title)); w.append(out);
    const reduceM = matchMedia("(prefers-reduced-motion: reduce)").matches; let i = 0, row = null, ch = 0, timer = 0;
    const type = () => { if (!w.isConnected && i > 0) return clearInterval(timer);
      if (!row) { if (i >= b.lines.length) return clearInterval(timer); row = el("div", "cur"); row.append(el("span", "p", b.prompt || "$")); row.dataset.txt = b.lines[i]; row.append(document.createTextNode("")); out.append(row); ch = 0; }
      const full = row.dataset.txt; ch += 2; row.lastChild.nodeValue = full.slice(0, ch);
      if (ch >= full.length) { row.classList.remove("cur"); row = null; i++; if (i >= b.lines.length) { clearInterval(timer); const e = el("div", "cur"); e.append(el("span", "p", b.prompt || "$")); out.append(e); } } };
    if (reduceM) { b.lines.forEach(l => { const r = el("div"); r.append(el("span", "p", b.prompt || "$"), document.createTextNode(l)); out.append(r); }); } else timer = setInterval(type, 22);
    return w;
  }
  function ticker(b) { const w = el("div", "b-ticker"), tr = el("div", "track"); b.items.forEach(t => tr.append(el("span", "", t))); tr.style.setProperty("--dur", Math.max(14, b.items.join("").length * .28) + "s"); w.append(tr); return w; }
  function equalizer(b) { const d = el("div", "b-eq" + (b.active ? "" : " off")), bars = el("div", "bars"); for (let i = 0; i < b.bars; i++) { const x = el("i"); x.style.setProperty("--d", (.55 + ((i * 37) % 70) / 100) + "s"); x.style.setProperty("--w", ((i * 53) % 90) / -100 + "s"); bars.append(x); } d.append(bars); if (b.label) d.append(el("div", "l", b.label)); return d; }
  function radar(b) {
    const w = el("div", "b-radar"), n = b.axes.length, c = 110, R = 80, s = svg("svg", { viewBox: "0 0 220 220" }), pt = (i, v) => { const a = -Math.PI / 2 + i * 2 * Math.PI / n; return [c + Math.cos(a) * R * v, c + Math.sin(a) * R * v]; };
    [.25, .5, .75, 1].forEach(k => s.append(svg("polygon", { class: "web", points: b.axes.map((_, i) => pt(i, k).join(",")).join(" ") })));
    b.axes.forEach((a, i) => { const [x, y] = pt(i, 1), [lx, ly] = pt(i, 1.22); s.append(svg("line", { class: "web", x1: c, y1: c, x2: x, y2: y })); const t = svg("text", { x: lx, y: ly + 3, "text-anchor": "middle" }); t.textContent = a.label; s.append(t); });
    const poly = svg("polygon", { class: "shape", points: b.axes.map((a, i) => pt(i, a.value / 100).join(",")).join(" ") }); const tt = svg("title"); tt.textContent = b.name || ""; poly.append(tt); s.append(poly); w.append(s); return w;
  }
  function heatmap(b) {
    const w = el("div", "b-heat"), all = b.rows.flat(), mx = Math.max(...all, 1e-9), mn = Math.min(...all, 0), n = Math.max(...b.rows.map(r => r.length)); let k = 0;
    if (b.col_labels.length) { const r = el("div", "row"); r.style.setProperty("--n", n); r.append(el("span")); for (let i = 0; i < n; i++) r.append(el("span", "cl", b.col_labels[i] || "")); w.append(r); }
    b.rows.forEach((row, ri) => { const r = el("div", "row"); r.style.setProperty("--n", n); r.append(el("span", "rl", b.row_labels[ri] || ""));
      for (let i = 0; i < n; i++) { const v = row[i] == null ? mn : row[i], c = el("span", "cell"); c.style.setProperty("--a", (.06 + .9 * (v - mn) / ((mx - mn) || 1)).toFixed(2)); c.style.setProperty("--k", k++); c.title = String(v); r.append(c); } w.append(r); });
    return w;
  }
  function rating(b) { const d = el("div", "b-rating"), st = el("div", "stars"); for (let i = 0; i < b.max; i++) { const x = el("span", i + .5 <= b.value ? "on" : "", "★"); x.style.setProperty("--k", i); st.append(x); } d.append(st); if (b.label) d.append(el("span", "", b.label + " · " + fmt(b.value) + "/" + b.max)); return d; }
  function avatars(b) { const d = el("div", "b-avatars"); b.items.forEach(i => { const a = el("div", "a"), c = el("span", "c", (i.name || "?").slice(0, 1).toUpperCase()), t = el("div"); t.append(el("span", "", i.name)); if (i.role) t.append(el("small", "", i.role)); a.append(c, t); d.append(a); }); return d; }
  function sticky(b) { const d = el("div", "b-sticky " + b.color); d.style.setProperty("--rot", ((b.text.length * 7) % 5 - 2.5) + "deg"); if (b.title) d.append(el("b", "", b.title)); d.append(inline(el("div"), b.text)); return d; }
  function nowplaying(b) {
    const d = el("div", "b-np"), im = safeUrl(b.image), a = im ? el("img", "art") : el("div", "art"); if (im) { a.src = im; a.alt = ""; a.referrerPolicy = "no-referrer"; }
    const inn = el("div", "in"), pr = el("i", "pr"), f = el("b"); f.style.width = b.progress + "%"; pr.append(f);
    inn.append(el("div", "t", b.title)); if (b.artist) inn.append(el("div", "a", b.artist)); inn.append(equalizer({ bars: 18, label: "", active: true }), pr); d.append(a, inn); return d;
  }
  function orbit(b) {
    const d = el("div", "b-orbit"), sp = el("div", "spin"); d.append(el("div", "ring")); const n = b.items.length || 1;
    b.items.forEach((t, i) => { const a = i * 2 * Math.PI / n - Math.PI / 2, nd = el("div", "node"); nd.style.transform = `translate(${Math.cos(a) * 38}cqw, ${Math.sin(a) * 38}cqw)`; nd.style.left = "50%"; nd.style.top = "50%"; nd.append(el("span", "", t)); sp.append(nd); });
    d.style.containerType = "inline-size"; d.append(sp, el("div", "core", b.center)); return d;
  }
  function gallery(b) { const g = el("div", "b-gallery"); b.items.forEach(i => { const f = el("figure"), im = el("img"); im.src = i.url; im.alt = i.caption || ""; im.loading = "lazy"; im.referrerPolicy = "no-referrer"; f.append(im); if (i.caption) f.append(el("figcaption", "", i.caption)); g.append(f); }); return g; }
  function poll(b, ctx) {
    const d = el("div", "b-poll"), tot = b.options.reduce((a, o) => a + o.votes, 0) || 1; if (b.question) d.append(el("div", "q", b.question));
    b.options.forEach(o => { const x = el("button"), bar = el("i"); bar.style.setProperty("--w", "0%"); requestAnimationFrame(() => requestAnimationFrame(() => bar.style.setProperty("--w", Math.round(o.votes / tot * 100) + "%")));
      x.type = "button"; x.append(bar, el("span", "", o.label), el("span", "", o.votes ? Math.round(o.votes / tot * 100) + "%" : "")); x.onclick = () => ctx.send({ type: "say", text: "I vote: " + o.label }); d.append(x); });
    return d;
  }

  // A srcdoc frame inherits the page's policy (which allows https images), so its own page could still smuggle data out
  // through an image URL. This policy is stricter and comes first: nothing leaves the frame, only data: and blob: images.
  const FRAME_CSP = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data: blob:; connect-src \'none\'; frame-src \'none\'; base-uri \'none\'">';
  const renderers = {
    timer, weather, worldclock: (b) => { const d = el("div", "b-world"); b.zones.forEach(z => { const c = el("div"), n = el("div", "n", "--:--"); n.dataset.clock = z.tz || ""; c.append(n, el("div", "l", z.label || z.tz)); d.append(c); }); return d; },
    terminal, ticker, equalizer, radar, heatmap, rating, avatars, sticky, nowplaying, orbit, gallery, poll,
    badge: (b) => el("span", "b-badge " + b.tone, b.text),
    heading: (b) => el("div", "b-heading h" + b.level, b.text),
    text: (b) => { const d = el("div", "b-text"); String(b.text).split(/\n{2,}/).forEach(p => d.append(inline(el("p"), p))); return d; },
    stat: (b) => { const d = el("div", "b-stat"), v = el("div", "v", b.value); countUp(v, b.value);
      if (b.unit) v.append(el("small", "", b.unit)); d.append(el("div", "l", b.label), v);
      if (b.delta) d.append(el("div", "d tone-" + (b.tone === "neutral" ? (b.delta.startsWith("-") ? "bad" : "good") : b.tone), b.delta));
      if (b.hint) d.append(el("div", "h", b.hint)); return d; },
    gauge, chart,
    progress: (b) => { const d = el("div", "b-progress"), row = el("div", "row"), bar = el("i"), f = el("b");
      row.append(el("span", "", b.label), el("span", "", fmt(b.value) + " / " + fmt(b.max) + (b.unit || ""))); f.style.width = Math.max(0, Math.min(100, b.value / b.max * 100)) + "%"; bar.append(f); d.append(row, bar); return d; },
    table: (b) => { const d = el("div", "b-table"), t = el("table"); if (b.columns.length) { const tr = el("tr"); b.columns.forEach(c => tr.append(el("th", "", c))); const th = el("thead"); th.append(tr); t.append(th); }
      const tb = el("tbody"); b.rows.forEach(r => { const tr = el("tr"); r.forEach(c => tr.append(el("td", "", c))); tb.append(tr); }); t.append(tb); d.append(t); return d; },
    list: (b) => { const ul = el(b.ordered && !b.checkable ? "ol" : "ul", "b-list" + (b.checkable ? " check" : ""));
      b.items.forEach(it => { const li = el("li"); inline(li, it.text); if (it.done) li.classList.add("done"); if (b.checkable) li.onclick = () => li.classList.toggle("done"); ul.append(li); }); return ul; },
    kv: (b) => { const d = el("dl", "b-kv"); b.pairs.forEach(p => { d.append(el("dt", "", p[0]), el("dd", "", p[1])); }); return d; },
    steps: (b) => { const ol = el("ol", "b-steps"); b.items.forEach(i => { const li = el("li", i.done ? "done" : ""); li.append(el("div", "t", i.title)); if (i.text) li.append(el("div", "x", i.text)); ol.append(li); }); return ol; },
    timeline: (b) => { const d = el("div", "b-timeline"); b.items.forEach(i => { const e = el("div", "e"); if (i.time) e.append(el("div", "tm", i.time)); e.append(el("div", "t", i.title)); if (i.text) e.append(el("div", "x", i.text)); d.append(e); }); return d; },
    cards: (b, ctx) => { const g = el("div", "b-cards"); b.items.forEach(i => {
      const u = safeUrl(i.url), c = el("div", "b-card"), host = u ? el("a") : null, im = safeUrl(i.image);
      if (im) { const img = el("img"); img.src = im; img.alt = ""; img.loading = "lazy"; img.referrerPolicy = "no-referrer"; (host || c).append(img); }
      const inn = el("div", "in"); if (i.badge) inn.append(el("span", "badge", i.badge)); inn.append(el("div", "t", i.title)); if (i.text) inn.append(el("div", "x", i.text));
      if (host) { host.href = u; host.target = "_blank"; host.rel = "noopener noreferrer"; host.append(inn); c.append(host); const rd = el("button", "mini", "read here"); rd.onclick = () => ctx.send({ type: "open", url: u }); inn.append(rd); } else c.append(inn);
      g.append(c); }); return g; },
    image: (b) => { const f = el("figure", "b-image"), img = el("img"); img.src = b.url; img.alt = b.caption || ""; img.loading = "lazy"; img.referrerPolicy = "no-referrer"; f.append(img); if (b.caption) f.append(el("figcaption", "", b.caption)); return f; },
    code: (b) => el("pre", "code", b.text),
    callout: (b) => { const d = el("div", "b-callout " + b.tone); if (b.title) d.append(el("div", "t", b.title)); d.append(inline(el("div"), b.text)); return d; },
    quote: (b) => { const q = el("blockquote", "b-quote", b.text); if (b.by) q.append(el("cite", "", b.by)); return q; },
    tags: (b) => { const d = el("div", "b-tags"); b.items.forEach(t => d.append(el("span", "chip", t))); return d; },
    countdown: (b) => { const d = el("div", "b-count"), n = el("div", "n", "--"); d.append(n, el("div", "l", b.label)); d.dataset.to = b.to; n.dataset.cd = "1"; return d; },
    clock: (b) => { const d = el("div", "b-count"), n = el("div", "n", "--:--"); n.dataset.clock = b.tz || ""; d.append(n, el("div", "l", b.label)); return d; },
    button: (b, ctx) => { const x = el("button", "b-btn " + b.tone, b.label); x.onclick = () => { if (b.say) ctx.send({ type: "say", text: b.say }); else if (b.open) ctx.send({ type: "open", url: b.open }); }; return x; },
    buttons: (b, ctx) => { const d = el("div", "b-btns"); b.items.forEach(i => { const x = el("button", "b-btn", i.label); x.onclick = () => ctx.send({ type: "say", text: i.say }); d.append(x); }); return d; },
    input: (b, ctx) => { const f = el("form", "b-input"), i = el("input"), s = el("button", "b-btn", b.button || "Send");
      if (b.label) f.append(el("label", "", b.label)); i.placeholder = b.placeholder || ""; i.maxLength = 300; i.setAttribute("aria-label", b.label || b.placeholder || "Your answer"); s.type = "submit";
      f.onsubmit = (e) => { e.preventDefault(); const t = i.value.trim(); if (t) { ctx.send({ type: "say", text: ((b.prefix || "") + " " + t).trim() }); i.value = ""; } }; f.append(i, s); return f; },
    columns: (b, ctx) => { const d = el("div", "b-cols"); d.style.gridTemplateColumns = `repeat(${Math.max(1, Math.min(4, b.cols || b.children.length))}, minmax(0, 1fr))`; b.children.forEach(c => d.append(renderOne(c, ctx))); return d; },
    tabs: (b, ctx) => { const d = el("div", "b-tabs"), bar = el("div", "tabbar"), body = el("div", "blocks"); const show = (i) => { [...bar.children].forEach((x, k) => x.setAttribute("aria-selected", String(k === i))); body.replaceChildren(...b.tabs[i].blocks.map(c => renderOne(c, ctx))); };
      b.tabs.forEach((t, i) => { const x = el("button", "", t.title); x.type = "button"; x.onclick = () => show(i); bar.append(x); }); d.append(bar, body); if (b.tabs.length) show(0); return d; },
    divider: () => el("hr", "b-div"), spacer: () => el("div", "b-spacer"),
    html: (b) => { const w = el("div", "b-frame"), f = el("iframe"); f.setAttribute("sandbox", "allow-scripts"); f.srcdoc = FRAME_CSP + (b.html || ""); w.append(f); return w; },
    embed: (b) => { const w = el("div", "b-frame"), f = el("iframe"); f.setAttribute("sandbox", "allow-scripts allow-same-origin allow-forms allow-popups"); f.referrerPolicy = "no-referrer"; f.src = b.url; w.append(f); return w; },
  };

  function renderOne(b, ctx) {
    const fn = renderers[b && b.type];
    let node;
    try { node = fn ? fn(b, ctx) : el("div", "muted", "unknown block"); } catch (err) { node = el("div", "muted", "could not draw a " + (b && b.type) + " block"); }
    if (b && b.id) node.dataset.block = b.id;
    if (b && (b.type === "stat" || b.type === "gauge")) node.style.flex = "1";
    return node;
  }

  function render(blocks, ctx) {
    const root = el("div", "blocks"); (blocks || []).forEach((b, i) => { const n = renderOne(b, ctx); n.classList.add("b-in"); n.style.setProperty("--i", Math.min(i, 12)); root.append(n); }); return root;
  }

  // one shared ticker for countdowns and clocks
  const pad2 = (n) => String(n).padStart(2, "0");
  setInterval(() => {
    document.querySelectorAll("[data-cd]").forEach(n => {
      const t = Date.parse(n.parentNode.dataset.to); if (isNaN(t)) { n.textContent = "?"; return; }
      let s = Math.max(0, Math.floor((t - Date.now()) / 1000)); const d = Math.floor(s / 86400); s %= 86400;
      n.textContent = (d ? d + "d " : "") + pad2(Math.floor(s / 3600)) + ":" + pad2(Math.floor(s % 3600 / 60)) + ":" + pad2(s % 60);
    });
    document.querySelectorAll("[data-clock]").forEach(n => {
      try { n.textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", ...(n.dataset.clock ? { timeZone: n.dataset.clock } : {}) }); } catch (_) { n.textContent = "?"; }
    });
  }, 1000);

  window.TheoBlocks = { render, inline, el, safeUrl, frameCsp: FRAME_CSP };
})();
