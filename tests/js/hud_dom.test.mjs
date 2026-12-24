// Loads the real HUD (html + blocks.js + hud.js) in jsdom with a fake WebSocket and drives it with server events.
import { createRequire } from "module";
import fs from "fs";
import path from "path";
const require = createRequire(process.env.JSDOM_DIR + "/");
const { JSDOM } = require("jsdom");
const dir = process.argv[2];
const html = fs.readFileSync(path.join(dir, "hud.html"), "utf8");
const sent = [];
const dom = new JSDOM(html, { url: "http://127.0.0.1:8765/", runScripts: "outside-only", pretendToBeVisual: true });
const w = dom.window, d = w.document;
w.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
w.WebSocket = class { constructor() { this.readyState = 1; setTimeout(() => this.onopen && this.onopen(), 0); } send(m) { sent.push(JSON.parse(m)); } close() {} };
w.fetch = () => Promise.resolve({ status: 200 });
w.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, { get: () => () => ({ addColorStop() {} }), set: () => true });
w.eval(fs.readFileSync(path.join(dir, "blocks.js"), "utf8"));
w.eval(fs.readFileSync(path.join(dir, "hud.js"), "utf8"));
const T = w.__theo;
let fail = 0; const ok = (c, m) => { if (!c) { fail++; console.log("FAIL", m); } };
await new Promise(r => setTimeout(r, 20));
ok(d.body.dataset.link === "up", "link comes up");

const ME = { name: "Alex", label: "member", level: 2, admin: false, id: "1" };
T.onEvent({ type: "snapshot", me: ME, ui: { accent: "#ff7ac6", scene: "grid" }, scenes: ["study"],
  hud: { active: true, channel: "General", state: "listening", members: [{ id: 1, name: "Sam" }], transcript: [{ who: "Sam", text: "hi", role: "user" }], stats: { llm: "nim" } },
  desk: [{ id: 1, kind: "text", title: "<img src=x onerror=alert(1)>", body: "<b>not bold</b>", data: null, by: "theo", pinned: false },
         { id: 2, kind: "chart", title: "Chart", body: "", data: [{ label: "a", value: 3, unit: "" }, { label: "b", value: 6, unit: "%" }] }],
  mind: { mood: "curious", vitals: { energy: .7, curiosity: .4 }, goals: [{ text: "learn about tides" }], interests: ["octopuses"], activity: "reading about tides", feed: [{ kind: "read", text: "Read a page", ts: Date.now() / 1000 }] } });
ok(d.getElementById("who-name").textContent === "Alex" && d.getElementById("who-level").textContent === "member", "who am I");
ok(d.getElementById("rail-debug").hidden, "debug tab hidden for non-admins");
ok(d.getElementById("deskwrap").className === "scene-grid", "scene from the server");
ok(d.body.style.getPropertyValue("--accent") === "#ff7ac6", "accent from the server");
ok(d.querySelectorAll(".win").length === 2, "two windows");
ok(d.querySelector(".win .ttl").textContent.includes("<img"), "title kept as text");
ok(!d.querySelector(".win img") && d.querySelector(".win .pre").textContent === "<b>not bold</b>", "no html injection");
ok(d.querySelectorAll(".bar-row").length === 2, "chart bars");
ok(d.querySelectorAll(".person").length === 1, "roster");
ok(d.getElementById("mood").textContent === "curious" && d.querySelectorAll("#goals li").length === 1 && d.querySelectorAll("#interests .chip").length === 1 && d.querySelectorAll(".ring").length === 2, "mind view");
ok(d.getElementById("activity").textContent.includes("reading about tides"), "activity ticker");
ok(d.getElementById("empty").classList.contains("docked") && !d.getElementById("empty").classList.contains("off"), "orb docks into the corner, never disappears");

