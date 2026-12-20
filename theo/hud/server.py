"""Tiny authenticated web server for the HUD page.

  GET /            the HUD page (no secrets in it)
  GET /ws?token=   live events (websocket)
  GET /api/state   current snapshot (token required)

The HUD shows live conversation, so: it is off unless HUD_ENABLED=true, binds to
localhost unless you change HUD_HOST, needs the token for data, and refuses
websocket connections from other web origins.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import WSMsgType, web

from theo.hud.bus import HudBus

log = logging.getLogger("theo.hud")
PAGE = Path(__file__).with_name("static") / "hud.html"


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


def build_app(bus: HudBus, token: str) -> web.Application:
    app = web.Application()

    async def index(request: web.Request) -> web.Response:
        return web.Response(text=PAGE.read_text("utf-8"), content_type="text/html",
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                     "Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'; "
                                                                "script-src 'unsafe-inline'; connect-src 'self' ws: wss:",
                                     "Referrer-Policy": "no-referrer"})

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
        try:
            async for msg in sock:  # the page never sends anything we act on
                if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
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
