/* Block renderer: draws a validated block tree with DOM text nodes only (never HTML strings). */
(() => {
  const NS = "http://www.w3.org/2000/svg";
  const el = (tag, cls, s) => { const e = document.createElement(tag); if (cls) e.className = cls; if (s != null) e.textContent = s; return e; };
  const svg = (tag, attrs) => { const e = document.createElementNS(NS, tag); for (const k in attrs || {}) e.setAttribute(k, attrs[k]); return e; };
  const safeUrl = (u) => { try { const x = new URL(u); return (x.protocol === "http:" || x.protocol === "https:") ? x.href : ""; } catch (_) { return ""; } };
  const PALETTE = ["#5ee6ff", "#a78bfa", "#ff7ac6", "#b6f35c", "#ffc857", "#ff6b6b"];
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
        const p = svg("path", { d: `M${cx} ${cy} L${cx + r * Math.cos(a0)} ${cy + r * Math.sin(a0)} A${r} ${r} 0 ${big} 1 ${cx + r * Math.cos(a1)} ${cy + r * Math.sin(a1)} Z`, fill: PALETTE[i % 6], opacity: ".85", stroke: "#060811", "stroke-width": "2" });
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
        se.values.forEach((v, i) => { const bx = pad + i * (W - pad * 2) / n + si * bw + bw * .2, top = y(Math.max(v, 0)), r = svg("rect", { x: bx, y: top, width: Math.max(2, bw * .9), height: Math.max(1, y(Math.min(v, 0)) - top), rx: 3, fill: col, opacity: ".85" });
          const t = svg("title"); t.textContent = (labels[i] || "") + ": " + fmt(v) + (b.unit || ""); r.append(t); s.append(r); });
      } else {
        const pts = se.values.map((v, i) => [x(i), y(v)]);
        if (kind === "area" && pts.length > 1) s.append(svg("path", { d: `M${pts[0][0]} ${H - pad} ` + pts.map(p => `L${p[0]} ${p[1]}`).join(" ") + ` L${pts[pts.length - 1][0]} ${H - pad} Z`, fill: col, opacity: ".18" }));
        s.append(svg("polyline", { points: pts.map(p => p.join(",")).join(" "), fill: "none", stroke: col, "stroke-width": kind === "spark" ? "2" : "2.5", "stroke-linejoin": "round", "stroke-linecap": "round" }));
        if (kind !== "spark") pts.forEach((p, i) => { const c = svg("circle", { cx: p[0], cy: p[1], r: 3, fill: col }); const t = svg("title"); t.textContent = (labels[i] || "") + ": " + fmt(se.values[i]) + (b.unit || ""); c.append(t); s.append(c); });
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
    s.append(svg("circle", { cx: 50, cy: 50, r, fill: "none", stroke: "var(--accent)", "stroke-width": 9, "stroke-linecap": "round", "stroke-dasharray": `${C * frac} ${C}`, transform: "rotate(-90 50 50)", style: "transition: stroke-dasharray .6s" }));
    const t = svg("text", { x: 50, y: 56, "text-anchor": "middle", fill: "#e8f0ff", "font-size": "20", "font-weight": "700" }); t.textContent = fmt(b.value) + (b.unit || ""); s.append(t);
    w.append(s, el("span", "gl", b.label)); return w;
  }

  const renderers = {
    heading: (b) => el("div", "b-heading h" + b.level, b.text),
    text: (b) => { const d = el("div", "b-text"); String(b.text).split(/\n{2,}/).forEach(p => d.append(inline(el("p"), p))); return d; },
    stat: (b) => { const d = el("div", "b-stat"), v = el("div", "v", b.value);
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
    html: (b) => { const w = el("div", "b-frame"), f = el("iframe"); f.setAttribute("sandbox", "allow-scripts"); f.srcdoc = b.html; w.append(f); return w; },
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
    const root = el("div", "blocks"); (blocks || []).forEach(b => root.append(renderOne(b, ctx))); return root;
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

  window.TheoBlocks = { render, inline, el, safeUrl };
})();