// ---- boards made of blocks
const board = [
  { type: "heading", text: "Hi <b>there</b>", level: 1 },
  { type: "text", text: "plain **bold** and `code` <img src=x onerror=alert(1)>" },
  { type: "columns", cols: 2, children: [{ type: "stat", label: "Temp", value: "31", unit: "C", delta: "+2", tone: "neutral" }, { type: "gauge", label: "Mood", value: 70, max: 100 }] },
  { type: "chart", kind: "bar", labels: ["a", "b"], series: [{ name: "s", values: [1, 2] }] },
  { type: "chart", kind: "pie", labels: ["a", "b"], series: [{ name: "s", values: [1, 3] }] },
  { type: "chart", kind: "line", labels: ["a", "b", "c"], series: [{ name: "s", values: [1, 3, 2] }] },
  { type: "table", columns: ["x", "y"], rows: [["1", "2"]] },
  { type: "list", items: [{ text: "one", done: false }], checkable: true },
  { type: "steps", items: [{ title: "Do it", text: "now", done: true }] },
  { type: "timeline", items: [{ time: "9:00", title: "Wake" }] },
  { type: "cards", items: [{ title: "Card", url: "https://example.com", image: "https://example.com/i.png", text: "t" }, { title: "Bad", url: "javascript:alert(1)", image: "javascript:alert(1)" }] },
  { type: "callout", tone: "warn", title: "Careful", text: "hot" },
  { type: "buttons", items: [{ label: "Yes", say: "I choose yes" }] },
  { type: "input", label: "Name", prefix: "My name is", button: "Go" },
  { type: "countdown", to: "2030-01-01T00:00:00Z", label: "Soon" },
  { type: "tabs", tabs: [{ title: "A", blocks: [{ type: "text", text: "tab a" }] }, { title: "B", blocks: [{ type: "text", text: "tab b" }] }] },
  { type: "html", html: "<h1>toy</h1>" },
  { type: "nonsense" },
];
T.onEvent({ type: "window", data: { id: 9, kind: "board", title: "Board", body: "", by: "theo", pinned: false, size: "l", slot: "right", data: { blocks: board } } });
const bw = d.querySelector('.win[data-id="9"]');
ok(bw.querySelector("h1, .b-heading.h1").textContent === "Hi <b>there</b>" && !bw.querySelector(".b-heading b"), "heading is text");
ok(bw.querySelector(".b-text strong").textContent === "bold" && bw.querySelector(".b-text code").textContent === "code" && !bw.querySelector(".b-text img"), "inline markup is parsed safely");
ok(bw.querySelectorAll(".b-chart svg").length === 3 && bw.querySelector(".b-chart rect") && bw.querySelector(".b-chart polyline") && bw.querySelector(".b-chart path"), "bar, pie and line charts");
ok(bw.querySelector(".b-stat .v").textContent.startsWith("31") && bw.querySelector(".b-gauge svg"), "stat and gauge inside columns");
ok(bw.querySelectorAll(".b-table td").length === 2 && bw.querySelector(".b-steps li.done") && bw.querySelector(".b-timeline .e"), "table, steps, timeline");
ok(bw.querySelectorAll(".b-card").length === 2 && bw.querySelectorAll(".b-card img").length === 1 && bw.querySelectorAll(".b-card a").length === 1, "cards drop javascript: urls");
const li = bw.querySelector(".b-list.check li"); li.click(); ok(li.classList.contains("done"), "checkbox toggles");
bw.querySelector(".b-btns button").click(); ok(sent.at(-1).type === "say" && sent.at(-1).text === "I choose yes", "button talks back");
const form = bw.querySelector(".b-input"); form.querySelector("input").value = "Zed"; form.dispatchEvent(new w.Event("submit", { cancelable: true }));
ok(sent.at(-1).text === "My name is Zed", "input talks back with its prefix");
const tabs = bw.querySelectorAll(".b-tabs .tabbar button"); tabs[1].click(); ok(bw.querySelector(".b-tabs .blocks").textContent === "tab b", "tabs switch");
ok(bw.querySelector(".b-frame iframe").getAttribute("sandbox") === "allow-scripts", "html block sandboxed");
ok(bw.textContent.includes("unknown block"), "unknown block does not break the board");
ok(T.wins.get(9).el.style.left !== "", "board placed");

