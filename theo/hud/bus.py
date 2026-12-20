"""In-process event bus + HUD state: the call (per server) and the desk (global).

The voice session, the tools and the life loop publish small events; the web server
(and the text HUD) subscribe. The bus also keeps a snapshot so a browser that connects
late sees the current picture immediately.

Two kinds of state live here:

* per server ("guild"): the call itself, i.e. state, roster, transcript, stats;
* the **desk**: Theo's workspace. A set of windows (notes, lists, code, charts,
  web pages, search results, live frames and small HTML "playground" apps) that she
  and the people watching can open, move and close. It belongs to Theo, not to a
  server, so it is still there between calls and she can use it in her free time.
  Windows are saved to a JSON file so they survive restarts.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
import re
import tempfile
import time
from collections import deque
from typing import Any, Awaitable, Callable

log = logging.getLogger("theo.hud")

# tool results that are safe and useful to show on a screen others may be watching.
# Memory tools are deliberately NOT here: they can contain private things.
SHOWABLE_TOOLS = {
    "get_current_time": "Time", "roll_dice": "Dice", "list_voice_members": "In the call",
    "get_voice_channel_info": "Channel", "list_voices": "Voices", "list_channels": "Channels",
    "who_am_i": "Who you are",
}
KINDS = ("text", "list", "code", "metric", "chart", "html", "page", "frame", "links")
LIMITS = {"text": 6000, "list": 4000, "code": 8000, "metric": 160, "chart": 2000, "html": 40000, "links": 4000}
MAX_WINDOWS = 14
MAX_BODY = 600  # legacy panel() body cap

_CHART_LINE = re.compile(r"^\s*(?P<label>.+?)\s*[:=]\s*(?P<value>-?\d+(?:[.,]\d+)?)\s*(?P<unit>%|[A-Za-z]{0,6})\s*$")


def parse_chart(body: str) -> list[dict]:
    """'label: 12' lines -> [{"label", "value", "unit"}]. Lines that are not data are ignored."""
    points = []
    for line in body.splitlines():
        m = _CHART_LINE.match(line)
        if m:
            points.append({"label": m["label"][:30], "value": float(m["value"].replace(",", ".")), "unit": m["unit"]})
        if len(points) >= 40:
            break
    return points


class Desk:
    """The windows on Theo's desk. ``put`` with an existing ``key`` replaces that window in place."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path or None
        self._ids = itertools.count(1)
        self.windows: dict[int, dict] = {}
        self.load()

    # ------------------------------------------------------------ persistence

    def load(self) -> None:
        if not self.path:
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                rows = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            log.warning("could not read the desk file %s; starting with an empty desk", self.path)
            return
        for w in rows if isinstance(rows, list) else []:
            if isinstance(w, dict) and w.get("kind") in KINDS and isinstance(w.get("id"), int):
                self.windows[w["id"]] = w
        self._ids = itertools.count(max(self.windows, default=0) + 1)

    def save(self) -> None:
        if not self.path:
            return
        try:
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(self.path)), prefix=".desk-")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(list(self.windows.values()), f)
            os.replace(tmp, self.path)
        except OSError:
            log.warning("could not save the desk to %s", self.path, exc_info=True)

    # ---------------------------------------------------------------- windows

    def put(self, kind: str, title: str, body: str = "", *, data: Any = None, key: str = "",
            by: str = "theo", pinned: bool = False) -> dict:
        kind = kind if kind in KINDS else "text"
        title = " ".join(str(title or "").split())[:60] or "Note"
        if kind == "chart" and data is None:
            data = parse_chart(body)
            if not data:  # nothing chartable: show it as text instead of an empty chart
                kind = "text"
        body = str(body or "")[: LIMITS.get(kind, 0 if kind in ("page", "frame") else 6000)]
        existing = next((w for w in self.windows.values() if key and w.get("key") == key), None)
        wid = existing["id"] if existing else next(self._ids)
        win = {"id": wid, "key": key, "kind": kind, "title": title, "body": body, "data": data, "by": by,
               "pinned": pinned or bool(existing and existing.get("pinned")), "ts": time.time()}
        self.windows.pop(wid, None)  # re-insert at the end: newest windows sort last
        self.windows[wid] = win
        while len(self.windows) > MAX_WINDOWS:  # evict the oldest window that is not pinned
            victim = next((i for i, w in self.windows.items() if not w["pinned"] and i != wid), None)
            if victim is None:
                break
            del self.windows[victim]
        self.save()
        return win

    def close(self, wid: int) -> bool:
        gone = self.windows.pop(wid, None) is not None
        if gone:
            self.save()
        return gone

    def close_matching(self, text: str) -> list[int]:
        """Close windows whose title contains ``text`` (case-insensitive). 'all' / '' closes every unpinned one."""
        t = (text or "").strip().lower()
        ids = [i for i, w in self.windows.items()
               if (t in ("", "all", "everything") and not w["pinned"]) or (t and t not in ("all", "everything") and t in w["title"].lower())]
        for i in ids:
            del self.windows[i]
        if ids:
            self.save()
        return ids

    def pin(self, wid: int, pinned: bool) -> bool:
        w = self.windows.get(wid)
        if not w:
            return False
        w["pinned"] = bool(pinned)
        self.save()
        return True

    def snapshot(self) -> list[dict]:
        return list(self.windows.values())


