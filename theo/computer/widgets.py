"""Widgets: small self-contained HTML apps that live in ``widgets/<name>/`` on Theo's PC and show on the HUD.

A few are shipped ready-made (clock, countdown, stopwatch, timer); she can edit those or save her own with
``widget_save``. They run sandboxed (scripts only, no network) and read their settings from ``THEO.params``.
"""
from __future__ import annotations

import asyncio
import json
import re

from theo.access import Level
from theo.computer.workspace import Workspace, WorkspaceError
from theo.llm.tools import ToolContext, ToolRegistry

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$")
ALIASES = {"worldclock": "clock", "world_clock": "clock", "world": "clock", "time": "clock", "clocks": "clock", "digital_clock": "clock",
           "analog_clock": "clock", "countdown_timer": "countdown", "timer": "timer", "stopwatch": "stopwatch", "count_down": "countdown"}
MAX_HTML = 36000

_BASE = ("<style>*{box-sizing:border-box}html,body{margin:0;height:100%;background:transparent;color:#e6edf7;"
         "font:15px ui-monospace,'SF Mono',Menlo,Consolas,monospace}"
         "button{font:inherit;color:inherit;background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.18);border-radius:8px;padding:6px 14px;cursor:pointer}"
         "button:hover{border-color:#5b9dff}</style>")

BUILTIN: dict[str, tuple[str, str]] = {
    "clock": ("Clocks for one or more time zones. params: zones [{label, tz}], hour12 (bool).", """<div id=w style="display:grid;gap:14px;padding:18px;place-items:center;height:100%"></div>
<script>
const P=(window.THEO&&THEO.params)||{};const zones=(P.zones&&P.zones.length?P.zones:[{label:"Local",tz:undefined}]).slice(0,6);
const w=document.getElementById("w");const rows=zones.map(z=>{const d=document.createElement("div");d.style.cssText="text-align:center";
d.innerHTML='<div style="letter-spacing:.3em;font-size:11px;opacity:.6;text-transform:uppercase"></div><div style="font-size:'+(zones.length>2?34:52)+'px;font-weight:600;letter-spacing:.06em;text-shadow:0 0 18px rgba(91,157,255,.6)"></div><div style="font-size:12px;opacity:.55"></div>';
d.children[0].textContent=z.label||z.tz||"Local";w.append(d);return d;});
function tick(){const now=new Date();zones.forEach((z,i)=>{try{const o={timeZone:z.tz,hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:!!P.hour12};
rows[i].children[1].textContent=now.toLocaleTimeString([],o);rows[i].children[2].textContent=now.toLocaleDateString([],{timeZone:z.tz,weekday:"long",month:"short",day:"numeric"});}catch(e){rows[i].children[1].textContent="bad zone"}});}
tick();setInterval(tick,1000);</script>"""),
    "countdown": ("Counts down to a moment. params: target (ISO date-time), label.", """<div style="display:grid;place-items:center;height:100%;text-align:center;gap:6px"><div id=l style="letter-spacing:.3em;font-size:11px;opacity:.6;text-transform:uppercase"></div><div id=t style="font-size:40px;font-weight:600;text-shadow:0 0 18px rgba(91,157,255,.6)"></div></div>
<script>
const P=(window.THEO&&THEO.params)||{};document.getElementById("l").textContent=P.label||"Countdown";const end=Date.parse(P.target||"");
function tick(){let s=Math.floor((end-Date.now())/1000);const t=document.getElementById("t");if(isNaN(end)){t.textContent="set a target";return}
if(s<=0){t.textContent="now!";return}const d=Math.floor(s/86400);s%=86400;const h=Math.floor(s/3600);s%=3600;const m=Math.floor(s/60);s%=60;
t.textContent=(d?d+"d ":"")+[h,m,s].map(n=>String(n).padStart(2,"0")).join(":")}tick();setInterval(tick,500);</script>"""),
    "stopwatch": ("A stopwatch with start/stop, lap and reset.", """<div style="display:grid;place-items:center;height:100%;gap:12px;align-content:center"><div id=t style="font-size:44px;font-weight:600;text-shadow:0 0 18px rgba(91,157,255,.6)">00:00.0</div>
<div><button id=go>Start</button> <button id=lap>Lap</button> <button id=rs>Reset</button></div><div id=laps style="font-size:12px;opacity:.7;max-height:60px;overflow:auto"></div></div>
<script>
let t0=0,acc=0,run=false;const T=document.getElementById("t");const f=ms=>{const s=ms/1000;return String(Math.floor(s/60)).padStart(2,"0")+":"+(s%60).toFixed(1).padStart(4,"0")};
const cur=()=>acc+(run?Date.now()-t0:0);setInterval(()=>{T.textContent=f(cur())},100);
go.onclick=()=>{if(run){acc+=Date.now()-t0;run=false;go.textContent="Start"}else{t0=Date.now();run=true;go.textContent="Stop"}};
lap.onclick=()=>{const d=document.createElement("div");d.textContent=f(cur());laps.prepend(d)};rs.onclick=()=>{run=false;acc=0;go.textContent="Start";laps.replaceChildren()};</script>"""),
    "timer": ("A countdown timer that starts when shown. params: minutes (number), label.", """<div style="display:grid;place-items:center;height:100%;text-align:center;gap:6px;align-content:center"><div id=l style="letter-spacing:.3em;font-size:11px;opacity:.6;text-transform:uppercase"></div><div id=t style="font-size:48px;font-weight:600;text-shadow:0 0 18px rgba(91,157,255,.6)"></div><button id=b>Pause</button></div>
<script>
const P=(window.THEO&&THEO.params)||{};l.textContent=P.label||"Timer";let left=Math.max(1,Math.round((+P.minutes||5)*60)),paused=false;
const show=()=>{t.textContent=left>0?String(Math.floor(left/60)).padStart(2,"0")+":"+String(left%60).padStart(2,"0"):"time!"};show();
setInterval(()=>{if(!paused&&left>0){left--;show()}},1000);b.onclick=()=>{paused=!paused;b.textContent=paused?"Resume":"Pause"};</script>"""),
}