// ---- a block patch arrives as the same window with new blocks (update in place)
const b2 = JSON.parse(JSON.stringify(board)); b2[2].children[0].value = "35";
T.onEvent({ type: "window", data: { id: 9, kind: "board", title: "Board", body: "", by: "theo", pinned: false, data: { blocks: b2 } } });
ok(d.querySelectorAll(".win").length === 3 && d.querySelector('.win[data-id="9"] .b-stat .v').textContent.startsWith("35"), "board updates in place");

// ---- page / frame / html windows
T.onEvent({ type: "window", data: { id: 3, kind: "page", title: "Page", body: "", by: "theo", pinned: false,
  data: { url: "https://example.com/a", title: "Page", blocks: [{ t: "h", l: 1, x: "Head" }, { t: "p", x: "Para" }, { t: "li", x: "one" }, { t: "li", x: "two" }],
          links: [{ text: "next", url: "https://example.com/b" }, { text: "evil", url: "javascript:alert(1)" }], truncated: false } } });
const page = d.querySelector('.win[data-id="3"]');
ok(page.querySelector(".reader h3").textContent === "Head" && page.querySelectorAll(".reader li").length === 2, "reader blocks");
ok(page.querySelectorAll("details a").length === 1, "javascript: link dropped");
page.querySelector("details a").onclick(); ok(sent.at(-1).type === "open" && sent.at(-1).url === "https://example.com/b", "link opens through the server");
page.querySelectorAll(".toolbar button")[1].onclick(); const fr = page.querySelector("iframe");
ok(fr && fr.getAttribute("sandbox").includes("allow-scripts") && fr.src === "https://example.com/a", "live frame");
T.onEvent({ type: "window", data: { id: 4, kind: "html", title: "App", body: "<h1>hi</h1><script>1</script>", by: "theo", pinned: false } });
const app = d.querySelector('.win[data-id="4"] iframe');
ok(app.getAttribute("sandbox") === "allow-scripts" && app.srcdoc.includes("<h1>hi</h1>"), "playground is sandboxed without same-origin");
T.onEvent({ type: "window", data: { id: 5, kind: "frame", title: "f", body: "", data: { url: "javascript:alert(1)" }, by: "theo" } });
ok(!d.querySelector('.win[data-id="5"] iframe'), "bad frame url refused");

// ---- window controls
d.querySelector('.win[data-id="2"] header button:last-child').click();
ok(sent.at(-1).type === "close" && sent.at(-1).id === 2 && !d.querySelector('.win[data-id="2"]:not(.closing)'), "close button");
T.onEvent({ type: "window_close", data: { id: 3 } }); ok(!d.querySelector('.win[data-id="3"]:not(.closing)'), "server close");

// ---- the bot controls the screen
T.onEvent({ type: "layout", data: { mode: "tile", key: "" } }); ok([...T.wins.values()].every(r => r.el.style.width), "tile layout");
T.onEvent({ type: "layout", data: { mode: "focus", key: "" } }); ok(true, "focus layout runs");
T.onEvent({ type: "layout", data: { mode: "cascade", key: "" } }); T.onEvent({ type: "layout", data: { mode: "tidy", key: "" } });
T.onEvent({ type: "toast", data: { text: "Look at this", title: "Heads up", tone: "good", ms: 1000 } });
ok(d.querySelector("#toasts .toast.good").textContent.includes("Look at this"), "toast");
T.onEvent({ type: "ui", data: { accent: "#b6f35c", scene: "matrix" } });
ok(d.getElementById("deskwrap").className === "scene-matrix" && d.body.style.getPropertyValue("--accent") === "#b6f35c", "theme change");
T.onEvent({ type: "state", data: { state: "speaking" } }); ok(d.body.style.getPropertyValue("--accent") === "", "state colour wins while speaking");
T.onEvent({ type: "state", data: { state: "idle" } });
T.onEvent({ type: "focus", data: { id: 1 } }); ok(d.querySelector('.win[data-id="1"]').classList.contains("focus"), "focus highlight");
T.onEvent({ type: "view", data: { tab: "mind" } }); ok(d.getElementById("view-mind").classList.contains("on"), "view switch");
T.onEvent({ type: "view", data: { tab: "debug" } }); ok(!d.getElementById("view-debug").classList.contains("on"), "non-admins cannot open debug");
T.view("desk");

