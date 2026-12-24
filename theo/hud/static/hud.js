/* Theo HUD: the main interface. Everything is drawn with DOM text nodes; nothing from the bot is ever parsed as HTML. */
(() => {
  const $ = (id) => document.getElementById(id);
  const B = window.TheoBlocks, el = B.el, safeUrl = B.safeUrl;
  const S = { state: "idle", level: 0, target: 0, t: 0, me: null, view: "desk", accent: "", scenes: [] };
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const narrow = () => matchMedia("(max-width: 860px)").matches;
  const host = (u) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch (_) { return ""; } };
  const ago = (ts) => { const s = Math.max(0, Date.now() / 1000 - ts); return s < 90 ? "just now" : s < 5400 ? Math.round(s / 60) + " min ago" : s < 129600 ? Math.round(s / 3600) + " h ago" : Math.round(s / 86400) + " d ago"; };
  const clock = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour12: false });
  let ws = null, backoff = 1000;
  const send = (obj) => { if (ws && ws.readyState === 1) ws.send(JSON.stringify(obj)); };
  const ctx = { send };

  // ------------------------------------------------------------------ chrome
  function applyAccent() {
    const b = document.body.style, quiet = (S.state === "idle" || S.state === "listening") && document.body.dataset.link === "up";
    if (quiet && /^#[0-9a-f]{6}$/i.test(S.accent)) {
      const n = parseInt(S.accent.slice(1), 16);
      b.setProperty("--accent", S.accent); b.setProperty("--accent-rgb", [(n >> 16) & 255, (n >> 8) & 255, n & 255].join(", "));
    } else { b.removeProperty("--accent"); b.removeProperty("--accent-rgb"); }
  }
  function setState(s) { S.state = s; document.body.dataset.state = s; $("stateword").textContent = s; applyAccent(); }
  function setLink(up) { document.body.dataset.link = up ? "up" : "down"; $("link").textContent = up ? "LINK ONLINE" : "LINK DOWN"; applyAccent(); }
  function setUi(ui) {
    ui = ui || {}; S.accent = ui.accent || "";
    const sc = ui.scene || "grid"; $("deskwrap").className = "scene-" + sc; document.body.dataset.scene = sc; applyAccent();
  }
  function setMe(me) {
    S.me = me; if (!me) return;
    $("who-name").textContent = me.name; $("who-level").textContent = me.label; $("who-ico").textContent = (me.name || "?").slice(0, 1).toUpperCase();
    $("rail-debug").hidden = !me.admin; dialLayout(); if (!me.admin && S.view === "debug") view("desk");
  }
  function view(name) {
    S.view = name; document.body.dataset.view = name;
    document.querySelectorAll(".view").forEach(v => v.classList.toggle("on", v.id === "view-" + name));
    document.querySelectorAll("#dial [data-view]").forEach(b => b.setAttribute("aria-selected", String(b.dataset.view === name)));
    $("dial-label").textContent = name.toUpperCase();
    if (name === "desk") relayoutSoon();
    if (name === "files") { fsTree(); fsActions(); }
  }
  const TICON = { info: "i", good: "✓", warn: "!", bad: "✕", neutral: "●", theo: "T" };
  function toast(d) {
    const tone = d.tone || "info", t = el("div", "toast " + tone), ms = d.ms || 6000;
    const body = el("div", "tb"); if (d.title) body.append(el("b", "", d.title)); body.append(el("span", "", d.text || ""));
    const x = el("span", "tx", "×"); t.append(el("span", "ti", TICON[tone] || "i"), body, x);
    t.style.setProperty("--ms", ms + "ms"); t.setAttribute("role", "status");
    let left = ms, started = Date.now(), timer = 0, gone = false;
    const close = () => { if (gone) return; gone = true; clearTimeout(timer); t.classList.add("out"); setTimeout(() => t.remove(), 360); };
    const arm = () => { started = Date.now(); timer = setTimeout(close, left); };
    t.addEventListener("pointerenter", () => { clearTimeout(timer); left -= Date.now() - started; });
    t.addEventListener("pointerleave", () => { if (!gone) arm(); });
    t.addEventListener("click", close);
    const box = $("toasts"); box.append(t); arm();
    while (box.children.length > 5) box.firstChild.remove();
  }

  // ------------------------------------------------------------------ voice (Theo speaking through this browser)
  const SP = { audio: null, raf: 0, timer: 0, words: [], cum: [], hide: 0, pending: 0, wait: 0 };
  try { S.sound = localStorage.getItem("theo_sound") !== "0"; } catch (e) { S.sound = true; }
  function soundUi() { const b = $("btn-sound"); b.setAttribute("aria-pressed", String(S.sound)); b.title = S.sound ? "Theo's voice is on in this browser (click to mute)" : "Theo's voice is muted in this browser"; }
  function setSound(on) {
    S.sound = on; try { localStorage.setItem("theo_sound", on ? "1" : "0"); } catch (e) { /* private mode */ }
    if (!on && SP.audio) SP.audio.muted = true; if (on && SP.audio) SP.audio.muted = false;
    soundUi(); toast({ text: on ? "Voice on. I'll talk through this browser." : "Voice muted. I'll still show my words.", tone: "neutral", ms: 2600 });
  }
  function speechStop() {
    cancelAnimationFrame(SP.raf); clearTimeout(SP.timer); clearTimeout(SP.hide); clearTimeout(SP.pending);
    if (SP.audio) { try { SP.audio.pause(); } catch (e) { /* gone */ } SP.audio.onended = SP.audio.onerror = null; SP.audio = null; }
    document.body.classList.remove("speaking-web"); $("caption").classList.remove("talking");
  }
  function capShow(text, mode) {
    const c = $("caption"), box = $("cap-text"); box.replaceChildren(); box.classList.toggle("plain", mode === "plain");
    SP.words = []; SP.cum = [];
    if (mode === "plain") box.textContent = text;
    else {
      let total = 0;
      (text.match(/\S+\s*/g) || []).forEach(w => {
        const sp = el("span", "w", w); box.append(sp); SP.words.push(sp);
        const core = w.trim(); total += core.length + 2 + (/[,;:]$/.test(core) ? 3 : 0) + (/[.!?…]$/.test(core) ? 7 : 0); SP.cum.push(total);
      });
      SP.cum = SP.cum.map(v => v / (total || 1));
    }
    $("cap-prog").style.transform = "scaleX(0)"; c.classList.add("on");
  }
  function karaoke(frac) {
    let n = SP.cum.findIndex(v => frac <= v); if (n < 0) n = SP.words.length - 1;
    SP.words.forEach((w, i) => { w.classList.toggle("shown", i <= n); w.classList.toggle("done", i < n); w.classList.toggle("now", i === n); });
    $("cap-prog").style.transform = "scaleX(" + Math.max(0, Math.min(1, frac)) + ")";
  }
  function speechEnd() {
    cancelAnimationFrame(SP.raf); document.body.classList.remove("speaking-web"); $("caption").classList.remove("talking");
    SP.words.forEach(w => { w.classList.add("shown", "done"); w.classList.remove("now"); }); $("cap-prog").style.transform = "scaleX(1)";
    SP.hide = setTimeout(() => $("caption").classList.remove("on"), 2600);
  }
  function speak(d) {
    const text = (d.text || "").trim(); if (!text) return;
    speechStop(); capShow(text, "karaoke"); const c = $("caption"); c.querySelector(".cap-note").textContent = "";
    const reading = Math.max(1.6, text.length / 15) * 1000, began = performance.now();
    const silent = (note) => {  // no sound (muted, blocked, or no engine): the words still light up at a reading pace
      if (note) c.querySelector(".cap-note").textContent = note;
      c.classList.add("talking"); document.body.classList.add("speaking-web");
      const tick = () => { const f = (performance.now() - began) / reading; karaoke(Math.min(1, f)); if (f < 1) SP.raf = requestAnimationFrame(tick); else speechEnd(); };
      SP.raf = requestAnimationFrame(tick);
    };
    if (!d.url) return silent("voice offline");
    const a = new Audio(d.url); SP.audio = a; a.muted = !S.sound; a.preload = "auto";
    a.onerror = () => { if (SP.audio === a) { SP.audio = null; silent("voice offline"); } };
    a.onended = () => { if (SP.audio === a) { karaoke(1); speechEnd(); SP.audio = null; } };
    const frame = () => {
      if (SP.audio !== a) return;
      const dur = a.duration; karaoke(isFinite(dur) && dur > 0 ? a.currentTime / dur : (a.currentTime * 1000) / reading);
      SP.raf = requestAnimationFrame(frame);
    };
    a.play().then(() => {
      c.classList.add("talking"); document.body.classList.add("speaking-web"); if (!S.sound) c.querySelector(".cap-note").textContent = "muted"; frame();
    }).catch(() => {  // the browser wants a click before it allows sound
      SP.audio = null; silent("click anywhere to enable sound");
      const unlock = () => { document.removeEventListener("pointerdown", unlock, true); try { const u = new Audio(); u.play().catch(() => {}); } catch (e) { /* ignore */ } };
      document.addEventListener("pointerdown", unlock, true);
    });
  }

  // ------------------------------------------------------------------ call
  function roster(members) {
    const box = $("roster"); box.replaceChildren();
    (members || []).forEach(m => { const p = el("div", "person" + (m.bot ? " bot" : "")); p.dataset.name = m.name; p.append(el("span", "dot"), el("span", "", m.name)); box.append(p); });
    if (!(members || []).length) box.append(el("div", "muted", "nobody yet"));
  }
  let capTimer = 0;
  function caption(text) {
    speechStop(); capShow(text, "plain"); $("caption").querySelector(".cap-note").textContent = "";
    $("cap-prog").style.transform = "scaleX(1)"; capTimer = setTimeout(() => $("caption").classList.remove("on"), Math.min(14000, 3500 + text.length * 55));
  }
  function addLine(l) {
    const feed = $("feed"), d = el("div", "line " + (l.role === "theo" ? "theo" : "") + (l.to_theo === false ? " aside" : ""));
    d.append(el("div", "who", l.who + (l.to_theo === false && l.role !== "theo" ? "  ·  not to me" : "")), el("div", "t", l.text));
    feed.append(d); while (feed.children.length > 80) feed.firstChild.remove(); feed.scrollTop = feed.scrollHeight;
    if (l.role === "theo") {
      if (l.speaks && Date.now() / 1000 - (l.ts || 0) < 30) { clearTimeout(SP.pending); SP.pending = setTimeout(() => caption(l.text), 15000); }  // her voice is on its way
      else caption(l.text);
    }
    else if (l.to_theo !== false) document.querySelectorAll(".person").forEach(p => { if (p.dataset.name === l.who) { p.classList.add("talking"); setTimeout(() => p.classList.remove("talking"), 1800); } });
  }
  function stats(s) {
    const f = $("stats"); f.replaceChildren();
    Object.entries(s || {}).forEach(([k, v]) => { const d = el("div"); d.append(el("small", "", k), el("b", "", String(v))); f.append(d); });
  }
  function loadGuild(h) { h = h || {}; setState(h.state || "idle"); roster(h.members); stats(h.stats); $("feed").replaceChildren(); (h.transcript || []).forEach(addLine); }

  // ------------------------------------------------------------------ mind
  const ICON = { explore: "🔎", read: "📖", think: "💭", reflect: "💭", write: "✎", build: "🛠", goal: "🎯", rest: "☾", say: "🗣", reach_out: "🗣", leave_note: "✉", note: "✦", error: "!" };
  function ring(label, x) {
    const NSV = "http://www.w3.org/2000/svg", w = el("div", "ring"), s = document.createElementNS(NSV, "svg"); s.setAttribute("viewBox", "0 0 100 100");
    const mk = (a) => { const c = document.createElementNS(NSV, "circle"); for (const k in a) c.setAttribute(k, a[k]); return c; }, r = 38, C = 2 * Math.PI * r;
    s.append(mk({ cx: 50, cy: 50, r, fill: "none", stroke: "rgba(150,180,255,.16)", "stroke-width": 9 }),
      mk({ cx: 50, cy: 50, r, fill: "none", stroke: "var(--accent)", "stroke-width": 9, "stroke-linecap": "round", "stroke-dasharray": (C * Math.max(0, Math.min(1, x))) + " " + C, transform: "rotate(-90 50 50)" }));
    const t = document.createElementNS(NSV, "text"); t.setAttribute("x", 50); t.setAttribute("y", 56); t.setAttribute("text-anchor", "middle"); t.setAttribute("fill", "#e8f0ff"); t.setAttribute("font-size", "22"); t.setAttribute("font-weight", "700"); t.textContent = Math.round(x * 100);
    s.append(t); w.append(s, el("small", "", label)); return w;
  }
  function mind(m) {
    m = m || {}; $("mood").textContent = m.mood || "…"; $("moodnote").textContent = m.paused ? "free time is paused" : "";
    const v = $("vitals"); v.replaceChildren(); Object.entries(m.vitals || {}).forEach(([k, x]) => v.append(ring(k, x)));
    const g = $("goals"); g.replaceChildren(); (m.goals || []).forEach(x => g.append(el("li", "", x.text || String(x)))); $("nogoals").style.display = (m.goals || []).length ? "none" : "block";
    const i = $("interests"); i.replaceChildren(); (m.interests || []).slice(0, 20).forEach(x => i.append(el("span", "chip", x.topic || String(x))));
    if (m.board) {
      const b = $("board"); b.replaceChildren();
      m.board.slice(0, 10).forEach(n => {
        const row = el("div", "note"), bar = el("span", "bar"); bar.style.width = Math.round(Math.min(1, n.score) * 100) + "%";
        row.append(el("span", "chip", n.kind), document.createTextNode(n.text), bar,
          el("small", "", (n.age < 90 ? "now" : n.age < 5400 ? Math.round(n.age / 60) + "m" : Math.round(n.age / 3600) + "h") + (n.used ? " · used " + n.used : "")));
        b.append(row);
      });
      $("noboard").style.display = m.board.length ? "none" : "block";
    }
    const a = $("activity"); a.replaceChildren(); if (m.activity) a.append(el("b", "", "● "), document.createTextNode(m.activity));
    if (m.feed) { $("life").replaceChildren(); m.feed.slice(-14).forEach(lifeEvent); }
  }
  function lifeEvent(e) {
    const box = $("life"), row = el("div", "event"), body = el("div");
    body.append(document.createTextNode(e.text), el("small", "", ago(e.ts))); row.append(el("span", "", ICON[e.kind] || "·"), body); box.prepend(row);
    while (box.children.length > 14) box.lastChild.remove();
  }

  // ------------------------------------------------------------------ desk
  const deskEl = $("desk"), wins = new Map();
  const ICONS = { text: "¶", list: "☰", code: "‹›", metric: "#", chart: "▥", html: "◈", page: "◎", frame: "▣", links: "⌕", board: "▦", file: "❏" };
  const SIZES = { text: [360, 260], list: [340, 280], code: [500, 300], metric: [240, 170], chart: [400, 300], html: [540, 440], page: [580, 520], frame: [680, 500], links: [460, 360], board: [520, 400] };
  const HINT = { s: [300, 220], m: [400, 300], l: [560, 520], xl: [760, 600] };
  let layout = {}; try { layout = JSON.parse(localStorage.getItem("theo-hud-layout") || "{}"); } catch (_) {}
  const saveLayout = () => { try { localStorage.setItem("theo-hud-layout", JSON.stringify(layout)); } catch (_) {} };
  let zTop = 10;
  const dims = () => ({ W: deskEl.clientWidth || 1200, H: deskEl.clientHeight || 700 });
  const rectOf = (rec) => ({ x: rec.el.offsetLeft, y: rec.el.offsetTop, w: rec.el.offsetWidth, h: rec.el.offsetHeight });
  const rects = () => [...wins.values()].filter(x => !x.el.classList.contains("max")).map(rectOf);
  function findSpot(w, h, taken) {
    const { W, H } = dims(), m = 10;
    for (let y = m; y + Math.min(h, H) <= H; y += 24) for (let x = m; x + Math.min(w, W) <= W; x += 24)
      if (!taken.some(r => x < r.x + r.w + m && x + w + m > r.x && y < r.y + r.h + m && y + h + m > r.y)) return { x, y };
    const n = taken.length; return { x: m + (n * 28) % Math.max(60, W - w), y: m + (n * 28) % Math.max(60, H - h) };
  }
  function tween(rec) { rec.el.classList.add("tween"); clearTimeout(rec.tweenT); rec.tweenT = setTimeout(() => rec.el.classList.remove("tween"), 700); }
  function setRect(rec, r) { const s = rec.el.style; s.left = Math.round(r.x) + "px"; s.top = Math.round(r.y) + "px"; s.width = Math.round(r.w) + "px"; s.height = Math.round(r.h) + "px"; }
  const front = (rec) => { rec.el.style.zIndex = ++zTop; };
  const remember = (rec) => { layout[rec.w.id] = rectOf(rec); saveLayout(); };
  function place(rec) {
    const lay = layout[rec.w.id], { W, H } = dims(), m = 10;
    if (lay) return setRect(rec, lay);
    const hint = HINT[rec.w.size] || SIZES[rec.w.kind] || [380, 280], w = Math.min(hint[0], W - 20), h = Math.min(hint[1], H - 20);
    let p = findSpot(w, h, rects());
    switch (rec.w.slot) {
      case "left": p = { x: m, y: p.y }; break; case "right": p = { x: W - w - m, y: p.y }; break;
      case "top": p = { x: p.x, y: m }; break; case "bottom": p = { x: p.x, y: H - h - m }; break;
      case "center": p = { x: (W - w) / 2, y: (H - h) / 2 }; break;
    }
    setRect(rec, { ...p, w, h });
    if (rec.w.size === "full") rec.el.classList.add("max");
  }
  function drag(rec, header) {
    header.addEventListener("pointerdown", (ev) => {
      if (narrow() || ev.target.closest("button") || rec.el.classList.contains("max")) return;
      front(rec); header.setPointerCapture(ev.pointerId); header.style.cursor = "grabbing"; rec.el.classList.add("dragging");
      const sx = ev.clientX, sy = ev.clientY, ox = rec.el.offsetLeft, oy = rec.el.offsetTop;
      const move = (e) => { const { W, H } = dims(); rec.el.style.left = Math.max(-rec.el.offsetWidth + 80, Math.min(W - 80, ox + e.clientX - sx)) + "px"; rec.el.style.top = Math.max(0, Math.min(H - 36, oy + e.clientY - sy)) + "px"; };
      const up = () => { header.removeEventListener("pointermove", move); header.removeEventListener("pointerup", up); header.style.cursor = ""; rec.el.classList.remove("dragging"); remember(rec); };
      header.addEventListener("pointermove", move); header.addEventListener("pointerup", up);
    });
  }
  function resize(rec, grip) {
    grip.addEventListener("pointerdown", (ev) => {
      front(rec); grip.setPointerCapture(ev.pointerId); ev.preventDefault();
      const sx = ev.clientX, sy = ev.clientY, ow = rec.el.offsetWidth, oh = rec.el.offsetHeight;
      const move = (e) => { rec.el.style.width = Math.max(220, ow + e.clientX - sx) + "px"; rec.el.style.height = Math.max(130, oh + e.clientY - sy) + "px"; };
      const up = () => { grip.removeEventListener("pointermove", move); grip.removeEventListener("pointerup", up); remember(rec); };
      grip.addEventListener("pointermove", move); grip.addEventListener("pointerup", up);
    });
  }
  function makeWindow(w) {
    const root = el("section", "win"), head = el("header"), ico = el("span", "ico"), ttl = el("span", "ttl");
    const pin = el("button", "", "⚲"), max = el("button", "", "⤢"), x = el("button", "", "✕");
    pin.title = "Keep this window (it will not be replaced to make room)"; pin.setAttribute("aria-label", "Pin window");
    max.title = "Fill the desk"; max.setAttribute("aria-label", "Maximize window"); x.title = "Close"; x.setAttribute("aria-label", "Close window");
    head.append(ico, ttl, pin, max, x); root.dataset.id = w.id;
    const body = el("div", "body"), grip = el("div", "grip"); root.append(head, body, grip);
    const rec = { el: root, w, ttl, ico, body, pin };
    pin.onclick = () => send({ type: "pin", id: rec.w.id, pinned: !rec.w.pinned });
    max.onclick = () => { tween(rec); root.classList.toggle("max"); front(rec); };
    head.addEventListener("dblclick", (e) => { if (!e.target.closest("button")) max.onclick(); });
    x.onclick = () => { send({ type: "close", id: rec.w.id }); removeWindow(rec.w.id); };
    root.addEventListener("pointerdown", () => front(rec)); drag(rec, head); resize(rec, grip);
    return rec;
  }
  // A window that is a live view of a file on her computer: html runs sandboxed, everything else is shown as text.
  function fileBody(b, w) {
    const d = w.data || {}, path = d.path || "", ext = (path.split(".").pop() || "").toLowerCase();
    b.classList.add("filewin"); b.append(el("div", "fpathbar", path + (d.missing ? "  (missing)" : "")));
    if (d.missing) { b.append(el("div", "muted pad", w.body || "")); return; }
    if (ext === "html" || ext === "htm") {
      const f = el("iframe", "b-fileframe"); f.setAttribute("sandbox", "allow-scripts"); f.srcdoc = B.frameCsp + (w.body || ""); b.append(f); return;
    }
    let text = w.body || "";
    if (ext === "json") { try { text = JSON.stringify(JSON.parse(text), null, 2); } catch (e) { /* show as is */ } }
    b.append(el("pre", "code", text));
  }
  function fill(rec) {
    const w = rec.w, b = rec.body; b.replaceChildren(); b.className = "body";
    rec.ico.textContent = ICONS[w.kind] || "¶"; rec.ttl.textContent = w.title; rec.el.setAttribute("aria-label", w.title);
    if (w.frame) rec.el.dataset.frame = w.frame; else delete rec.el.dataset.frame;
    rec.el.classList.toggle("by-you", w.by === "you"); rec.pin.classList.toggle("on", !!w.pinned);
    const lines = (w.body || "").split("\n");
    switch (w.kind) {
      case "board": b.append(B.render((w.data || {}).blocks, ctx)); break;
      case "file": fileBody(b, w); break;
      case "list": { const ul = el("ul", "items"); lines.filter(l => l.trim()).forEach(l => ul.append(el("li", "", l.replace(/^\s*(?:[-*•]|\d+[.)])\s+/, "")))); b.append(ul); break; }
      case "code": b.append(el("pre", "code", w.body || "")); break;
      case "metric": { const m = el("div", "metric", lines[0] || ""); if (lines[1]) m.append(el("small", "", lines.slice(1).join(" "))); b.append(m); break; }
      case "chart": { const pts = Array.isArray(w.data) ? w.data : [], max = Math.max(1e-9, ...pts.map(p => Math.abs(p.value)));
        pts.forEach(p => { const r = el("div", "bar-row"), bar = el("i"), f = el("b"); f.style.width = Math.max(1, Math.round(Math.abs(p.value) / max * 100)) + "%"; bar.append(f); r.append(el("span", "", p.label), bar, el("span", "", String(p.value) + (p.unit || ""))); b.append(r); }); break; }
      case "links": fillLinks(rec); break;
      case "page": fillPage(rec); break;
      case "frame": fillFrame(rec, safeUrl((w.data || {}).url)); break;
      case "html": fillHtml(rec); break;
      default: b.append(el("div", "pre", w.body || ""));
    }
  }
  function fillLinks(rec) {
    const b = rec.body; (Array.isArray(rec.w.data) ? rec.w.data : []).forEach(r => {
      const u = safeUrl(r.url); if (!u) return;
      const d = el("div", "hit"), a = el("a", "t", r.title || u); a.href = u; a.target = "_blank"; a.rel = "noopener noreferrer";
      const row = el("div", "u"), open = el("button", "mini", "read here"); open.onclick = () => send({ type: "open", url: u });
      row.append(el("span", "", host(u)), open); d.append(a, row); if (r.snippet) d.append(el("p", "", r.snippet)); b.append(d);
    });
    if (!b.children.length) b.append(el("div", "muted", "no results"));
  }
  function fillPage(rec) {
    const d = rec.w.data || {}, b = rec.body; b.classList.add("flush");
    const bar = el("div", "toolbar"), url = el("span", "url", d.url || ""), mk = (t) => { const x = el("button", "mini", t); x.setAttribute("aria-pressed", "false"); return x; };
    const rd = mk("Reader"), lv = mk("Live"), ext = el("a", "mini", "↗"), eu = safeUrl(d.url);
    if (eu) { ext.href = eu; ext.target = "_blank"; ext.rel = "noopener noreferrer"; ext.title = "Open in a new tab"; ext.style.textDecoration = "none"; }
    bar.append(url, rd, lv, ext); const view = el("div"); view.style.cssText = "flex:1;display:flex;flex-direction:column;min-height:0"; b.append(bar, view);
    const reader = () => {
      rd.setAttribute("aria-pressed", "true"); lv.setAttribute("aria-pressed", "false"); view.replaceChildren();
      const r = el("div", "reader"); let list = null;
      (d.blocks || []).forEach(k => {
        if (k.t !== "li") list = null;
        if (k.t === "h") r.append(el(k.l <= 1 ? "h3" : k.l === 2 ? "h4" : "h5", "", k.x));
        else if (k.t === "li") { if (!list) { list = el("ul"); r.append(list); } list.append(el("li", "", k.x)); }
        else if (k.t === "q") r.append(el("q", "", k.x)); else if (k.t === "code") r.append(el("pre", "", k.x));
        else if (k.t === "row") r.append(el("div", "row", k.x)); else r.append(el("p", "", k.x));
      });
      if (d.truncated) r.append(el("p", "muted", "…the page continues; open it live or in a tab for the rest."));
      const links = (d.links || []).filter(l => safeUrl(l.url));
      if (links.length) { const det = el("details"); det.append(el("summary", "", "Links on this page (" + links.length + ")"));
        links.forEach(l => { const a = el("a", "", l.text); a.onclick = () => send({ type: "open", url: l.url }); a.title = l.url; det.append(a); }); r.append(det); }
      view.append(r);
    };
    const live = () => { if (!eu) return; lv.setAttribute("aria-pressed", "true"); rd.setAttribute("aria-pressed", "false"); view.replaceChildren();
      const f = el("iframe"); f.setAttribute("sandbox", "allow-scripts allow-same-origin allow-forms allow-popups"); f.referrerPolicy = "no-referrer"; f.loading = "lazy"; f.src = eu; view.append(f); };
    rd.onclick = reader; lv.onclick = live; reader();
  }
  function fillFrame(rec, u) {
    const b = rec.body; b.classList.add("flush");
    const bar = el("div", "toolbar"), url = el("span", "url", u || "(invalid link)"), rd = el("button", "mini", "Reader view"), ext = el("a", "mini", "↗");
    if (u) { ext.href = u; ext.target = "_blank"; ext.rel = "noopener noreferrer"; ext.style.textDecoration = "none"; rd.onclick = () => send({ type: "open", url: u }); }
    bar.append(url, rd, ext); b.append(bar);
    if (u) { const f = el("iframe"); f.setAttribute("sandbox", "allow-scripts allow-same-origin allow-forms allow-popups"); f.referrerPolicy = "no-referrer"; f.src = u; b.append(f); }
  }
  function fillHtml(rec) {
    const b = rec.body; b.classList.add("flush");
    const bar = el("div", "toolbar"), t = el("span", "url", "mini app · sandboxed, no network"), rs = el("button", "mini", "Restart"), src = el("button", "mini", "Source");
    src.setAttribute("aria-pressed", "false"); bar.append(t, rs, src); b.append(bar);
    const holder = el("div"); holder.style.cssText = "flex:1;display:flex;flex-direction:column;min-height:0"; b.append(holder);
    const run = () => { holder.replaceChildren(); const f = el("iframe", "dark"); f.setAttribute("sandbox", "allow-scripts"); f.srcdoc = rec.w.body || ""; holder.append(f); src.setAttribute("aria-pressed", "false"); };
    rs.onclick = run; src.onclick = () => { if (src.getAttribute("aria-pressed") === "true") return run(); src.setAttribute("aria-pressed", "true"); holder.replaceChildren(); const p = el("pre", "code", rec.w.body || ""); p.style.cssText = "flex:1;margin:0;padding:12px;overflow:auto"; holder.append(p); };
    run();
  }
  function upsertWindow(w) {
    let rec = wins.get(w.id);
    if (!rec) { rec = makeWindow(w); wins.set(w.id, rec); deskEl.append(rec.el); rec.w = w; fill(rec); place(rec); front(rec); rec.el.classList.add("fresh"); setTimeout(() => rec.el.classList.remove("fresh"), 1400); }
    else { rec.w = w; fill(rec); rec.el.classList.add("fresh"); setTimeout(() => rec.el.classList.remove("fresh"), 1300); }
    updateEmpty();
  }
  function removeWindow(id) {
    const rec = wins.get(id);
    if (rec) { wins.delete(id); delete layout[id]; saveLayout(); if (reduce) rec.el.remove(); else { rec.el.classList.add("closing"); setTimeout(() => rec.el.remove(), 280); } }
    updateEmpty();
  }
  // The big orb never disappears: with windows on the desk it shrinks into the top-left corner.
  function dockOrb() {
    const em = $("empty"), box = em.firstElementChild, cv = $("orb"); if (!box || !cv) return;
    const docked = wins.size > 0; em.classList.toggle("docked", docked);
    if (!docked) { box.style.removeProperty("--dx"); box.style.removeProperty("--dy"); box.style.removeProperty("--ds"); return; }
    const was = em.classList.contains("docked"), prev = box.style.transform; box.style.transition = "none"; box.style.transform = "none";
    const r = cv.getBoundingClientRect(), host = em.getBoundingClientRect(), size = 96;
    const dx = 6 + size / 2 - (r.left - host.left + r.width / 2), dy = 4 + size / 2 - (r.top - host.top + r.height / 2);
    box.style.transform = prev; void box.offsetWidth; box.style.transition = "";
    box.style.setProperty("--dx", dx + "px"); box.style.setProperty("--dy", dy + "px"); box.style.setProperty("--ds", String(size / r.width));
  }
  addEventListener("resize", () => { try { dockOrb(); } catch (_) {} });
  function updateEmpty() { dockOrb(); $("wincount").textContent = wins.size ? wins.size + " window" + (wins.size > 1 ? "s" : "") : ""; }
  function loadDesk(list) {
    const ids = new Set((list || []).map(w => w.id));
    [...wins.keys()].forEach(id => { if (!ids.has(id)) removeWindow(id); });
    (list || []).forEach(upsertWindow);
    Object.keys(layout).forEach(k => { if (!ids.has(Number(k))) delete layout[k]; }); saveLayout();
  }

  // layout modes the bot (or you) can ask for
  const live = () => [...wins.values()].map(r => { r.el.classList.remove("max"); return r; });
  function arrange(mode, key) {
    const all = live(); if (!all.length) return; const { W, H } = dims(), m = 10;
    layout = {}; all.forEach(tween);
    if (mode === "tile") {
      const cols = Math.ceil(Math.sqrt(all.length * W / H)), rows = Math.ceil(all.length / cols), cw = (W - m * (cols + 1)) / cols, ch = (H - m * (rows + 1)) / rows;
      all.forEach((r, i) => { const c = i % cols, ro = Math.floor(i / cols); setRect(r, { x: m + c * (cw + m), y: m + ro * (ch + m), w: cw, h: ch }); });
    } else if (mode === "cascade") {
      all.forEach((r, i) => { const [dw, dh] = SIZES[r.w.kind] || [380, 280]; setRect(r, { x: m + i * 34, y: m + i * 34, w: Math.min(dw, W - 60), h: Math.min(dh, H - 60) }); });
    } else if (mode === "focus") {
      const pick = (key && [...wins.values()].find(r => r.w.key === key || r.w.title.toLowerCase() === key.toLowerCase())) || all[all.length - 1];
      const rest = all.filter(r => r !== pick), mw = rest.length ? W * .64 : W - 2 * m, sh = rest.length ? (H - m * (rest.length + 1)) / rest.length : 0;
      setRect(pick, { x: m, y: m, w: mw - m, h: H - 2 * m }); front(pick); pick.el.classList.add("focus"); setTimeout(() => pick.el.classList.remove("focus"), 1800);
      rest.forEach((r, i) => setRect(r, { x: mw + m, y: m + i * (sh + m), w: W - mw - 2 * m, h: sh }));
    } else {
      const placed = []; all.forEach(r => { const [dw, dh] = SIZES[r.w.kind] || [380, 280], w = Math.min(dw, W - 20), h = Math.min(dh, H - 20), s = findSpot(w, h, placed); placed.push({ ...s, w, h }); setRect(r, { ...s, w, h }); });
    }
    all.forEach(remember);
  }
  let relayoutTimer = 0; const relayoutSoon = () => { clearTimeout(relayoutTimer); relayoutTimer = setTimeout(() => wins.forEach(r => { const rc = rectOf(r), { W, H } = dims(); if (rc.x > W - 60 || rc.y > H - 40) setRect(r, { x: 10, y: 10, w: rc.w, h: rc.h }); }), 60); };
  function focusWindow(id) { const r = wins.get(id); if (!r) return; view("desk"); front(r); r.el.classList.add("focus"); setTimeout(() => r.el.classList.remove("focus"), 2200); if (r.el.scrollIntoView) r.el.scrollIntoView({ block: "nearest" }); }

  // ------------------------------------------------------------------ debug console (admins)
  const KINDS = ["llm", "tool", "stt", "tts", "state", "log", "life", "board", "error", "admin"];
  const dbg = { rows: [], filter: new Set(KINDS), q: "", paused: false, sel: null };
  function dbgStats() {
    const box = $("dbg-stats"); box.replaceChildren();
    const last = (k, n) => dbg.rows.filter(r => r.kind === k).slice(-n), avg = (a, f) => a.length ? (a.reduce((s, r) => s + (f(r) || 0), 0) / a.length) : 0;
    const llm = last("llm", 20), tts = last("tts", 20), tools = dbg.rows.filter(r => r.kind === "tool" && Date.now() / 1000 - r.ts < 600), errs = dbg.rows.filter(r => r.kind === "error" || (r.kind === "log" && r.level === "ERROR"));
    const card = (l, v, tone) => { const c = el("div", "statcard"); c.append(el("small", "", l), el("b", tone ? "tone-" + tone : "", v)); box.append(c); };
    card("LLM latency", llm.length ? avg(llm, r => r.seconds).toFixed(1) + "s" : "–"); card("TTS first audio", tts.length ? avg(tts, r => r.seconds).toFixed(1) + "s" : "–");
    card("Tools / 10 min", String(tools.length)); card("Errors", String(errs.length), errs.length ? "bad" : "good"); card("Events", String(dbg.rows.length));
  }
  function dbgFilters() {
    const bar = $("dbg-filters"); bar.replaceChildren();
    KINDS.forEach(k => { const b = el("button", "mini" + (dbg.filter.has(k) ? " on" : ""), k); b.onclick = () => { dbg.filter.has(k) ? dbg.filter.delete(k) : dbg.filter.add(k); dbgFilters(); dbgRender(); }; bar.append(b); });
    const q = el("input"); q.placeholder = "search…"; q.value = dbg.q; q.setAttribute("aria-label", "Search events"); q.oninput = () => { dbg.q = q.value.toLowerCase(); dbgRender(); }; bar.append(q);
    const p = el("button", "mini" + (dbg.paused ? " on" : ""), dbg.paused ? "Resume" : "Pause"); p.onclick = () => { dbg.paused = !dbg.paused; dbgFilters(); if (!dbg.paused) dbgRender(); }; bar.append(p);
    const c = el("button", "mini", "Clear"); c.onclick = () => { dbg.rows = []; dbg.sel = null; dbgRender(); dbgStats(); $("dbg-detail").replaceChildren(el("span", "muted", "Select an event.")); }; bar.append(c);
  }
  function dbgActions() {
    const box = $("dbg-actions"); box.replaceChildren();
    [["life_pause", "Pause free time"], ["life_resume", "Resume"], ["life_now", "Free time now"], ["reset_chat", "Reset chats"], ["clear_desk", "Clear desk"], ["reload_tts", "Probe TTS"], ["revoke_all", "Log everyone out"]]
      .forEach(([a, l]) => { const b = el("button", "mini", l); b.onclick = () => { if (a === "revoke_all" && !confirm("Log every HUD session out (including yours)?")) return; send({ type: "admin", action: a }); toast({ text: l + " sent", tone: "neutral", ms: 2500 }); }; box.append(b); });
  }
  const match = (r) => dbg.filter.has(r.kind) && (!dbg.q || JSON.stringify(r).toLowerCase().includes(dbg.q));
  function dbgRow(r) {
    const d = el("div", "drow" + (dbg.sel === r.id ? " sel" : "")); d.dataset.id = r.id;
    d.append(el("span", "ts", clock(r.ts)), el("span", "k k-" + r.kind, r.kind), el("span", "tt", r.title || ""), el("span", "sec", r.seconds != null ? (Math.round(r.seconds * 10) / 10) + "s" : ""));
    d.onclick = () => { dbg.sel = r.id; dbgDetail(r); document.querySelectorAll(".drow.sel").forEach(x => x.classList.remove("sel")); d.classList.add("sel"); }; return d;
  }
  function dbgRender() {
    if (dbg.paused) return; const list = $("dbg-list"), stick = list.scrollTop < 30; list.replaceChildren();
    dbg.rows.filter(match).slice(-250).reverse().forEach(r => list.append(dbgRow(r))); if (stick) list.scrollTop = 0;
  }
  function dbgDetail(r) {
    const box = $("dbg-detail"); box.replaceChildren(); const dl = el("dl"), skip = new Set(["id", "kind", "title", "ts", "system", "tail", "reply", "result", "args", "chunks", "reflection", "text"]);
    dl.append(el("dt", "", "when"), el("dd", "", new Date(r.ts * 1000).toLocaleString()), el("dt", "", "kind"), el("dd", "", r.kind), el("dt", "", "title"), el("dd", "", r.title || ""));
    Object.keys(r).filter(k => !skip.has(k) && r[k] != null && r[k] !== "").forEach(k => dl.append(el("dt", "", k), el("dd", "", typeof r[k] === "object" ? JSON.stringify(r[k]) : String(r[k])))); box.append(dl);
    const blob = (label, v) => { if (v == null || v === "" || (Array.isArray(v) && !v.length)) return; box.append(el("h2", "", label)); box.append(el("pre", "", typeof v === "string" ? v : JSON.stringify(v, null, 2))); };
    blob("text", r.text); blob("args", r.args); blob("result", r.result); blob("reply", r.reply); blob("reflection", r.reflection); blob("chunks", r.chunks); blob("recent messages", r.tail); blob("system prompt", r.system);
  }
  function dbgAdd(r) {
    dbg.rows.push(r); if (dbg.rows.length > 600) dbg.rows.shift(); dbgStats();
    if (!dbg.paused && match(r)) { const list = $("dbg-list"); list.prepend(dbgRow(r)); while (list.children.length > 250) list.lastChild.remove(); }
  }

  // ------------------------------------------------------------------ events
  // ------------------------------------------------------------------ pacer badges (owner)
  const kfmt = (n) => n >= 1000 ? (n / 1000).toFixed(1).replace(/\.0$/, "") + "k" : String(n);
  function pacerBadge(p) {
    const box = $("pacer"); if (!p || !S.me || !S.me.admin) { box.hidden = true; return; }
    box.hidden = false;
    const rpmLeft = 1 - p.rpm_used / p.rpm_limit, tpmLeft = 1 - p.tpm_used / p.tpm_limit;
    const red = p.latency_avg > 4 || tpmLeft <= 0 || p.backoff && p.timeouts > 0 && p.latency_avg > 4, amber = !red && (p.latency_avg > 3 || rpmLeft < .2 || tpmLeft < .2 || p.backoff);
    box.className = "pacer" + (red ? " bad" : amber ? " warn" : "");
    const est = p.pending ? " (est)" : "";
    $("pc-rpm").textContent = "⚡ " + p.rpm_used + "/" + p.rpm_limit + " rpm";
    $("pc-tpm").textContent = "📊 " + kfmt(p.tpm_used) + "/" + kfmt(p.tpm_limit) + " tpm" + est;
    $("pc-lat").textContent = "⏱ " + (p.latency_avg ? p.latency_avg.toFixed(1) + "s avg" : "idle");
    box.title = "LLM pacing: " + (p.backoff ? "easing off (soft throttle)" : "normal") + " · timeouts " + p.timeouts + " · refusals " + p.refusals + (p.boosted ? " · project boost on" : "");
  }

  // ------------------------------------------------------------------ files (her computer)
  const FS = { path: "", dir: false, editing: false, history: [] };
  const canWrite = () => S.me && S.me.level >= 2;
  function fsApi(url, opt) { return fetch(url, Object.assign({ credentials: "same-origin" }, opt || {})).then(r => r.json().then(j => { if (!r.ok) throw new Error(j.error || r.status); return j; })); }
  function fsAgo(ts) { const s = Date.now() / 1000 - ts; return s < 90 ? "just now" : s < 5400 ? Math.round(s / 60) + "m ago" : s < 172800 ? Math.round(s / 3600) + "h ago" : Math.round(s / 86400) + "d ago"; }
  function fsTree() {
    fsApi("/api/fs/tree").then(j => {
      const box = $("fs-tree"); box.replaceChildren();
      const walk = (rows, into) => rows.forEach(r => {
        if (r.type === "dir") {
          const d = el("details", "tdir"); d.open = r.path.split("/").length < 2 || FS.path.startsWith(r.path + "/");
          const sm = el("summary", FS.path === r.path ? "sel" : "", r.name + "/"); sm.onclick = () => { FS.path = r.path; FS.dir = true; fsShowDir(r); };
          d.append(sm); const inner = el("div", "tin"); walk(r.children || [], inner); d.append(inner); into.append(d);
        } else {
          const f = el("button", "tfile" + (FS.path === r.path ? " sel" : ""), r.name); f.append(el("small", "", r.size > 1023 ? Math.round(r.size / 1024) + " KB" : r.size + " B"));
          f.onclick = () => fsOpen(r.path); into.append(f);
        }
      });
      walk(j.tree || [], box);
      const st = j.status || {}; $("fs-usage").textContent = (st.files || 0) + " files · " + Math.round((st.bytes || 0) / 1024) + " KB" + (st.unsaved ? " · " + st.unsaved + " unsaved" : "");
    }).catch(err => { $("fs-tree").replaceChildren(el("div", "muted pad", String(err.message || err))); });
  }
  function fsActions() {
    const isFile = !!FS.path && !FS.dir, mem = canWrite(), admin = S.me && S.me.admin, inProjects = /^projects(\/|$)/.test(FS.path);
    $("fs-open").hidden = !isFile; $("fs-edit").hidden = !isFile || !mem || /^public\//.test(FS.path); $("fs-save").hidden = !FS.editing;
    $("fs-promote").hidden = !(admin && FS.path && inProjects);
    $("fs-edit").textContent = FS.editing ? "Cancel" : "Edit";
  }
  function fsShowDir(r) {
    FS.editing = false; $("fs-path").textContent = FS.path + "/"; $("fs-view").hidden = false; $("fs-area").hidden = true;
    $("fs-view").textContent = (r.children || []).map(c => (c.type === "dir" ? "[dir] " : "") + c.name).join("\n") || "(empty)";
    $("fs-hist").replaceChildren(); $("fs-diff").textContent = ""; $("fs-promote-box").hidden = true; fsActions();
  }
  function fsOpen(path, rev) {
    FS.path = path; FS.dir = false; FS.editing = false; $("fs-promote-box").hidden = true;
    fsApi("/api/fs/file?path=" + encodeURIComponent(path) + (rev ? "&rev=" + rev : "")).then(j => {
      $("fs-path").textContent = j.path + (rev ? "  @ " + rev : ""); const v = $("fs-view"); v.hidden = false; v.textContent = j.content; $("fs-area").hidden = true;
      FS.history = j.history || []; fsHist(); $("fs-diff").textContent = ""; fsActions(); fsTree();
    }).catch(err => { $("fs-view").textContent = String(err.message || err); });
  }
  function fsHist() {
    const box = $("fs-hist"); box.replaceChildren();
    FS.history.forEach((h, i) => {
      const row = el("button", "hrow" + (h.limited ? " limited" : ""), ""); row.append(el("b", "", h.subject || h.rev), el("small", "", fsAgo(h.ts) + (h.by ? " · " + h.by : "") + (h.limited ? " · cut short by rate limit" : "")));
      row.title = h.limited ? "Taken during a rate-limited episode" : h.rev;
      row.onclick = () => { const older = FS.history[i + 1];
        if (!older) { fsOpen(FS.path, h.rev); return; }
        fsApi("/api/fs/diff?a=" + older.rev + "&b=" + h.rev + "&path=" + encodeURIComponent(FS.path)).then(j => fsDiff(j.diff, h.limited)).catch(err => { $("fs-diff").textContent = String(err.message || err); }); };
      box.append(row);
    });
    if (!FS.history.length) box.append(el("div", "muted pad", "no history for this yet"));
  }
  function fsDiff(text, limited) {
    const pre = $("fs-diff"); pre.replaceChildren(); pre.classList.toggle("limited", !!limited);
    (text || "(no differences)").split("\n").forEach(l => pre.append(el("div", l[0] === "+" && l[1] !== "+" ? "add" : l[0] === "-" && l[1] !== "-" ? "del" : "", l || " ")));
  }
  $("fs-edit").onclick = () => {
    FS.editing = !FS.editing; $("fs-area").hidden = !FS.editing; $("fs-view").hidden = FS.editing; if (FS.editing) $("fs-area").value = $("fs-view").textContent; fsActions();
  };
  $("fs-save").onclick = () => {
    fetch("/api/fs/write", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: FS.path, content: $("fs-area").value }) })
      .then(r => r.json().then(j => { if (!r.ok) throw new Error(j.error); fsOpen(FS.path); toast({ text: "Saved " + FS.path, tone: "good", ms: 2500 }); }))
      .catch(err => toast({ title: "Not saved", text: String(err.message || err), tone: "warn" }));
  };
  $("fs-open").onclick = () => { send({ type: "fs", action: "open", path: FS.path }); view("desk"); };
  $("fs-promote").onclick = () => send({ type: "admin", action: "promote", path: FS.path, dry_run: true });
  function promotePlan(p) {
    const box = $("fs-promote-box"); box.hidden = false; box.replaceChildren(el("h3", "", "Publish " + p.source + " to public/" + p.dest.slice(7)));
    const ul = el("ul", ""); p.items.forEach(i => ul.append(el("li", i.state, i.to + "  (" + i.state + ", " + i.size + " B)"))); box.append(ul);
    if (p.diff) { const d = el("pre", "code fdiff"); p.diff.split("\n").forEach(l => d.append(el("div", l[0] === "+" && l[1] !== "+" ? "add" : l[0] === "-" && l[1] !== "-" ? "del" : "", l || " "))); box.append(d); }
    const go = el("button", "mini go", p.items.every(i => i.state === "same") ? "Nothing new to publish" : "Publish"), no = el("button", "mini", "Cancel");
    go.disabled = p.items.every(i => i.state === "same");
    go.onclick = () => { send({ type: "admin", action: "promote", path: FS.path }); box.hidden = true; }; no.onclick = () => { box.hidden = true; };
    box.append(el("div", "row", ""), go, no);
  }
  function fsEvent(d) { if (S.view === "files") { fsTree(); if (FS.path && !FS.dir && d.path === FS.path && !FS.editing) fsOpen(FS.path); } }

  function load(snap) {
    setMe(snap.me); setUi(snap.ui); S.scenes = snap.scenes || []; loadGuild(snap.hud); loadDesk(snap.desk); mind(snap.mind);
    if (snap.debug) { dbg.rows = snap.debug; dbgStats(); dbgRender(); }
    pacerBadge(snap.pacer);
  }
  function onEvent(e) {
    const d = e.data;
    switch (e.type) {
      case "snapshot": load(e); break;
      case "session": loadGuild(d); break;
      case "state": setState(d.state); break;
      case "roster": roster(d.members); break;
      case "line": addLine(d); break;
      case "speak": clearTimeout(capTimer); speak(d); break;
      case "stats": stats(d); break;
      case "window": upsertWindow(d); break;
      case "window_close": removeWindow(d.id); break;
      case "desk": loadDesk(d.desk); break;
      case "mind": mind(d); break;
      case "life": lifeEvent(d); break;
      case "layout": view("desk"); arrange(d.mode, d.key); break;
      case "toast": toast(d); break;
      case "ui": setUi(d); break;
      case "focus": focusWindow(d.id); break;
      case "view": if (d.tab !== "debug" || (S.me && S.me.admin)) view(d.tab); break;
      case "scenes": S.scenes = d.scenes || []; break;
      case "debug": dbgAdd(d); break;
      case "pacer": pacerBadge(d); break;
      case "fs": fsEvent(d); break;
      case "promote_plan": promotePlan(d); break;
    }
  }
  function connect() {
    ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
    ws.onopen = () => { setLink(true); backoff = 1000; };
    ws.onmessage = (m) => { try { onEvent(JSON.parse(m.data)); } catch (err) { console.error(err); } };
    ws.onclose = () => { setLink(false);
      fetch("/api/state", { credentials: "same-origin" }).then(r => { if (r.status === 401) location.reload(); else setTimeout(connect, backoff = Math.min(backoff * 1.6, 15000)); }).catch(() => setTimeout(connect, backoff = Math.min(backoff * 1.6, 15000))); };
  }

  // ------------------------------------------------------------------ palette & composer
  const ACCENTS = { cyan: "#5b9dff", violet: "#a78bfa", pink: "#ff7ac6", lime: "#b6f35c", amber: "#ffc857", coral: "#ff6b6b", mint: "#4df0b4" };
  function commands() {
    const c = [];
    ["desk", "call", "mind"].concat(S.me && S.me.admin ? ["debug"] : []).forEach(v => c.push({ t: "Go to " + v, run: () => view(v) }));
    ["tile", "cascade", "tidy"].forEach(m => c.push({ t: "Arrange windows: " + m, run: () => { view("desk"); arrange(m); } }));
    c.push({ t: "Clear the desk", s: "closes unpinned windows", run: () => [...wins.values()].forEach(r => { if (!r.w.pinned) { send({ type: "close", id: r.w.id }); removeWindow(r.w.id); } }) });
    Object.keys(ACCENTS).forEach(k => c.push({ t: "Accent: " + k, s: "this browser", run: () => { S.accent = ACCENTS[k]; applyAccent(); } }));
    ["aurora", "grid", "void", "sunset", "matrix", "plain"].forEach(k => c.push({ t: "Background: " + k, s: "this browser", run: () => { $("deskwrap").className = "scene-" + k; } }));
    S.scenes.forEach(n => c.push({ t: "Load scene: " + n, run: () => send({ type: "scene", action: "load", name: n }) }));
    c.push({ t: "Save this arrangement as a scene…", run: () => { const n = prompt("Scene name?"); if (n) send({ type: "scene", action: "save", name: n }); } });
    wins.forEach(r => c.push({ t: "Focus: " + r.w.title, s: r.w.kind, run: () => focusWindow(r.w.id) }));
    c.push({ t: "Log out of this browser", run: logout });
    return c;
  }
  let palSel = 0, palItems = [];
  function palRender() {
    const q = $("pal-input").value.toLowerCase(), list = $("pal-list"); list.replaceChildren();
    palItems = commands().filter(c => c.t.toLowerCase().includes(q)).slice(0, 30);
    const ask = $("pal-input").value.trim(); if (ask) palItems.push({ t: "Ask Theo: " + ask, run: () => send({ type: "say", text: ask }) });
    palSel = Math.min(palSel, Math.max(0, palItems.length - 1));
    palItems.forEach((c, i) => { const d = el("div", "pal-item" + (i === palSel ? " sel" : "")); d.setAttribute("role", "option"); d.append(el("span", "", c.t), el("small", "", c.s || "")); d.onclick = () => palRun(c); list.append(d); });
  }
  function palRun(c) { palClose(); c.run(); }
  function palOpen() { $("palette").hidden = false; $("pal-input").value = ""; palSel = 0; palRender(); $("pal-input").focus(); }
  function palClose() { $("palette").hidden = true; }
  $("pal-input").addEventListener("input", () => { palSel = 0; palRender(); });
  $("pal-input").addEventListener("keydown", (e) => {
    if (e.key === "Escape") palClose();
    else if (e.key === "ArrowDown") { palSel = Math.min(palItems.length - 1, palSel + 1); palRender(); e.preventDefault(); }
    else if (e.key === "ArrowUp") { palSel = Math.max(0, palSel - 1); palRender(); e.preventDefault(); }
    else if (e.key === "Enter" && palItems[palSel]) palRun(palItems[palSel]);
  });
  $("palette").addEventListener("pointerdown", (e) => { if (e.target === $("palette")) palClose(); });
  document.addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); $("palette").hidden ? palOpen() : palClose(); } });
  function logout() { fetch("/logout", { method: "POST", credentials: "same-origin" }).finally(() => location.reload()); }

  $("composer").addEventListener("submit", (ev) => {
    ev.preventDefault(); const i = $("say"), t = i.value.trim(); if (!t) return; i.value = "";
    let m;
    if ((m = t.match(/^\/open\s+(\S+)/i))) return send({ type: "open", url: /^[a-z]+:\/\//i.test(m[1]) ? m[1] : "https://" + m[1] });
    if ((m = t.match(/^\/(tile|cascade|tidy)\b/i))) { view("desk"); return arrange(m[1].toLowerCase()); }
    if ((m = t.match(/^\/theme\s+(\w+)/i)) && ACCENTS[m[1].toLowerCase()]) { S.accent = ACCENTS[m[1].toLowerCase()]; return applyAccent(); }
    if ((m = t.match(/^\/scene\s+(save|load)\s+(.+)/i))) return send({ type: "scene", action: m[1].toLowerCase(), name: m[2].trim() });
    if (/^\/(debug|mind|call|desk)\b/i.test(t)) return view(t.slice(1).toLowerCase());
    send({ type: "say", text: t });
  });
  document.querySelectorAll("#dial [data-view]").forEach(b => { b.onclick = () => { view(b.dataset.view); dialOpen(false); }; });
  $("btn-sound").onclick = () => setSound(!S.sound); soundUi(); $("btn-palette").onclick = palOpen; $("dial-palette").onclick = () => { dialOpen(false); palOpen(); }; $("btn-logout").onclick = logout;
  const tool = (fn) => () => { view("desk"); fn(); dialOpen(false); };
  $("btn-tile").onclick = tool(() => arrange("tile")); $("btn-cascade").onclick = tool(() => arrange("cascade")); $("btn-tidy").onclick = tool(() => arrange("tidy"));
  $("btn-closeall").onclick = tool(() => [...wins.values()].forEach(r => { if (!r.w.pinned) { send({ type: "close", id: r.w.id }); removeWindow(r.w.id); } }));
  $("rail-scenes").onclick = () => { const m = $("scenes-menu"); m.replaceChildren(); if (!S.scenes.length) m.append(el("div", "muted", "No saved scenes. Ask Theo to save one, or use the palette."));
    S.scenes.forEach(n => { const b = el("button", "", n); b.onclick = () => { send({ type: "scene", action: "load", name: n }); m.hidden = true; }; m.append(b); }); m.hidden = !m.hidden; };
  document.addEventListener("pointerdown", (e) => { const m = $("scenes-menu"); if (!m.hidden && !m.contains(e.target) && e.target.closest("#rail-scenes") == null) m.hidden = true; });
  window.addEventListener("resize", relayoutSoon);
  dbgFilters(); dbgActions(); dbgStats();

  // ------------------------------------------------------------------ the dial
  const dial = $("dial"), hub = $("dial-hub");
  function dialLayout() {
    // two quarter-circle rings fanning up and to the right from the hub (bottom-left corner)
    [[1, 104], [2, 178]].forEach(([ring, radius]) => {
      const items = [...dial.querySelectorAll('.d-item[data-ring="' + ring + '"]')].filter(b => !b.hidden);
      items.forEach((b, k) => {
        const a = (items.length === 1 ? 45 : (k / (items.length - 1)) * 90) * Math.PI / 180, off = b.classList.contains("tool") ? 19 : 22;
        const x = Math.sin(a) * radius, y = -Math.cos(a) * radius;
        b.style.setProperty("--x", Math.round(x) + "px"); b.style.setProperty("--y", Math.round(y) + "px"); b.style.setProperty("--i", String(k + (ring === 2 ? 4 : 0)));
        b.style.marginLeft = (22 - off) + "px"; b.style.marginTop = (22 - off) + "px";
      });
    });
  }
  let dialTimer = 0;
  function dialOpen(on) {
    clearTimeout(dialTimer); dial.dataset.open = String(!!on); hub.setAttribute("aria-expanded", String(!!on)); hub.setAttribute("aria-label", on ? "Close navigation" : "Open navigation"); if (on) dialLayout();
  }
  hub.onclick = () => dialOpen(dial.dataset.open !== "true");
  dial.addEventListener("pointerenter", (e) => { if (e.pointerType === "mouse") { clearTimeout(dialTimer); dialTimer = setTimeout(() => dialOpen(true), 140); } });
  dial.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") { clearTimeout(dialTimer); dialTimer = setTimeout(() => dialOpen(false), 520); } });
  hub.addEventListener("wheel", (e) => {   // scroll the hub to flip through the views
    e.preventDefault(); const names = [...dial.querySelectorAll("[data-view]")].filter(b => !b.hidden).map(b => b.dataset.view), i = names.indexOf(S.view);
    view(names[(i + (e.deltaY > 0 ? 1 : names.length - 1)) % names.length]);
  }, { passive: false });
  document.addEventListener("pointerdown", (e) => { if (dial.dataset.open === "true" && !dial.contains(e.target)) dialOpen(false); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && dial.dataset.open === "true") return dialOpen(false);
    if (e.altKey && /^[1-9]$/.test(e.key)) { const b = [...dial.querySelectorAll("[data-view]")].filter(x => !x.hidden)[Number(e.key) - 1]; if (b) { e.preventDefault(); view(b.dataset.view); } }
  });
  dialLayout();
  const tele = $("telemetry"); const tick = () => { const d = new Date(); tele.textContent = "SYS " + d.toLocaleTimeString([], { hour12: false }) + " · " + (S.me ? S.me.label : "guest"); };
  tick(); setInterval(tick, 1000);

  // ------------------------------------------------------------------ the orb
  const cvBig = $("orb"), cvMini = $("orb-mini");
  const color = () => getComputedStyle(document.body).getPropertyValue("--accent").trim() || "#5b9dff";
  function orb(cv, t, col, big) {
    const g = cv.getContext("2d"); if (!g) return; const W = cv.width, c = W / 2;
    g.clearRect(0, 0, W, W); g.lineCap = "round"; g.strokeStyle = col; g.fillStyle = col;
    const grd = g.createRadialGradient(c, c, 0, c, c, W * .2 * (1 + S.level)); grd.addColorStop(0, col + "cc"); grd.addColorStop(1, "transparent");
    g.globalAlpha = .55 + S.level * .4; g.fillStyle = grd; g.beginPath(); g.arc(c, c, W * .22 * (1 + S.level), 0, 7); g.fill(); g.globalAlpha = 1;
    (big ? [[.46, 90, 1], [.40, 60, -1.4], [.33, 40, 2]] : [[.44, 24, 1]]).forEach(([r, n, v]) => {
      g.lineWidth = big ? 2 : 4; g.globalAlpha = .35 + .3 * S.level;
      for (let k = 0; k < n; k++) { const a = (k / n) * Math.PI * 2 + S.t * v, len = (k % 5 === 0 ? 22 : 10) * (big ? 1 : 1.6) * (1 + (S.state === "speaking" ? S.level * (.6 + .4 * Math.sin(k * 3 + t * 9)) : 0));
        g.beginPath(); g.moveTo(c + Math.cos(a) * r * W, c + Math.sin(a) * r * W); g.lineTo(c + Math.cos(a) * (r * W - len), c + Math.sin(a) * (r * W - len)); g.stroke(); }
    });
    g.globalAlpha = .9; g.lineWidth = big ? 5 : 8;
    for (let i = 0; i < (big ? 3 : 1); i++) { const a0 = S.t * (2 + i) * (i % 2 ? -1 : 1) + i * 2.1, span = S.state === "thinking" ? 1.3 : .7; g.beginPath(); g.arc(c, c, W * (.27 - i * .03), a0, a0 + span); g.stroke(); }
  }
  function frame(ts) {
    const t = ts / 1000, c = color(); S.t += (reduce ? .05 : ({ idle: .12, listening: .35, thinking: 1.6, speaking: .7 }[S.state] || .2)) * .016;
    S.target = { idle: .05, listening: .22 + .06 * Math.sin(t * 2), thinking: .35, speaking: .45 + .35 * Math.abs(Math.sin(t * 7.3) * Math.sin(t * 3.1)) }[S.state] || .1; S.level += (S.target - S.level) * .08;
    try { orb(cvMini, t, /^#/.test(c) ? c : "#5b9dff", false); orb(cvBig, t, /^#/.test(c) ? c : "#5b9dff", true); } catch (_) {}
    requestAnimationFrame(frame);
  }
  try { requestAnimationFrame(frame); } catch (_) {}
  connect();
  window.__theo = { onEvent, load, wins, arrange, view, S, dbg, send: (o) => send(o) };   // handy for tests and the browser console
})();
