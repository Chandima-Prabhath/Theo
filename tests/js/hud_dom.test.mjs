// Loads the real hud.html in jsdom with a fake WebSocket and drives it with server events.
import { createRequire } from "module";
import fs from "fs";
const require = createRequire(process.env.JSDOM_DIR + "/");
const { JSDOM } = require("jsdom");
const html = fs.readFileSync(process.argv[2], "utf8");
const sent = [];
const dom = new JSDOM(html, { url: "http://127.0.0.1:8765/?token=abc", runScripts: "dangerously", pretendToBeVisual: true,
  beforeParse(w) {
    w.matchMedia = (q) => ({ matches: false, addEventListener() {}, removeEventListener() {} });
    w.WebSocket = class { constructor() { this.readyState = 1; setTimeout(() => this.onopen && this.onopen(), 0); } send(m) { sent.push(JSON.parse(m)); } };
    w.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, { get: () => () => ({ addColorStop() {} }), set: () => true });
  } });
const w = dom.window, d = w.document, T = w.__theo;
let fail = 0; const ok = (c, m) => { if (!c) { fail++; console.log("FAIL", m); } };
await new Promise(r => setTimeout(r, 20));
ok(d.body.dataset.link === "up", "link comes up");
ok(d.getElementById("notice").className.indexOf("on") < 0, "no notice with token");

T.onEvent({ type: "snapshot", hud: { active: true, channel: "General", state: "listening", members: [{ id: 1, name: "Sam" }], transcript: [{ who: "Sam", text: "hi", role: "user" }], stats: {} },
  desk: [{ id: 1, kind: "text", title: "<img src=x onerror=alert(1)>", body: "<b>not bold</b>", data: null, by: "theo", pinned: false },
         { id: 2, kind: "chart", title: "Chart", body: "", data: [{ label: "a", value: 3, unit: "" }, { label: "b", value: 6, unit: "%" }] }],
  mind: { mood: "curious", vitals: { energy: .7 }, goals: [{ text: "learn about tides" }], interests: [{ topic: "octopuses" }], activity: "reading about tides", feed: [{ kind: "read", text: "Read a page", ts: Date.now() / 1000 }] } });
ok(d.querySelectorAll(".win").length === 2, "two windows");
ok(d.querySelector(".win .ttl").textContent.includes("<img"), "title kept as text");
ok(!d.querySelector(".win img") && d.querySelector(".win .pre").textContent === "<b>not bold</b>", "no html injection");
ok(d.querySelectorAll(".bar-row").length === 2, "chart bars");
ok(d.getElementById("where").textContent === "General" && d.querySelectorAll("#roster li").length === 1, "call state");
ok(d.getElementById("mood").firstChild.textContent === "curious" && d.querySelectorAll("#goals li").length === 1 && d.querySelectorAll(".chip").length === 1, "mind panel");
ok(d.getElementById("activity").textContent.includes("reading about tides"), "activity ticker");
ok(d.getElementById("empty").classList.contains("off"), "empty state hidden");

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
ok(app.getAttribute("sandbox") === "allow-scripts", "playground is sandboxed without same-origin");
ok(app.srcdoc.includes("<h1>hi</h1>"), "playground source");
T.onEvent({ type: "window", data: { id: 5, kind: "frame", title: "f", body: "", data: { url: "javascript:alert(1)" }, by: "theo" } });
ok(!d.querySelector('.win[data-id="5"] iframe'), "bad frame url refused");

T.onEvent({ type: "window", data: { id: 1, kind: "text", title: "Updated", body: "new", by: "theo", pinned: true } });
ok(d.querySelectorAll(".win").length === 5 && d.querySelector('.win[data-id="1"] .ttl').textContent === "Updated", "update in place");
d.querySelector('.win[data-id="2"] header button:last-child').click();
ok(sent.at(-1).type === "close" && sent.at(-1).id === 2 && !d.querySelector('.win[data-id="2"]'), "close button");
T.onEvent({ type: "window_close", data: { id: 3 } }); ok(!d.querySelector('.win[data-id="3"]'), "server close");

T.onEvent({ type: "line", data: { who: "Theo", text: "Hello there", role: "theo", to_theo: true } });
ok(d.getElementById("caption").textContent === "Hello there" && d.getElementById("caption").classList.contains("on"), "caption");
T.onEvent({ type: "life", data: { kind: "think", text: "Wondering", ts: Date.now() / 1000 } });
ok(d.querySelector("#life .event").textContent.includes("Wondering"), "life event");

const inp = d.getElementById("say"); inp.value = "hello theo"; d.getElementById("composer").dispatchEvent(new w.Event("submit", { cancelable: true }));
ok(sent.at(-1).type === "say" && sent.at(-1).text === "hello theo" && inp.value === "", "say");
inp.value = "/open example.org/x"; d.getElementById("composer").dispatchEvent(new w.Event("submit", { cancelable: true }));
ok(sent.at(-1).type === "open" && sent.at(-1).url === "https://example.org/x", "/open");
T.tidy(); ok(true, "tidy runs");
T.onEvent({ type: "snapshot", hud: {}, desk: [], mind: {} }); ok(d.querySelectorAll(".win").length === 0 && !d.getElementById("empty").classList.contains("off"), "snapshot reconciles desk");
console.log(fail ? fail + " failed" : "all ok"); process.exit(fail ? 1 : 0);