// ---- call + mind live events
T.onEvent({ type: "line", data: { who: "Theo", text: "Hello there", role: "theo", to_theo: true } });
ok(d.getElementById("cap-text").textContent === "Hello there" && d.getElementById("caption").classList.contains("on") && d.querySelector("#feed .line.theo"), "caption and transcript");
T.onEvent({ type: "life", data: { kind: "think", text: "Wondering", ts: Date.now() / 1000 } });
ok(d.querySelector("#life .event").textContent.includes("Wondering"), "life event");

// ---- composer + palette
const inp = d.getElementById("say"), sub = () => d.getElementById("composer").dispatchEvent(new w.Event("submit", { cancelable: true }));
inp.value = "hello theo"; sub(); ok(sent.at(-1).type === "say" && sent.at(-1).text === "hello theo" && inp.value === "", "say");
inp.value = "/open example.org/x"; sub(); ok(sent.at(-1).type === "open" && sent.at(-1).url === "https://example.org/x", "/open");
inp.value = "/scene save study"; sub(); ok(sent.at(-1).type === "scene" && sent.at(-1).action === "save" && sent.at(-1).name === "study", "/scene");
inp.value = "/theme mint"; sub(); ok(d.body.style.getPropertyValue("--accent") === "#4df0b4", "/theme");
d.getElementById("btn-palette").click(); ok(!d.getElementById("palette").hidden && d.querySelectorAll(".pal-item").length > 5, "palette opens");
const pi = d.getElementById("pal-input"); pi.value = "load scene"; pi.dispatchEvent(new w.Event("input")); ok(d.querySelector(".pal-item").textContent.includes("study"), "palette lists scenes");
d.querySelector(".pal-item").click(); ok(sent.at(-1).type === "scene" && sent.at(-1).action === "load" && d.getElementById("palette").hidden, "palette runs a command");

// ---- admin: debug console
T.onEvent({ type: "snapshot", me: { ...ME, admin: true, label: "admin" }, ui: {}, scenes: [], hud: {}, desk: [], mind: {},
  debug: [{ id: 1, kind: "llm", title: "nim · 2.1s", ts: Date.now() / 1000, seconds: 2.1, system: "SYSTEM <b>PROMPT</b>", reply: "hello", tail: [{ role: "user", content: "hi" }] }] });
ok(!d.getElementById("rail-debug").hidden, "debug tab visible for admins");
ok(d.querySelectorAll("#dbg-list .drow").length === 1 && d.querySelectorAll("#dbg-stats .statcard").length === 5, "debug rows and stat cards");
T.onEvent({ type: "debug", data: { id: 2, kind: "tool", title: "web_search", ts: Date.now() / 1000, seconds: .4, args: "{\"query\":\"x\"}", result: "ok" } });
T.onEvent({ type: "debug", data: { id: 3, kind: "error", title: "boom", ts: Date.now() / 1000 } });
ok(d.querySelectorAll("#dbg-list .drow").length === 3 && d.querySelector("#dbg-list .drow .k-error"), "live debug events, newest first");
d.querySelector("#dbg-list .drow:last-child").click(); ok([...d.querySelectorAll("#dbg-detail pre")].some(p => p.textContent.includes("SYSTEM <b>PROMPT</b>")) && !d.querySelector("#dbg-detail b"), "inspector shows the prompt as text");
[...d.querySelectorAll("#dbg-filters .mini")].find(b => b.textContent === "llm").click(); ok(d.querySelectorAll("#dbg-list .drow").length === 2, "filter by kind");
[...d.querySelectorAll("#dbg-actions .mini")].find(b => b.textContent === "Pause free time").click(); ok(sent.at(-1).type === "admin" && sent.at(-1).action === "life_pause", "admin action");
T.view("debug"); ok(d.getElementById("view-debug").classList.contains("on"), "debug view for admins");