class GuildHud:
    def __init__(self) -> None:
        self.state = "idle"
        self.channel = ""
        self.members: list[dict] = []
        self.transcript: deque[dict] = deque(maxlen=40)
        self.stats: dict[str, Any] = {}
        self.active = False

    def snapshot(self) -> dict:
        return {"state": self.state, "channel": self.channel, "members": self.members,
                "transcript": list(self.transcript), "stats": self.stats, "active": self.active}


class HudBus:
    def __init__(self, desk_path: str | None = None) -> None:
        self.guilds: dict[int, GuildHud] = {}
        self.desk = Desk(desk_path)
        self.mind: dict[str, Any] = {"activity": "", "vitals": {}, "mood": "", "goals": [], "interests": [], "paused": False}
        self.feed: deque[dict] = deque(maxlen=40)  # what Theo has been up to (journal-like events)
        self._subs: set[tuple[asyncio.Queue, int | None]] = set()
        self._ids = itertools.count(1)
        # set by the bot: what to do with things typed into the HUD page
        self.on_say: Callable[[str], Awaitable[None]] | None = None
        self.on_open: Callable[[str], Awaitable[None]] | None = None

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
        common = {"desk": self.desk.snapshot(), "mind": self.mind_snapshot()}
        if guild_id is None:
            return {"guild": None, "guilds": [], "hud": GuildHud().snapshot(), **common}
        return {"guild": guild_id, "guilds": [g for g, h in self.guilds.items() if h.active],
                "hud": self._g(guild_id).snapshot(), **common}

    def mind_snapshot(self) -> dict:
        return {**self.mind, "feed": list(self.feed)}

    # -------------------------------------------------------------- publish

    def _emit(self, guild_id: int, kind: str, data: dict) -> None:
        """guild_id 0 means "not about one server" (desk, mind): every viewer gets it."""
        event = {"type": kind, "guild": guild_id, "data": data, "ts": time.time()}
        for q, gid in list(self._subs):
            if gid is None or gid == guild_id or guild_id == 0:
                try:
                    q.put_nowait(event)
                except asyncio.QueueFull:  # a stalled viewer must never block the bot
                    pass

    def session_started(self, guild_id: int, channel: str, members: list[dict]) -> None:
        g = self._g(guild_id)
        g.active, g.channel, g.members, g.state = True, channel, members, "listening"
        g.transcript.clear()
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

    # ----------------------------------------------------------------- desk

    def window(self, kind: str, title: str, body: str = "", *, data: Any = None, key: str = "",
               by: str = "theo", pinned: bool = False) -> dict:
        win = self.desk.put(kind, title, body, data=data, key=key, by=by, pinned=pinned)
        self._emit(0, "window", win)
        return win

    def close_window(self, wid: int) -> bool:
        ok = self.desk.close(wid)
        if ok:
            self._emit(0, "window_close", {"id": wid})
        return ok

    def close_windows(self, text: str) -> int:
        ids = self.desk.close_matching(text)
        for i in ids:
            self._emit(0, "window_close", {"id": i})
        return len(ids)

    def pin_window(self, wid: int, pinned: bool) -> None:
        if self.desk.pin(wid, pinned):
            self._emit(0, "window", self.desk.windows[wid])

    # Older call sites (panels) now simply open windows on the desk.
    def panel(self, guild_id: int, title: str, body: str, kind: str = "text") -> dict:
        return self.window(kind if kind in KINDS else "text", title, body[:MAX_BODY] if kind in ("text", "list", "code", "metric") else body)

    def clear_panels(self, guild_id: int = 0) -> None:
        self.close_windows("all")

    def tool(self, guild_id: int | None, name: str, result: str) -> None:
        """A finished tool call: show it if it is on the allow-list (one window per tool, updated in place)."""
        if name in SHOWABLE_TOOLS and result and not result.startswith("PERMISSION"):
            self.window("text", SHOWABLE_TOOLS[name], result[:MAX_BODY], key=f"tool:{name}")

    # ----------------------------------------------------------------- mind

    def set_mind(self, **fields: Any) -> None:
        """What Theo's inner life looks like right now (mood, vitals, goals, interests, what she is doing)."""
        self.mind.update(fields)
        self._emit(0, "mind", self.mind)

    def activity(self, text: str) -> None:
        self.set_mind(activity=text[:160])

    def life_event(self, kind: str, text: str) -> dict:
        item = {"id": next(self._ids), "kind": kind, "text": text[:400], "ts": time.time()}
        self.feed.append(item)
        self._emit(0, "life", item)
        return item
