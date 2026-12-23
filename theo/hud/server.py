"""The HUD web server: login by one-time passport, then a live page.

  GET  /login?p=<passport>   interstitial page that names who the link is for (does not spend it)
  POST /login                spends the passport, sets the session cookie, redirects to /
  POST /logout               ends the session
  GET  /                     the HUD (only with a session; otherwise a "get a link" page)
  GET  /static/<file>        the page's own css/js (public; contains no secrets)
  GET  /ws                   live events (websocket) for the session's Discord user
  GET  /api/state            current snapshot (session required)

See theo/hud/auth.py for the passport design. Everything the page sends back is a small
JSON command; each one runs as the logged-in Discord user, at that user's access level:

  {"type": "close", "id": N}  {"type": "pin", "id": N, "pinned": bool}      (members and up)
  {"type": "say", "text": "..."}  {"type": "open", "url": "..."}            (members and up)
  {"type": "admin", "action": "..."}                                         (admins only)

The HUD shows live conversation, so it is off unless HUD_ENABLED=true, binds to localhost
unless you change HUD_HOST (put it behind HTTPS if you do), and refuses cross-origin
websockets and form posts.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import time
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import WSMsgType, web

from theo.hud.auth import HudAuth, Principal, Session
from theo.computer.workspace import WorkspaceError
from theo.hud.bus import HudBus

log = logging.getLogger("theo.hud")
STATIC = Path(__file__).with_name("static")
PAGE = STATIC / "hud.html"


def _page() -> str:
    """hud.html with ?v=<mtime> on its assets, so a proxy or browser never pairs a new page with an old script."""
    html = PAGE.read_text("utf-8")
    for name in ("hud.css", "blocks.js", "hud.js"):
        try:
            v = int((STATIC / name).stat().st_mtime)
        except OSError:
            v = 0
        html = html.replace(f'/static/{name}"', f'/static/{name}?v={v}"')
    return html
PUBLIC_FILES = {"hud.css", "hud.js", "blocks.js"}
COOKIE = "theo_hud"
# The desk shows web pages and small apps in sandboxed frames and pictures from the web, so frames
# and images may come from https. Scripts and network calls stay locked to this page: a playground app
# (an opaque-origin srcdoc frame) cannot call out and cannot reach the session cookie (HttpOnly anyway).
CSP = ("default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
       "connect-src 'self' ws: wss:; img-src 'self' https: data: blob:; frame-src https: http: data: blob:; "
       "base-uri 'none'; form-action 'none'; object-src 'none'; frame-ancestors 'self'")
LOGIN_CSP = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
MAX_CLIENT_MSG = 4096
SAY_EVERY_S = 0.6
MEMBER_LEVEL = 2  # theo.access.Level.MEMBER
ADMIN_ACTIONS = ("life_pause", "life_resume", "life_now", "clear_desk", "reset_chat", "reload_tts", "revoke_all", "promote")

_TASKS: set = set()


def _spawn(coro, name: str) -> None:
    """Run a coroutine in the background and keep a reference so it is not garbage collected."""
    t = asyncio.create_task(coro, name=name)
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)


def origin_ok(request: web.Request) -> bool:
    origin = request.headers.get("Origin")
    if not origin:  # non-browser clients, or same-origin GETs
        return True
    return urlparse(origin).netloc == request.host


def _shell(title: str, body: str, status: int = 200) -> web.Response:
    page = (
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)}</title><style>"
        "body{margin:0;min-height:100vh;display:grid;place-items:center;background:#070b14;color:#dbe7ff;"
        "font:16px/1.5 system-ui,sans-serif}main{max-width:26rem;padding:2rem;text-align:center}"
        "h1{font-weight:600;font-size:1.3rem;margin:.2rem 0 .8rem}p{color:#8fa3c7}"
        "button{margin-top:1rem;padding:.8rem 1.6rem;border:0;border-radius:999px;background:#5ee6ff;color:#04121a;"
        "font-weight:600;font-size:1rem;cursor:pointer}code{background:#101a30;padding:.1rem .4rem;border-radius:6px}"
        f"</style><main>{body}</main>")
    # same-origin (not no-referrer): with no-referrer browsers send "Origin: null" on the form post, which we must refuse
    return web.Response(text=page, status=status, content_type="text/html",
                        headers={**HEADERS, "Referrer-Policy": "same-origin", "Content-Security-Policy": LOGIN_CSP})


def locked_page(message: str = "") -> web.Response:
    return _shell("Theo HUD", "<h1>Theo's screen is private</h1><p>Run <code>/hud link</code> in Discord to get "
                  "a one-time link that opens it as you.</p>" + (f"<p>{html.escape(message)}</p>" if message else ""), 401)


def session_of(request: web.Request, auth: HudAuth, *, touch: bool = True) -> Session | None:
    s = auth.session(request.cookies.get(COOKIE), touch=touch)
    if s is None:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.lower().startswith("bearer "):
            s = auth.legacy_session(auth_header[7:].strip())
    return s


def _fs_error(bus: HudBus, text: str) -> None:
    bus.toast(text[:200], "warn", "Files", 5000)


async def _fs_command(bus: HudBus, cmd: dict, who: Principal | None) -> None:
    """Small file actions from the page: write, delete, move, open a file as a window. Results arrive as events."""
    ws, action, path = bus.workspace, cmd.get("action"), cmd.get("path")
    if not isinstance(path, str):
        return
    by = who.name if who else "someone"
    try:
        if action == "write" and isinstance(cmd.get("content"), str):
            await asyncio.to_thread(ws.write, path, cmd["content"])
            await asyncio.to_thread(ws.snapshot, f"edited {path.strip('/')[:50]}", {"by": by, "via": "hud"})
        elif action == "delete":
            await asyncio.to_thread(ws.delete, path, bool(cmd.get("recursive")))
            await asyncio.to_thread(ws.snapshot, f"deleted {path.strip('/')[:50]}", {"by": by, "via": "hud"})
        elif action == "move" and isinstance(cmd.get("to"), str):
            await asyncio.to_thread(ws.move, path, cmd["to"])
            await asyncio.to_thread(ws.snapshot, f"moved {path.strip('/')[:40]}", {"by": by, "via": "hud"})
        elif action == "open":
            bus.file_window(path, by="you")
    except WorkspaceError as exc:
        _fs_error(bus, str(exc))


async def _promote(bus: HudBus, cmd: dict, who: Principal) -> None:
    """Owner-only: copy something from projects/ to public/. With dry_run it only reports what would change."""
    ws, path = bus.workspace, cmd.get("path")
    if ws is None or not isinstance(path, str):
        return
    try:
        if cmd.get("dry_run"):
            plan = await asyncio.to_thread(ws.promote_plan, path)
            bus._emit(0, "promote_plan", plan, admin_only=True)
        else:
            done = await asyncio.to_thread(ws.promote, path, who.name)
            bus.toast(f"Published {done['source']} as /pub/{done['dest'][7:]}", "good", "Promoted", 6000)
    except WorkspaceError as exc:
        _fs_error(bus, str(exc))


async def handle_command(bus: HudBus, cmd: dict, who: Principal | None = None) -> None:
    """Act on one small command from the page, as ``who`` (see the module docstring)."""
    kind = cmd.get("type")
    wid = cmd.get("id")
    level = who.level if who else 0
    if kind in ("close", "pin", "say", "open", "scene") and level < MEMBER_LEVEL:
        return  # view-only sessions may watch, not act
    if kind == "close" and isinstance(wid, int):
        bus.close_window(wid)
    elif kind == "pin" and isinstance(wid, int):
        bus.pin_window(wid, bool(cmd.get("pinned")))
    elif kind == "say" and isinstance(cmd.get("text"), str) and bus.on_say:
        _spawn(bus.on_say(cmd["text"], who), "theo-hud-say")
    elif kind == "open" and isinstance(cmd.get("url"), str) and bus.on_open:
        _spawn(bus.on_open(cmd["url"], who), "theo-hud-open")
    elif kind == "scene" and cmd.get("action") in ("save", "load") and isinstance(cmd.get("name"), str) and cmd["name"].strip():
        name = cmd["name"].strip()[:30]
        bus.scene_save(name) if cmd["action"] == "save" else bus.scene_load(name)
    elif kind == "fs" and level >= MEMBER_LEVEL and bus.workspace is not None:
        await _fs_command(bus, cmd, who)
    elif kind == "admin" and who and who.is_admin and cmd.get("action") == "promote":
        await _promote(bus, cmd, who)
    elif kind == "admin" and who and who.is_admin and cmd.get("action") in ADMIN_ACTIONS and bus.on_admin:
        _spawn(bus.on_admin(cmd["action"], who), "theo-hud-admin")


def build_app(bus: HudBus, auth: HudAuth) -> web.Application:
    app = web.Application()

    async def index(request: web.Request) -> web.Response:
        if session_of(request, auth) is None:
            return locked_page()
        return web.Response(text=_page(), content_type="text/html",
                            headers={**HEADERS, "Content-Security-Policy": CSP})

    async def static(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        if name not in PUBLIC_FILES or not (STATIC / name).exists():
            return web.Response(status=404)
        ctype = "text/css" if name.endswith(".css") else "application/javascript"
        return web.Response(body=(STATIC / name).read_bytes(), content_type=ctype, charset="utf-8",
                            headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})

    async def login_page(request: web.Request) -> web.Response:
        passport = request.query.get("p", "")
        who = auth.peek(passport)
        if who is None:
            return locked_page("That link has already been used or has expired.")
        body = (f"<h1>Open Theo's screen as {html.escape(who.name)}?</h1>"
                f"<p>Access level: {html.escape(who.level_label)}. This link works once.</p>"
                f"<form method=post action=/login><input type=hidden name=p value='{html.escape(passport, quote=True)}'>"
                "<button>Enter</button></form>")
        return _shell("Theo HUD login", body)

    async def login_post(request: web.Request) -> web.Response:
        if not origin_ok(request):
            return web.Response(status=403, text="bad origin")
        ip = request.remote or "?"
        if auth.too_many_attempts(ip):
            return web.Response(status=429, text="slow down")
        form = await request.post()
        got = auth.redeem(str(form.get("p", "")))
        if got is None:
            return locked_page("That link has already been used or has expired.")
        sid, who = got
        log.info("HUD login: %s (%s)", who.name, who.level_label)
        resp = web.HTTPSeeOther("/")
        secure = request.secure or request.headers.get("X-Forwarded-Proto", "") == "https"
        resp.set_cookie(COOKIE, sid, httponly=True, samesite="Strict", secure=secure, path="/", max_age=int(auth.max_age))
        raise resp

    async def logout(request: web.Request) -> web.Response:
        if not origin_ok(request):
            return web.Response(status=403, text="bad origin")
        auth.end(request.cookies.get(COOKIE))
        resp = web.Response(status=204)
        resp.del_cookie(COOKIE, path="/")
        return resp

    def scope(request: web.Request, s: Session) -> int | None:
        """A logged-in user only sees the server their link was made in."""
        if s.principal.guild_id:
            return s.principal.guild_id
        guild = request.query.get("guild")
        return int(guild) if guild and guild.isdigit() else None

    def me(s: Session) -> dict:
        p = s.principal
        return {"name": p.name, "level": p.level, "label": p.level_label, "admin": p.is_admin, "id": str(p.user_id)}

    async def state(request: web.Request) -> web.Response:
        s = session_of(request, auth)
        if s is None:
            return web.json_response({"error": "unauthorized"}, status=401)
        return web.json_response({**bus.snapshot(scope(request, s), admin=s.principal.is_admin), "me": me(s)})

    async def ws(request: web.Request) -> web.StreamResponse:
        s = session_of(request, auth)
        if s is None:
            return web.Response(status=401, text="unauthorized")
        if not origin_ok(request):
            return web.Response(status=403, text="bad origin")
        sock = web.WebSocketResponse(heartbeat=25)
        await sock.prepare(request)
        gid = scope(request, s)
        admin = s.principal.is_admin
        queue = bus.subscribe(gid, admin=admin)
        await sock.send_json({"type": "snapshot", **bus.snapshot(gid, admin=admin), "me": me(s)})
        sid = request.cookies.get(COOKIE)

        async def pump() -> None:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=30)
                except asyncio.TimeoutError:
                    if s.principal.user_id and auth.session(sid, touch=False) is None:  # revoked or expired
                        await sock.close(message=b"session ended")
                        return
                    continue
                await sock.send_str(json.dumps(event))

        task = asyncio.create_task(pump())
        last_say = 0.0
        try:
            async for msg in sock:
                if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
                if msg.type != WSMsgType.TEXT or len(msg.data) > MAX_CLIENT_MSG:
                    continue
                if s.principal.user_id and auth.session(sid) is None:
                    break
                try:
                    cmd = json.loads(msg.data)
                except ValueError:
                    continue
                if not isinstance(cmd, dict):
                    continue
                now = time.monotonic()
                if cmd.get("type") in ("say", "open", "admin"):
                    if now - last_say < SAY_EVERY_S:  # a runaway page must not flood the bot
                        continue
                    last_say = now
                await handle_command(bus, cmd, s.principal)
        finally:
            task.cancel()
            bus.unsubscribe(queue)
        return sock

    # ---- Theo's computer: read/write for MEMBER and up, scoped like everything else

    def fs_session(request: web.Request, *, write: bool = False):
        s = session_of(request, auth)
        if s is None:
            return None, web.json_response({"error": "unauthorized"}, status=401)
        if s.principal.level < MEMBER_LEVEL:
            return None, web.json_response({"error": "members only"}, status=403)
        if bus.workspace is None:
            return None, web.json_response({"error": "her computer is not switched on"}, status=503)
        if write and not origin_ok(request):
            return None, web.json_response({"error": "bad origin"}, status=403)
        return s, None

    def limited(meta: dict) -> bool:
        """Was this snapshot taken in an episode the rate limit cut short or slowed?"""
        return bool(meta.get("paused") or (meta.get("pacing") or {}).get("backoff") or (meta.get("pacing") or {}).get("timeouts"))

    def log_rows(rows: list[dict]) -> list[dict]:
        return [{"rev": r["rev"], "ts": r["ts"], "subject": r["subject"], "by": (r["meta"] or {}).get("by") or (r["meta"] or {}).get("urge", ""),
                 "limited": limited(r["meta"] or {})} for r in rows]

    async def fs_call(fn, *a):
        try:
            return await asyncio.to_thread(fn, *a), None
        except WorkspaceError as exc:
            return None, web.json_response({"error": str(exc)}, status=400)

    async def fs_tree(request: web.Request) -> web.Response:
        s, err = fs_session(request)
        if err:
            return err
        rows, err = await fs_call(lambda: bus.workspace.tree(request.query.get("path", ""), 4))
        return err or web.json_response({"tree": rows, "status": await asyncio.to_thread(bus.workspace.status)})

    async def fs_file(request: web.Request) -> web.Response:
        s, err = fs_session(request)
        if err:
            return err
        path, rev = request.query.get("path", ""), request.query.get("rev") or None
        text, err = await fs_call(lambda: bus.workspace.read(path, rev))
        if err:
            return err
        hist, _ = await fs_call(lambda: bus.workspace.log(12, path))
        return web.json_response({"path": path.strip("/"), "rev": rev, "content": text, "history": log_rows(hist or [])})

    async def fs_log(request: web.Request) -> web.Response:
        s, err = fs_session(request)
        if err:
            return err
        n = int(request.query["n"]) if request.query.get("n", "").isdigit() else 30
        rows, err = await fs_call(lambda: bus.workspace.log(n))
        return err or web.json_response({"log": log_rows(rows or [])})

    async def fs_diff(request: web.Request) -> web.Response:
        s, err = fs_session(request)
        if err:
            return err
        q = request.query
        text, err = await fs_call(lambda: bus.workspace.diff(q.get("a", "HEAD~1"), q.get("b", "HEAD"), q.get("path") or None))
        return err or web.json_response({"diff": text})

    async def fs_write(request: web.Request) -> web.Response:
        s, err = fs_session(request, write=True)
        if err:
            return err
        try:
            body = await request.json()
            path, content = body["path"], body["content"]
            assert isinstance(path, str) and isinstance(content, str)
        except Exception:  # noqa: BLE001 - any malformed body is a 400
            return web.json_response({"error": "send JSON {path, content}"}, status=400)
        _, err = await fs_call(bus.workspace.write, path, content)
        if err:
            return err
        await asyncio.to_thread(bus.workspace.snapshot, f"edited {path.strip('/')[:50]}", {"by": s.principal.name, "via": "hud"})
        return web.json_response({"ok": True})

    PUB_TYPES = {".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "text/javascript; charset=utf-8", ".json": "application/json", ".txt": "text/plain; charset=utf-8",
                 ".md": "text/plain; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
                 ".gif": "image/gif", ".wasm": "application/wasm"}
    PUB_CSP = ("sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
               "img-src data: blob:; connect-src 'none'; frame-src 'none'; base-uri 'none'; form-action 'none'")

    async def pub(request: web.Request) -> web.Response:
        """What the owner has published from her projects. Login-gated, and always served sandboxed: it is her code."""
        if session_of(request, auth, touch=False) is None:
            return web.Response(status=401, text="log in first")
        if bus.workspace is None:
            return web.Response(status=503, text="her computer is not switched on")
        rel = request.match_info["rel"] or "index.html"
        try:
            f = await asyncio.to_thread(bus.workspace.public_file, rel)
        except WorkspaceError:
            return web.Response(status=404, text="not published")
        ctype = PUB_TYPES.get(f.suffix.lower(), "text/plain; charset=utf-8")
        return web.Response(body=f.read_bytes(), headers={**HEADERS, "Content-Type": ctype, "Content-Security-Policy": PUB_CSP})

    async def audio(request: web.Request) -> web.Response:
        if session_of(request, auth, touch=False) is None:
            return web.Response(status=401, text="log in first")
        got = bus.clips.get(request.match_info["cid"])
        if got is None:
            return web.Response(status=404, text="gone")
        data, mime = got
        return web.Response(body=data, content_type=mime, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    async def healthz(request: web.Request) -> web.Response:
        return web.Response(text="ok")

    app.router.add_get("/", index)
    app.router.add_get("/static/{name}", static)
    app.router.add_get("/login", login_page)
    app.router.add_post("/login", login_post)
    app.router.add_post("/logout", logout)
    app.router.add_get("/api/state", state)
    app.router.add_get("/ws", ws)
    app.router.add_get("/audio/{cid}", audio)
    app.router.add_get("/api/fs/tree", fs_tree)
    app.router.add_get("/api/fs/file", fs_file)
    app.router.add_get("/api/fs/log", fs_log)
    app.router.add_get("/api/fs/diff", fs_diff)
    app.router.add_post("/api/fs/write", fs_write)
    app.router.add_get("/pub/{rel:.*}", pub)
    app.router.add_get("/healthz", healthz)
    return app


class HudServer:
    def __init__(self, bus: HudBus, host: str, port: int, auth: HudAuth) -> None:
        self.bus, self.host, self.port, self.auth = bus, host, port, auth
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        self._runner = web.AppRunner(build_app(self.bus, self.auth), access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, self.host, self.port).start()
        log.info("HUD listening on http://%s:%d", self.host, self.port)

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()
            self._runner = None