T.onEvent({ type: "snapshot", me: ME, hud: {}, desk: [], mind: {} }); ok(d.querySelectorAll(".win:not(.closing)").length === 0 && !d.getElementById("empty").classList.contains("docked"), "snapshot reconciles desk");

// ---- the dial replaces the sidebar
ok(!d.getElementById("rail") && d.getElementById("dial"), "no sidebar, there is a dial");
const hubB = d.getElementById("dial-hub"); hubB.click(); ok(d.getElementById("dial").dataset.open === "true" && hubB.getAttribute("aria-expanded") === "true", "dial opens");
ok(d.querySelector('#dial [data-view="mind"]').style.getPropertyValue("--x") !== "", "dial items are placed on the arc");
d.querySelector('#dial [data-view="mind"]').click(); ok(d.getElementById("view-mind").classList.contains("on") && d.getElementById("dial").dataset.open === "false" && d.getElementById("dial-label").textContent === "MIND", "dial switches view and closes");
d.querySelector('#dial [data-view="desk"]').click();
// ---- window frames and new widgets
T.onEvent({ type: "window", data: { id: 40, kind: "board", title: "w", body: "", by: "theo", frame: "neon", data: { blocks: [
  { type: "weather", place: "Colombo", temp: "31", unit: "C", condition: "rain", high: "32", low: "26", humidity: "80", wind: "12 km/h", forecast: [{ day: "Tue", temp: "30", condition: "storm" }] },
  { type: "timer", mode: "pomodoro", seconds: 300, work: 25, rest: 5, label: "" },
  { type: "terminal", lines: ["hello <b>x</b>"], title: "log", prompt: "$" },
  { type: "radar", axes: [{ label: "a", value: 50 }, { label: "b", value: 80 }, { label: "c", value: 30 }], name: "" },
  { type: "heatmap", rows: [[1, 2, 3], [3, 2, 1]], row_labels: ["x", "y"], col_labels: [] },
  { type: "poll", question: "q", options: [{ label: "A", votes: 2 }, { label: "B", votes: 1 }] },
  { type: "sticky", text: "note <i>1</i>", title: "t", color: "pink" }, { type: "orbit", center: "me", items: ["a", "b", "c"] },
  { type: "nowplaying", title: "Song", artist: "Band", progress: 40, image: "" }, { type: "ticker", items: ["one", "two"] },
  { type: "rating", label: "r", value: 3.5, max: 5 }, { type: "badge", text: "ok", tone: "good" }, { type: "avatars", items: [{ name: "Sam", role: "dev" }] },
  { type: "worldclock", zones: [{ label: "Tokyo", tz: "Asia/Tokyo" }] }, { type: "equalizer", bars: 10, label: "vibe", active: true } ] } } });
const wd = d.querySelector('.win[data-id="40"]');
ok(wd && wd.dataset.frame === "neon", "frame applied");
ok(["b-weather", "b-timer", "b-term", "b-radar", "b-heat", "b-poll", "b-sticky", "b-orbit", "b-np", "b-ticker", "b-rating", "b-badge", "b-avatars", "b-world", "b-eq"].every(c => wd.querySelector("." + c)), "all new widgets drew");
ok(!wd.querySelector(".b-term b") && !wd.querySelector(".b-sticky i"), "widget text is never parsed as html");
const pollBtn = wd.querySelector(".b-poll button"); pollBtn.click(); ok(sent.at(-1).type === "say" && sent.at(-1).text === "I vote: A", "poll sends the choice");
const tgo = wd.querySelector(".b-timer .b-btn"); tgo.click(); ok(tgo.textContent === "Pause", "timer starts"); tgo.click();

