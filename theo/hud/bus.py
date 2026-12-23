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
import hashlib
import itertools
import json
import logging
import os
import re
import tempfile
import time
from collections import deque
from typing import Any, Awaitable, Callable

from theo.hud.clips import ClipStore

log = logging.getLogger("theo.hud")

# tool results that are safe and useful to show on a screen others may be watching.
# Memory tools are deliberately NOT here: they can contain private things.
SHOWABLE_TOOLS = {
    "get_current_time": "Time", "roll_dice": "Dice", "list_voice_members": "In the call",
    "get_voice_channel_info": "Channel", "list_voices": "Voices", "list_channels": "Channels",
    "who_am_i": "Who you are",
}
KINDS = ("text", "list", "code", "metric", "chart", "html", "page", "frame", "links", "board", "file")
SIZES = ("s", "m", "l", "xl", "full")
FRAMES = ("glass", "neon", "terminal", "paper", "holo", "minimal")
SLOTS = ("auto", "left", "right", "top", "bottom", "center")
LIMITS = {"board": 0, "text": 6000, "list": 4000, "code": 8000, "metric": 160, "chart": 2000, "html": 40000, "links": 4000, "file": 40000}
MAX_WINDOWS = 16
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
        self.scenes: dict[str, list[dict]] = {}  # named layouts she can bring back
        self.ui: dict[str, Any] = {"accent": "", "scene": "", "density": ""}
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
        if isinstance(rows, dict):  # newer format: windows + scenes + look
            self.scenes = {k: v for k, v in (rows.get("scenes") or {}).items() if isinstance(v, list)}
            # the accent is not restored: blue is the house colour, and a one-off mood colour must not stick
            self.ui.update({k: v for k, v in (rows.get("ui") or {}).items() if k in self.ui and k != "accent" and isinstance(v, str)})
            rows = rows.get("windows") or []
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
                json.dump({"windows": list(self.windows.values()), "scenes": self.scenes, "ui": self.ui}, f)
            os.replace(tmp, self.path)
        except OSError:
            log.warning("could not save the desk to %s", self.path, exc_info=True)

    # ---------------------------------------------------------------- windows

    def put(self, kind: str, title: str, body: str = "", *, data: Any = None, key: str = "",
            by: str = "theo", pinned: bool = False, size: str = "", slot: str = "", frame: str = "") -> dict:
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
               "pinned": pinned or bool(existing and existing.get("pinned")), "ts": time.time(),
               "size": size if size in SIZES else (existing or {}).get("size", ""),
               "slot": slot if slot in SLOTS else (existing or {}).get("slot", ""),
               "frame": frame if frame in FRAMES else (existing or {}).get("frame", "")}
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

    def find(self, key: str) -> dict | None:
        return next((w for w in self.windows.values() if key and (w.get("key") == key or w["title"].lower() == key.lower())), None)

    def save_scene(self, name: str) -> int:
        name = name.strip().lower()[:30]
        self.scenes[name] = [dict(w) for w in self.windows.values()]
        while len(self.scenes) > 12:
            self.scenes.pop(next(iter(self.scenes)))
        self.save()
        return len(self.scenes[name])

    def load_scene(self, name: str) -> bool:
        rows = self.scenes.get(name.strip().lower())
        if rows is None:
            return False
        keep = {i: w for i, w in self.windows.items() if w.get("pinned")}
        self.windows = dict(keep)
        for w in rows:
            if w["id"] not in self.windows:
                self.windows[w["id"]] = dict(w)
        self._ids = itertools.count(max(self.windows, default=0) + 1)
        self.save()
        return True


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
        self.clips = ClipStore()
        self.workspace = None       # set by the bot: Theo's computer (files shown on the desk are read from it)
        self.pacer = None           # set by the bot: the LLM pacer (telemetry for admins)
        self._pacer_sig = None
        self.mind: dict[str, Any] = {"activity": "", "vitals": {}, "mood": "", "goals": [], "interests": [], "paused": False}
        self.feed: deque[dict] = deque(maxlen=40)  # what Theo has been up to (journal-like events)
        self._subs: set[tuple[asyncio.Queue, int | None, bool]] = set()
        self.debug_log: deque[dict] = deque(maxlen=400)  # for admins only: what the bot is doing inside
        self._ids = itertools.count(1)
        # set by the bot: what to do with things typed into the HUD page
        self.on_say: Callable[..., Awaitable[None]] | None = None    # (text, principal)
        self.on_open: Callable[..., Awaitable[None]] | None = None   # (url, principal)
        self.on_admin: Callable[..., Awaitable[None]] | None = None  # (action, principal), admins only

    def _g(self, guild_id: int) -> GuildHud:
        return self.guilds.setdefault(guild_id, GuildHud())

    # ------------------------------------------------------------ subscribe

    def subscribe(self, guild_id: int | None = None, admin: bool = False) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=400)
        self._subs.add((q, guild_id, admin))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs = {t for t in self._subs if t[0] is not q}

    def snapshot(self, guild_id: int | None = None, admin: bool = False) -> dict:
        if guild_id is None:  # prefer the server with a live call
            live = [g for g, h in self.guilds.items() if h.active]
            guild_id = live[0] if live else next(iter(self.guilds), None)
        common = {"desk": self.desk.snapshot(), "mind": self.mind_snapshot(), "ui": dict(self.desk.ui),
                  "scenes": sorted(self.desk.scenes)}
        if admin:
            common["debug"] = list(self.debug_log)[-150:]
            if self.pacer is not None:
                common["pacer"] = self.pacer.snapshot()
        if guild_id is None:
            return {"guild": None, "guilds": [], "hud": GuildHud().snapshot(), **common}
        return {"guild": guild_id, "guilds": [g for g, h in self.guilds.items() if h.active],
                "hud": self._g(guild_id).snapshot(), **common}

    def mind_snapshot(self) -> dict:
        return {**self.mind, "feed": list(self.feed)}

    # -------------------------------------------------------------- publish

    def _emit(self, guild_id: int, kind: str, data: dict, *, admin_only: bool = False) -> None:
        """guild_id 0 means "not about one server" (desk, mind): every viewer gets it."""
        event = {"type": kind, "guild": guild_id, "data": data, "ts": time.time()}
        for q, gid, is_admin in list(self._subs):
            if admin_only and not is_admin:
                continue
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

    def line(self, guild_id: int, who: str, text: str, *, role: str = "user", to_theo: bool = True, speaks: bool = False) -> None:
        item = {"id": next(self._ids), "who": who, "text": text[:400], "role": role, "to_theo": to_theo, "ts": time.time()}
        if speaks:
            item["speaks"] = True  # a spoken version follows as a "speak" event
        self._g(guild_id).transcript.append(item)
        self._emit(guild_id, "line", item)

    def speak(self, guild_id: int, text: str, audio: bytes | None = None, mime: str = "audio/mpeg") -> None:
        """Theo says ``text`` through the browser. No audio still animates the words at reading pace."""
        url = ""
        if audio:
            url = "/audio/" + self.clips.put(audio, mime)
        self._emit(guild_id, "speak", {"text": text[:600], "url": url, "mime": mime})

    def stats(self, guild_id: int, **stats: Any) -> None:
        g = self._g(guild_id)
        g.stats.update({k: v for k, v in stats.items() if v is not None})
        self._emit(guild_id, "stats", g.stats)

    # ----------------------------------------------------------------- desk

    def window(self, kind: str, title: str, body: str = "", *, data: Any = None, key: str = "",
               by: str = "theo", pinned: bool = False, size: str = "", slot: str = "", frame: str = "") -> dict:
        win = self.desk.put(kind, title, body, data=data, key=key, by=by, pinned=pinned, size=size, slot=slot, frame=frame)
        self._emit(0, "window", win)
        return win

    # ---- windows bound to files on her computer: the file is the truth, the window is a view of it

    def _file_body(self, path: str) -> tuple[str, dict]:
        """(body, data) for a file window; a file that is gone or unreadable shows a note, not an error."""
        ws = self.workspace
        data: dict[str, Any] = {"path": path}
        if ws is None:
            return "Her computer is not switched on.", {**data, "missing": True}
        try:
            text = ws.read(path, limit=LIMITS["file"])
        except Exception:  # noqa: BLE001 - WorkspaceError, or a folder, or a race with a delete
            return f"{path} is not there (it may have been moved or deleted).", {**data, "missing": True}
        data["sha"] = hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:12]
        return text, data

    def file_window(self, path: str, title: str = "", *, key: str = "", by: str = "theo", pinned: bool = False,
                    size: str = "", slot: str = "", frame: str = "") -> dict:
        path = path.strip().lstrip("/")
        body, data = self._file_body(path)
        win = self.desk.put("file", title or path.rsplit("/", 1)[-1], body, data=data, key=key or f"file:{path}", by=by,
                            pinned=pinned, size=size, slot=slot, frame=frame)
        self._emit(0, "window", win)
        return win

    def files_changed(self, event: str = "write", path: str = "*", extra: str = "") -> None:
        """A file changed on her computer: refresh every window bound to it (and follow a rename)."""
        touched = False
        for w in list(self.desk.windows.values()):
            if w.get("kind") != "file":
                continue
            bound = (w.get("data") or {}).get("path", "")
            if event == "move" and bound == path:
                w["data"]["path"] = bound = extra
                w["key"] = f"file:{extra}"
            elif path not in ("*", bound) and not (event == "move" and extra == bound):
                continue
            body, data = self._file_body(bound)
            if data.get("sha") != (w.get("data") or {}).get("sha") or data.get("missing") != (w.get("data") or {}).get("missing") or event == "move":
                w["body"], w["data"], w["ts"] = body, data, time.time()
                touched = True
                self._emit(0, "window", w)
        if touched:
            self.desk.save()
        self._emit(0, "fs", {"event": event, "path": path, "to": extra})

    def pacer_stats(self) -> None:
        """Telemetry for the admin badges; sent only when something changed, so an idle bot stays quiet."""
        if self.pacer is None:
            return
        snap = self.pacer.snapshot()
        sig = (snap["rpm_used"] // 5, snap["tpm_used"] // 250, snap["backoff"], snap["pending"], round(snap["latency_avg"]), snap["timeouts"])
        if sig != self._pacer_sig:
            self._pacer_sig = sig
            self._emit(0, "pacer", snap, admin_only=True)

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

    # ------------------------------------------------- control of the screen

    def layout(self, mode: str, key: str = "") -> None:
        """tile / cascade / focus (one window big, others small) / tidy: the page arranges the windows."""
        self._emit(0, "layout", {"mode": mode, "key": key})

    def toast(self, text: str, tone: str = "info", title: str = "", ms: int = 6000) -> None:
        self._emit(0, "toast", {"text": text[:300], "title": title[:60], "tone": tone, "ms": max(1500, min(30000, ms))})

    def set_ui(self, **look: str) -> dict:
        for k, v in look.items():
            if k in self.desk.ui:
                self.desk.ui[k] = v
        self.desk.save()
        self._emit(0, "ui", dict(self.desk.ui))
        return dict(self.desk.ui)

    def focus(self, key: str) -> bool:
        w = self.desk.find(key)
        if w:
            self._emit(0, "focus", {"id": w["id"]})
        return bool(w)

    def view(self, tab: str) -> None:
        self._emit(0, "view", {"tab": tab})

    def scene_save(self, name: str) -> int:
        n = self.desk.save_scene(name)
        self._emit(0, "scenes", {"scenes": sorted(self.desk.scenes)})
        return n

    def scene_load(self, name: str) -> bool:
        ok = self.desk.load_scene(name)
        if ok:
            self._emit(0, "desk", {"desk": self.desk.snapshot()})
        return ok

    # ---------------------------------------------------------------- debug

    def debug(self, kind: str, title: str = "", **fields: Any) -> None:
        """An internal event for the admin console: llm / tool / stt / tts / state / log / life / error."""
        item = {"id": next(self._ids), "kind": kind, "title": str(title)[:200], "ts": time.time(), **fields}
        self.debug_log.append(item)
        if any(a for _, _, a in self._subs):
            self._emit(0, "debug", item, admin_only=True)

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
