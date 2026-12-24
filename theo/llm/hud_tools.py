"""Tools that give Theo real control of her screen: build with blocks, update live, arrange, theme, scenes.

The HUD is the main interface, so these are first-class tools. The block vocabulary and the
ready-made templates live in theo/hud/blocks.py; everything is validated there, so she cannot
break the page and what she builds is always drawn with safe components.
"""
from __future__ import annotations

import json
import re

from theo.access import Level
from theo.hud import blocks as B
from theo.hud.bus import FRAMES, SIZES, SLOTS
from theo.llm.tools import ToolContext, ToolRegistry

ACCENTS = {"blue": "#5b9dff", "cyan": "#5ee6ff", "violet": "#a78bfa", "pink": "#ff7ac6", "lime": "#b6f35c", "amber": "#ffc857",
           "coral": "#ff6b6b", "mint": "#4df0b4"}
SCENES = ("aurora", "grid", "void", "sunset", "matrix", "plain")
LAYOUTS = ("tile", "cascade", "focus", "tidy")
VIEWS = ("desk", "call", "mind")

_BLOCKS = "; ".join(f"{k}({v})" if v else k for k, v in B.BLOCK_DOC.items())
_TEMPLATES = "; ".join(f"{k}: {v[1]}" for k, v in B.TEMPLATES.items())


def _hud(ctx: ToolContext):
    return getattr(ctx.bot, "hud", None)


def _json(v, default):
    """Models sometimes send JSON as a string (even JavaScript-style: bare keys, single quotes); accept all of it."""
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            loose = re.sub(r"([{,]\s*)([A-Za-z_][A-Za-z0-9_]*)\s*:", r'\1"\2":', v.replace("'", '"'))
            loose = re.sub(r",\s*([}\]])", r"\1", loose)
            try:
                return json.loads(loose)
            except ValueError:
                return default
    return v if v is not None else default