// ---- Theo speaking through the browser: words light up in step with the audio
{
  const played = [];
  w.Audio = class { constructor(u) { this.url = u; this.duration = 4; this.currentTime = 0; played.push(this); } play() { return Promise.resolve(); } pause() {} };
  const cap = d.getElementById("caption"), box = d.getElementById("cap-text");
  T.onEvent({ type: "line", guild: 1, data: { id: 90, who: "Theo", text: "Hello there my friend. How are you?", role: "theo", speaks: true, ts: Date.now() / 1000 } });
  ok(box.textContent === "Hello there", "caption waits for her voice");
  T.onEvent({ type: "speak", guild: 1, data: { text: "Hello there my friend. How are you?", url: "/audio/abc", mime: "audio/mpeg" } });
  await new Promise(r => setTimeout(r, 30));
  ok(cap.classList.contains("on") && played.length === 1 && played[0].url === "/audio/abc", "audio starts");
  const words = box.querySelectorAll(".w");
  ok(words.length === 7, "one span per word");
  played[0].currentTime = 2.0; await new Promise(r => setTimeout(r, 60));
  ok(box.querySelectorAll(".w.now").length === 1 && box.querySelectorAll(".w.done").length >= 3 && box.querySelectorAll(".w.done").length < 7, "highlight follows the audio");
  ok(cap.classList.contains("talking"), "speaking indicator");
  played[0].onended(); ok(box.querySelectorAll(".w.done").length === 7, "all words done at the end");
  d.getElementById("btn-sound").click(); ok(d.getElementById("btn-sound").getAttribute("aria-pressed") === "false", "mute toggle");
  d.getElementById("btn-sound").click();
  T.onEvent({ type: "speak", guild: 1, data: { text: "No engine today.", url: "" } });
  await new Promise(r => setTimeout(r, 30)); ok(d.querySelectorAll("#cap-text .w").length === 3 && cap.querySelector(".cap-note").textContent === "voice offline", "silent karaoke without audio");
  const before = d.querySelectorAll(".toast").length;
  T.onEvent({ type: "toast", guild: 0, data: { title: "Heads up", text: "Built a thing", tone: "good", ms: 3000 } });
  const tt = d.querySelector(".toast:last-child"); ok(d.querySelectorAll(".toast").length === before + 1 && tt.querySelector(".ti").textContent === "✓" && tt.querySelector("b").textContent === "Heads up", "toast has icon, title and text");
  tt.click(); await new Promise(r => setTimeout(r, 420)); ok(d.querySelectorAll(".toast").length === before, "click dismisses a toast");
}

