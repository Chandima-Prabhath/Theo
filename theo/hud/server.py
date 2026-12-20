"""Tiny authenticated web server for the HUD page.

  GET /            the HUD page (no secrets in it)
  GET /ws?token=   live events (websocket); the page may also send a few small commands
  GET /api/state   current snapshot (token required)

The HUD shows live conversation, so: it is off unless HUD_ENABLED=true, binds to
localhost unless you change HUD_HOST, needs the token for data, and refuses
websocket connections from other web origins.

What the page may send back (everything else is ignored):
  {"type": "close", "id": N}        close a desk window
  {"type": "pin", "id": N, "pinned": bool}
  {"type": "say", "text": "..."}    type to Theo (handled by the bot, at a capped access level)
  {"type": "open", "url": "..."}    open a web page on the desk
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import WSMsgType, web

from theo.hud.bus import HudBus

log = logging.getLogger("theo.hud")
PAGE = Path(__file__).with_name("static") / "hud.html"
# The desk shows web pages and small apps in sandboxed frames and pictures from the web, so frames
# and images may come from https. Scripts and network calls stay locked to this page: a playground app
# (an opaque-origin srcdoc frame) cannot call out, and cannot reach the token.
CSP = ("default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
       "connect-src 'self' ws: wss:; img-src 'self' https: data: blob:; frame-src https: http: data: blob:; "
       "base-uri 'none'; form-action 'none'; object-src 'none'")
MAX_CLIENT_MSG = 4096
SAY_EVERY_S = 0.6


def authorized(request: web.Request, token: str) -> bool:
    given = request.query.get("token", "")
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        given = auth[7:].strip()
    return bool(token) and hmac.compare_digest(given.encode(), token.encode())


def origin_ok(request: web.Request) -> bool:
    origin = request.headers.get("Origin")
    if not origin:  # non-browser clients
        return True
    return urlparse(origin).netloc == request.host


_TASKS: set = set()


def _spawn(coro, name: str) -> None:
    """Run a coroutine in the background and keep a reference so it is not garbage collected."""
    t = asyncio.create_task(coro, name=name)
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)


async def handle_command(bus: HudBus, cmd: dict) -> None:
    """Act on one small command from the page (see the module docstring)."""
    kind = cmd.get("type")
    wid = cmd.get("id")
    if kind == "close" and isinstance(wid, int):
        bus.close_window(wid)
    elif kind == "pin" and isinstance(wid, int):
        bus.pin_window(wid, bool(cmd.get("pinned")))
    elif kind == "say" and isinstance(cmd.get("text"), str) and bus.on_say:
        _spawn(bus.on_say(cmd["text"]), "theo-hud-say")
    elif kind == "open" and isinstance(cmd.get("url"), str) and bus.on_open:
        _spawn(bus.on_open(cmd["url"]), "theo-hud-open")


def build_app(bus: HudBus, token: str) -> web.Application:
    app = web.Application()

    async def index(request: web.Request) -> web.Response:
        return web.Response(text=PAGE.read_text("utf-8"), content_type="text/html",
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                     "Content-Security-Policy": CSP, "Referrer-Policy": "no-referrer"})

    async def state(request: web.Request) -> web.Response:
        if not authorized(request, token):
            return web.json_response({"error": "unauthorized"}, status=401)
        guild = request.query.get("guild")
        return web.json_response(bus.snapshot(int(guild) if guild and guild.isdigit() else None))

    async def ws(request: web.Request) -> web.WebSocketResponse:
        if not authorized(request, token):
            return web.Response(status=401, text="unauthorized")
        if not origin_ok(request):
            return web.Response(status=403, text="bad origin")
        sock = web.WebSocketResponse(heartbeat=25)
        await sock.prepare(request)
        guild = request.query.get("guild")
        gid = int(guild) if guild and guild.isdigit() else None
        queue = bus.subscribe(gid)
        await sock.send_json({"type": "snapshot", **bus.snapshot(gid)})

        async def pump() -> None:
            while True:
                await sock.send_str(json.dumps(await queue.get()))

        task = asyncio.create_task(pump())
        last_say = 0.0
        try:
            async for msg in sock:
                if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
                if msg.type != WSMsgType.TEXT or len(msg.data) > MAX_CLIENT_MSG:
                    continue
                try:
                    cmd = json.loads(msg.data)
                except ValueError:
                    continue
                if not isinstance(cmd, dict):
                    continue
                now = time.monotonic()
                if cmd.get("type") in ("say", "open"):
                    if now - last_say < SAY_EVERY_S:  # a runaway page must not flood the bot
                        continue
                    last_say = now
                await handle_command(bus, cmd)
        finally:
            task.cancel()
            bus.unsubscribe(queue)
        return sock

    app.router.add_get("/", index)
    app.router.add_get("/api/state", state)
    app.router.add_get("/ws", ws)

    async def healthz(request: web.Request) -> web.Response:
        return web.Response(text="ok")

    app.router.add_get("/healthz", healthz)
    return app


class HudServer:
    def __init__(self, bus: HudBus, host: str, port: int, token: str) -> None:
        self.bus, self.host, self.port, self.token = bus, host, port, token
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        self._runner = web.AppRunner(build_app(self.bus, self.token), access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, self.host, self.port).start()
        log.info("HUD listening on http://%s:%d", self.host, self.port)

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()
            self._runner = None