def _fn(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": required}}}


_S = {"type": "string"}
_SIZE = {"type": "string", "enum": list(SIZES), "description": "window size: s, m, l, xl or full"}
_FRAME = {"type": "string", "enum": list(FRAMES), "description": "window look: glass (default), neon, terminal, paper, holo, minimal"}
_SLOT = {"type": "string", "enum": list(SLOTS), "description": "where on the desk"}


def register(registry: ToolRegistry) -> None:
    @registry.register(_fn(
        "hud_compose",
        "Build a window on your screen out of premade blocks (preferred over raw html for anything structured). "
        "Give the same key again to update that window in place. Or pass path to show a file from your computer. Blocks: " + _BLOCKS + ". "
        "Give a block an id if you want to change it later with hud_patch. Buttons and inputs send text back to you, "
        "so you can make interactive screens (choices, forms, quizzes).",
        {"title": _S, "blocks": {"type": "array", "items": {"type": "object"}, "description": "list of blocks, each {type, ...}"},
         "key": {"type": "string", "description": "stable name so you can update it later"}, "size": _SIZE, "slot": _SLOT,
         "frame": _FRAME, "pinned": {"type": "boolean"},
         "path": {"type": "string", "description": "instead of blocks: show a file from your computer (e.g. projects/x/app.html); "
                  "the window updates whenever you save that file"}}, ["title"]), min_level=Level.MEMBER)
    async def hud_compose(ctx: ToolContext, args: dict) -> str:
        hud = _hud(ctx)
        if hud is None:
            return "The screen is not running."
        if args.get("path"):  # a window that shows a file from her computer and follows it as it changes
            win = hud.file_window(str(args["path"]), str(args.get("title") or ""), key=str(args.get("key") or "")[:40] or "",
                                  pinned=bool(args.get("pinned")), size=str(args.get("size") or ""), slot=str(args.get("slot") or ""),
                                  frame=str(args.get("frame") or ""))
            return "It's on the screen, showing " + win["data"]["path"] + ("" if not win["data"].get("missing") else " (but that file isn't there yet)") + ". It updates when the file does."
        clean, notes = B.sanitize(_json(args.get("blocks"), []))
        if not clean:
            return "Nothing to show: " + ("; ".join(notes) or "the block list was empty") + "."
        hud.window("board", str(args.get("title") or "Board"), data={"blocks": clean}, key=str(args.get("key") or "")[:40],
                   pinned=bool(args.get("pinned")), size=str(args.get("size") or ""), slot=str(args.get("slot") or ""),
                   frame=str(args.get("frame") or ""))
        return "It's on the screen now." + (" Fixed: " + "; ".join(notes) if notes else "")

    @registry.register(_fn(
        "hud_template",
        "Put a ready-made layout on the screen from simple data. For clocks, timers and countdowns use widget_show instead. Templates: "
        + _TEMPLATES + ". Give the same key to update it in place.",
        {"name": {"type": "string", "enum": list(B.TEMPLATES)}, "title": _S,
         "data": {"type": "object", "description": "the fields that template expects"},
         "key": _S, "size": _SIZE, "slot": _SLOT, "frame": _FRAME}, ["name", "title", "data"]), min_level=Level.MEMBER)
    async def hud_template(ctx: ToolContext, args: dict) -> str:
        hud = _hud(ctx)
        if hud is None:
            return "The screen is not running."
        from theo.computer import widgets as W
        data = _json(args.get("data"), {})
        wname = W.resolve(str(args.get("name")))
        if str(args.get("name")) not in B.TEMPLATES and (wname in W.BUILTIN or wname in W.ALIASES.values()):
            ws = getattr(ctx.bot, "workspace", None)
            if ws is not None:  # she reached for a clock/timer by template name: give her the real widget, in one window
                return W.show(hud, ws, wname, data if isinstance(data, dict) else {}, title=str(args.get("title") or ""))
        clean, notes = B.build_template(str(args.get("name")), data)
        if not clean:
            return "Could not build that: " + "; ".join(notes)
        hud.window("board", str(args.get("title") or args.get("name")), data={"blocks": clean},
                   key=str(args.get("key") or args.get("name"))[:40], size=str(args.get("size") or ""), slot=str(args.get("slot") or ""),
                   frame=str(args.get("frame") or ""))
        return "It's on the screen now." + (" Fixed: " + "; ".join(notes) if notes else "")

    @registry.register(_fn(
        "hud_patch",
        "Change one block of a board you made (by the block's id) without redrawing the rest: update a number, "
        "tick a step, move a gauge. props are the block's fields to change.",
        {"key": _S, "id": {"type": "string", "description": "the block's id"},
         "props": {"type": "object"}, "frame": _FRAME}, ["key", "id", "props"]), min_level=Level.MEMBER)
    async def hud_patch(ctx: ToolContext, args: dict) -> str:
        hud = _hud(ctx)
        win = hud.desk.find(str(args.get("key"))) if hud else None
        if win is None or win["kind"] != "board":
            return "No board with that key is on the screen."
        if not B.patch(win["data"]["blocks"], str(args.get("id")), _json(args.get("props"), {})):
            return "That board has no block with that id."
        hud.window("board", win["title"], data=win["data"], key=win["key"], size=win["size"], slot=win["slot"],
                   frame=str(args.get("frame") or ""))
        return "Updated."

    @registry.register(_fn(
        "hud_layout",
        "Arrange the screen: tile (grid), cascade, focus (one window big, others small; give key) or tidy.",
        {"mode": {"type": "string", "enum": list(LAYOUTS)}, "key": _S}, ["mode"]), min_level=Level.MEMBER)
    async def hud_layout(ctx: ToolContext, args: dict) -> str:
        hud = _hud(ctx)
        if hud is None:
            return "The screen is not running."
        mode = args.get("mode") if args.get("mode") in LAYOUTS else "tidy"
        hud.layout(mode, str(args.get("key") or ""))
        return f"Arranged ({mode})."

    @registry.register(_fn(
        "hud_notify", "Pop a short message (toast) on the screen to draw attention.",
        {"text": _S, "title": _S, "tone": {"type": "string", "enum": list(B.TONES)}}, ["text"]), min_level=Level.MEMBER)
    async def hud_notify(ctx: ToolContext, args: dict) -> str:
        hud = _hud(ctx)
        if hud is None:
            return "The screen is not running."
        hud.toast(str(args.get("text") or ""), str(args.get("tone") or "info"), str(args.get("title") or ""))
        return "Shown."

    @registry.register(_fn(
        "hud_theme",
        "Change how the screen looks: accent colour (" + ", ".join(ACCENTS) + ") and background scene ("
        + ", ".join(SCENES) + "). Match it to your mood or the topic.",
        {"accent": {"type": "string", "enum": list(ACCENTS)}, "scene": {"type": "string", "enum": list(SCENES)}}, []),
        min_level=Level.MEMBER)
    async def hud_theme(ctx: ToolContext, args: dict) -> str:
        hud = _hud(ctx)
        if hud is None:
            return "The screen is not running."
        look = {}
        if args.get("accent") in ACCENTS:
            look["accent"] = ACCENTS[args["accent"]]
        if args.get("scene") in SCENES:
            look["scene"] = args["scene"]
        if not look:
            return "Pick an accent or a scene from the lists."
        hud.set_ui(**look)
        return "Done."

    @registry.register(_fn(
        "hud_focus", "Bring a window to the front and highlight it (by its key or title).",
        {"key": _S}, ["key"]), min_level=Level.MEMBER)
    async def hud_focus(ctx: ToolContext, args: dict) -> str:
        hud = _hud(ctx)
        return "Highlighted." if hud and hud.focus(str(args.get("key") or "")) else "No such window."

    @registry.register(_fn(
        "hud_view", "Switch which tab people see: desk, call or mind.",
        {"tab": {"type": "string", "enum": list(VIEWS)}}, ["tab"]), min_level=Level.MEMBER)
    async def hud_view(ctx: ToolContext, args: dict) -> str:
        hud = _hud(ctx)
        if hud is None or args.get("tab") not in VIEWS:
            return "Pick desk, call or mind."
        hud.view(args["tab"])
        return "Switched."

    @registry.register(_fn(
        "hud_scene",
        "Save the current arrangement of windows under a name, bring a saved one back, or list them "
        "(like switching workspaces: 'study', 'music', 'debugging').",
        {"action": {"type": "string", "enum": ["save", "load", "list"]}, "name": _S}, ["action"]), min_level=Level.MEMBER)
    async def hud_scene(ctx: ToolContext, args: dict) -> str:
        hud = _hud(ctx)
        if hud is None:
            return "The screen is not running."
        action, name = args.get("action"), str(args.get("name") or "").strip()
        if action == "list":
            return "Saved scenes: " + (", ".join(sorted(hud.desk.scenes)) or "none yet") + "."
        if not name:
            return "Give the scene a name."
        if action == "save":
            return f"Saved '{name}' ({hud.scene_save(name)} windows)."
        return f"Loaded '{name}'." if hud.scene_load(name) else f"No scene called '{name}'. " + hud_scene_names(hud)

    @registry.register(_fn(
        "hud_list", "See what is on your screen right now (titles, keys, kinds), so you can update or close things.",
        {}, []), min_level=Level.MEMBER)
    async def hud_list(ctx: ToolContext, args: dict) -> str:
        hud = _hud(ctx)
        if hud is None:
            return "The screen is not running."
        rows = [f"- {w['title']} (key {w['key'] or '-'}, {w['kind']}{', pinned' if w['pinned'] else ''})" for w in hud.desk.snapshot()]
        return "On screen:\n" + ("\n".join(rows) or "nothing") + f"\nScenes: {hud_scene_names(hud)}"


def hud_scene_names(hud) -> str:
    return ", ".join(sorted(hud.desk.scenes)) or "none"