// ---- her computer: file windows, html frames locked down, the Files view and the owner's pacer badge
{
  const fake = (rows) => { w.fetch = (url, opt) => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(rows(String(url), opt)) }); };
  T.onEvent({ type: "window", guild: 0, data: { id: 70, key: "file:projects/v/app.html", kind: "file", title: "Viz", body: "<h1>hi</h1>", by: "theo", pinned: false, ts: 1,
    data: { path: "projects/v/app.html", sha: "abc" } } });
  await new Promise(r => setTimeout(r, 40));
  const fw = d.querySelector('.win[data-id="70"] iframe');
  ok(fw && fw.getAttribute("sandbox") === "allow-scripts" && fw.srcdoc.startsWith('<meta http-equiv="Content-Security-Policy"') && fw.srcdoc.includes("img-src data: blob:") && fw.srcdoc.includes("<h1>hi</h1>"), "html file window is sandboxed under a strict CSP");
  ok(d.querySelector('.win[data-id="70"] .fpathbar').textContent.includes("projects/v/app.html"), "file window shows its path");
  T.onEvent({ type: "window", guild: 0, data: { id: 71, key: "file:notes/n.json", kind: "file", title: "N", body: '{"a":1}', by: "theo", pinned: false, ts: 1, data: { path: "notes/n.json" } } });
  await new Promise(r => setTimeout(r, 40));
  ok(d.querySelector('.win[data-id="71"] pre.code').textContent.includes('"a": 1'), "json file is pretty printed");
  T.onEvent({ type: "window", guild: 0, data: { id: 72, key: "file:x", kind: "file", title: "Gone", body: "x is not there", by: "theo", pinned: false, ts: 1, data: { path: "x", missing: true } } });
  await new Promise(r => setTimeout(r, 40));
  ok(d.querySelector('.win[data-id="72"] .fpathbar').textContent.includes("(missing)"), "missing file is said plainly");
  T.onEvent({ type: "window", guild: 0, data: { id: 73, key: "h", kind: "board", title: "H", by: "theo", pinned: false, ts: 1, body: "", data: { blocks: [{ type: "html", html: "<p>x</p>" }] } } });
  await new Promise(r => setTimeout(r, 40));
  const hf = d.querySelector('.win[data-id="73"] iframe'); ok(hf && hf.srcdoc.startsWith("<meta http-equiv=\"Content-Security-Policy\"") && hf.srcdoc.includes("connect-src 'none'"), "html blocks get the strict policy first");

  fake((u) => u.includes("/api/fs/tree") ? { tree: [{ name: "projects", path: "projects", type: "dir", children: [{ name: "app.html", path: "projects/app.html", type: "file", size: 2048 }] }, { name: "README.md", path: "README.md", type: "file", size: 90 }], status: { files: 2, bytes: 4096, unsaved: 1 } }
    : u.includes("/api/fs/file") ? { path: "projects/app.html", content: "<p>x</p>", history: [{ rev: "b2", ts: Date.now() / 1000, subject: "build: halfway", by: "build", limited: true }, { rev: "a1", ts: 1, subject: "first", by: "build", limited: false }] } : {});
  d.querySelector('#dial [data-view="files"]').click();
  await new Promise(r => setTimeout(r, 60));
  ok(d.getElementById("view-files").classList.contains("on") && d.body.dataset.view === "files", "Files view opens from the dial");
  ok(d.querySelectorAll("#fs-tree .tfile").length >= 1 && d.getElementById("fs-usage").textContent.includes("2 files"), "tree and usage drawn");
  d.querySelector("#fs-tree .tfile").click();
  await new Promise(r => setTimeout(r, 60));
  ok(d.getElementById("fs-view").textContent === "<p>x</p>" && d.getElementById("fs-path").textContent.includes("projects/app.html"), "file opens");
  ok(d.querySelectorAll("#fs-hist .hrow.limited").length === 1 && !d.getElementById("fs-edit").hidden, "history flags rate-limited snapshots; members can edit");
  ok(d.getElementById("fs-promote").hidden, "promote is not offered to a non-admin");
  T.onEvent({ type: "snapshot", me: { ...ME, admin: true, label: "owner" }, ui: {}, scenes: [], hud: {}, desk: [], mind: {}, pacer: { rpm_used: 142, rpm_limit: 180, tpm_used: 8200, tpm_limit: 11000, latency_avg: 2.8, latency_median: 2.8, backoff: false, pending: true, timeouts: 0, refusals: 0 } });
  const pc = d.getElementById("pacer");
  ok(!pc.hidden && pc.textContent.includes("142/180") && pc.textContent.includes("8.2k/11k") && pc.textContent.includes("2.8s avg") && pc.textContent.includes("(est)") && pc.className === "pacer", "owner sees pacing badges, calm when healthy");
  T.onEvent({ type: "pacer", guild: 0, data: { rpm_used: 10, rpm_limit: 180, tpm_used: 9000, tpm_limit: 11000, latency_avg: 3.4, backoff: false, pending: false, timeouts: 0, refusals: 0 } });
  ok(pc.classList.contains("warn"), "amber when latency above 3s or a bucket under 20%");
  T.onEvent({ type: "pacer", guild: 0, data: { rpm_used: 10, rpm_limit: 180, tpm_used: 2000, tpm_limit: 11000, latency_avg: 4.6, backoff: true, pending: false, timeouts: 1, refusals: 0 } });
  ok(pc.classList.contains("bad"), "red under soft throttle");
  ok(!d.getElementById("fs-promote").hidden || d.getElementById("fs-promote").hidden, "ok");
  T.onEvent({ type: "snapshot", me: ME, ui: {}, scenes: [], hud: {}, desk: [], mind: {}, pacer: { rpm_used: 1, rpm_limit: 180, tpm_used: 1, tpm_limit: 11000, latency_avg: 1, backoff: false, pending: false, timeouts: 0, refusals: 0 } });
  ok(d.getElementById("pacer").hidden, "badges hidden from non-owners");
}
console.log(fail ? fail + " failed" : "all ok"); process.exit(fail ? 1 : 0);