README = ("# widgets\n\nEach folder is a widget: `widget.html` (one self-contained page: plain HTML, CSS and JavaScript; no network) "
          "and `widget.json` (a one-line description). Show one on the screen with widget_show. Settings arrive as `THEO.params`.\n")


def ensure_builtins(ws: Workspace) -> None:
    for name, (desc, html) in BUILTIN.items():
        try:
            ws.read(f"widgets/{name}/widget.html")
        except WorkspaceError:
            ws.write(f"widgets/{name}/widget.html", html)
            ws.write(f"widgets/{name}/widget.json", json.dumps({"description": desc, "builtin": True}))
    try:
        ws.read("widgets/README.md")
    except WorkspaceError:
        ws.write("widgets/README.md", README)


def resolve(name: str) -> str:
    n = re.sub(r"[^a-z0-9_-]+", "_", str(name or "").strip().lower()).strip("_")
    return ALIASES.get(n, n)


def _tree_names(ws: Workspace) -> list[str]:
    try:
        rows = ws.tree("widgets", 1)
    except WorkspaceError:
        return []
    return sorted(r["path"].rsplit("/", 1)[-1] for r in rows if r["type"] == "dir")


def page(html: str, name: str, params: dict) -> str:
    boot = json.dumps({"name": name, "params": params}).replace("</", "<\\/")
    return f"{_BASE}<script>window.THEO={boot}</script>{html}"


def show(hud, ws: Workspace, name: str, params: dict, *, title: str = "", key: str = "", size: str = "", slot: str = "", frame: str = "") -> str:
    name = resolve(name)
    if not NAME.match(name):
        return "Widget names are lowercase letters, digits, - and _."
    ensure_builtins(ws)
    try:
        html = ws.read(f"widgets/{name}/widget.html", limit=MAX_HTML)
    except WorkspaceError:
        return f"There's no widget called {name}. You have: " + ", ".join(_tree_names(ws)) + "."
    hud.window("html", title or name.replace("_", " ").replace("-", " ").title(), page(html, name, params), key=key or f"widget:{name}",
               size=size or "m", slot=slot, frame=frame or "minimal")
    return f"The {name} widget is on the screen." + (" (same window updated)" if not key else "")


