"""In-process event bus + per-server HUD state.

The voice session and tools publish small events; the web server (and the text
HUD) subscribe. The bus also keeps a snapshot so a browser that connects late
sees the current picture immediately.
"""
from __future__ import annotations

import asyncio
import itertools
import time
from collections import deque
from typing import Any

# tool results that are safe and useful to show on a screen others may be watching.
# Memory tools are deliberately NOT here: they can contain private things.
SHOWABLE_TOOLS = {
    "get_current_time": "Time", "roll_dice": "Dice", "list_voice_members": "In the call",
    "get_voice_channel_info": "Channel", "list_voices": "Voices", "list_channels": "Channels",
    "who_am_i": "Who you are",
}
MAX_BODY = 600


class GuildHud:
    def __init__(self) -> None:
        self.state = "idle"
        self.channel = ""
        self.members: list[dict] = []
        self.transcript: deque[dict] = deque(maxlen=40)
        self.panels: deque[dict] = deque(maxlen=6)
        self.stats: dict[str, Any] = {}
        self.active = False

    def snapshot(self) -> dict:
        return {"state": self.state, "channel": self.channel, "members": self.members,
                "transcript": list(self.transcript), "panels": list(self.panels),
                "stats": self.stats, "active": self.active}


class HudBus:
    def __init__(self) -> None:
        self.guilds: dict[int, GuildHud] = {}
        self._subs: set[tuple[asyncio.Queue, int | None]] = set()
        self._ids = itertools.count(1)

    def _g(self, guild_id: int) -> GuildHud:
        return self.guilds.setdefault(guild_id, GuildHud())

    # ------------------------------------------------------------ subscribe

    def subscribe(self, guild_id: int | None = None) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._subs.add((q, guild_id))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs = {(sq, g) for sq, g in self._subs if sq is not q}

    def snapshot(self, guild_id: int | None = None) -> dict:
        if guild_id is None:  # prefer the server with a live call
            live = [g for g, h in self.guilds.items() if h.active]
            guild_id = live[0] if live else next(iter(self.guilds), None)
        if guild_id is None:
            return {"guild": None, "guilds": [], "hud": GuildHud().snapshot()}
        return {"guild": guild_id, "guilds": [g for g, h in self.guilds.items() if h.active],
                "hud": self._g(guild_id).snapshot()}

    # -------------------------------------------------------------- publish

    def _emit(self, guild_id: int, kind: str, data: dict) -> None:
        event = {"type": kind, "guild": guild_id, "data": data, "ts": time.time()}
        for q, gid in list(self._subs):
            if gid is None or gid == guild_id:
                try:
                    q.put_nowait(event)
                except asyncio.QueueFull:  # a stalled viewer must never block the bot
                    pass

    def session_started(self, guild_id: int, channel: str, members: list[dict]) -> None:
        g = self._g(guild_id)
        g.active, g.channel, g.members, g.state = True, channel, members, "listening"
        g.transcript.clear()
        g.panels.clear()
        self._emit(guild_id, "session", g.snapshot())

    def session_ended(self, guild_id: int) -> None:
        g = self._g(guild_id)
        g.active, g.state = False, "idle"
        self._emit(guild_id, "session", g.snapshot())

    def state(self, guild_id: int, state: str) -> None:
        g = self._g(guild_id)
        if g.state != state:
            g.state = state
            self._emit(guild_id, "state", {"state": state})

    def roster(self, guild_id: int, members: list[dict]) -> None:
        self._g(guild_id).members = members
        self._emit(guild_id, "roster", {"members": members})

    def line(self, guild_id: int, who: str, text: str, *, role: str = "user", to_theo: bool = True) -> None:
        item = {"id": next(self._ids), "who": who, "text": text[:400], "role": role, "to_theo": to_theo, "ts": time.time()}
        self._g(guild_id).transcript.append(item)
        self._emit(guild_id, "line", item)

    def stats(self, guild_id: int, **stats: Any) -> None:
        g = self._g(guild_id)
        g.stats.update({k: v for k, v in stats.items() if v is not None})
        self._emit(guild_id, "stats", g.stats)

    def panel(self, guild_id: int, title: str, body: str, kind: str = "text") -> dict:
        item = {"id": next(self._ids), "title": " ".join(title.split())[:60] or "Note",
                "body": body[:MAX_BODY], "kind": kind if kind in ("text", "list", "code", "metric") else "text",
                "ts": time.time()}
        self._g(guild_id).panels.append(item)
        self._emit(guild_id, "panel", item)
        return item

    def clear_panels(self, guild_id: int) -> None:
        self._g(guild_id).panels.clear()
        self._emit(guild_id, "panels_clear", {})

    def tool(self, guild_id: int | None, name: str, result: str) -> None:
        """A finished tool call: show it if it is on the allow-list."""
        if guild_id is not None and name in SHOWABLE_TOOLS and result and not result.startswith("PERMISSION"):
            self.panel(guild_id, SHOWABLE_TOOLS[name], result, "text")