def register(registry: ToolRegistry) -> None:
    def fn(name, desc, props, req):
        return {"type": "function", "function": {"name": name, "description": desc, "parameters": {"type": "object", "properties": props, "required": req}}}

    S = {"type": "string"}

    async def _go(ctx: ToolContext, f, *a, **kw):
        ws = getattr(ctx.bot, "workspace", None) if ctx.bot is not None else None
        hud = getattr(ctx.bot, "hud", None) if ctx.bot is not None else None
        if ws is None:
            return "Your computer isn't switched on right now."
        if hud is None:
            return "The screen is not running."
        try:
            return await asyncio.to_thread(f, hud, ws, *a, **kw)
        except WorkspaceError as exc:
            return str(exc)

    @registry.register(fn("widget_list", "List the widgets on your PC (ready-made ones like clock, countdown, stopwatch, timer, plus your own).", {}, []), min_level=Level.MEMBER)
    async def widget_list(ctx: ToolContext, args: dict) -> str:
        def go(hud, ws):
            ensure_builtins(ws)
            out = []
            for n in _tree_names(ws):
                try:
                    d = json.loads(ws.read(f"widgets/{n}/widget.json")).get("description", "")
                except (WorkspaceError, ValueError):
                    d = ""
                out.append(f"{n}: {d}")
            return "\n".join(out) or "No widgets yet."
        return await _go(ctx, go)

    @registry.register(fn("widget_show", "Show a widget on the screen. ALWAYS prefer this for clocks, timers and countdowns instead of building one by hand. "
                          "Showing the same widget again updates its window instead of opening another. Example: widget_show(name='clock', params={zones:[{label:'Colombo',tz:'Asia/Colombo'}]}).",
                          {"name": S, "params": {"type": "object", "description": "settings for that widget"}, "title": S,
                           "key": {"type": "string", "description": "only if you want two copies of the same widget at once"},
                           "size": {"type": "string", "enum": ["s", "m", "l", "xl"]}, "slot": S}, ["name"]), min_level=Level.MEMBER)
    async def widget_show(ctx: ToolContext, args: dict) -> str:
        from theo.llm.hud_tools import _json
        params = _json(args.get("params"), {})
        return await _go(ctx, lambda hud, ws: show(hud, ws, str(args.get("name") or ""), params if isinstance(params, dict) else {},
                         title=str(args.get("title") or ""), key=str(args.get("key") or "")[:40], size=str(args.get("size") or ""),
                         slot=str(args.get("slot") or "")))

    @registry.register(fn("widget_save", "Create or change one of your own widgets: one self-contained HTML page (HTML, CSS and JavaScript, no network, no libraries). "
                          "It is kept on your PC and shown right away. Read settings from THEO.params.",
                          {"name": S, "html": S, "description": S, "show": {"type": "boolean"}, "params": {"type": "object"}}, ["name", "html"]), min_level=Level.MEMBER)
    async def widget_save(ctx: ToolContext, args: dict) -> str:
        from theo.llm.hud_tools import _json
        name = resolve(str(args.get("name") or ""))
        html = str(args.get("html") or "")
        if not NAME.match(name):
            return "Widget names are lowercase letters, digits, - and _."
        if len(html) > MAX_HTML:
            return f"That widget is too big ({len(html)} characters; the limit is {MAX_HTML}). Make it smaller."

        def go(hud, ws):
            ensure_builtins(ws)
            ws.write(f"widgets/{name}/widget.html", html)
            ws.write(f"widgets/{name}/widget.json", json.dumps({"description": str(args.get("description") or "")[:160]}))
            if args.get("show", True):
                p = _json(args.get("params"), {})
                return "Saved, and it's on the screen. " + show(hud, ws, name, p if isinstance(p, dict) else {})
            return f"Saved widgets/{name}/."
        return await _go(ctx, go)
