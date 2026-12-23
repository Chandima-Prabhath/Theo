"""The HUD block library.

A ``board`` window is a list of small, premade blocks (stats, charts, tables, steps,
timelines, cards, buttons, tabs, ...). Theo pieces them together instead of writing HTML, so
what she builds always looks right, is always safe (the page draws blocks with DOM text
nodes only) and can be interactive (buttons and inputs talk back to her).

``sanitize`` checks a block tree and says what it fixed. ``TEMPLATES`` are ready-made
arrangements built from those blocks, so one call gives a whole briefing / dashboard /
comparison / checklist.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

MAX_BLOCKS = 80
MAX_DEPTH = 3
TONES = ("neutral", "info", "good", "warn", "bad")
CHARTS = ("bar", "line", "area", "pie", "spark")

# what each block takes (the model sees this in the tool description)
BLOCK_DOC = {
    "heading": "text, level 1-3",
    "text": "text (supports **bold**, *italic*, `code`; blank line = new paragraph)",
    "stat": "label, value, unit?, delta? (like +4%), tone?, hint?",
    "gauge": "label, value, max (default 100), unit?",
    "progress": "label, value, max (default 100)",
    "chart": "kind bar|line|area|pie|spark, labels[], series[{name, values[]}] (or points[{label,value}]), unit?",
    "table": "columns[], rows[[...]]",
    "list": "items[] (strings or {text, done}), ordered?, checkable?",
    "kv": "pairs[[key, value]]",
    "steps": "items[{title, text?, done?}]",
    "timeline": "items[{time, title, text?}]",
    "cards": "items[{title, text?, image?, url?, badge?}]",
    "image": "url (https), caption?",
    "code": "text, lang?",
    "callout": "tone info|good|warn|bad, title?, text",
    "quote": "text, by?",
    "tags": "items[]",
    "countdown": "to (ISO date/time), label?",
    "clock": "label?, tz? (IANA name)",
    "button": "label, say? (what to tell Theo when pressed) or open? (a web page), tone?",
    "buttons": "items[{label, say}]",
    "input": "label?, placeholder?, prefix? (text put before what they type), button?",
    "columns": "cols 1-4, children[block...] (laid out side by side)",
    "tabs": "tabs[{title, blocks[]}]",
    "divider": "",
    "spacer": "",
    "html": "html (a small sandboxed web app / drawing)",
    "embed": "url (https page in a frame)",
    # widgets
    "timer": "mode countdown|stopwatch|pomodoro, seconds? (countdown length), work? rest? (pomodoro minutes), label?",
    "weather": "place, temp, unit? (C/F), condition sunny|cloudy|rain|storm|snow|fog|night|wind, high?, low?, humidity?, wind?, forecast?[{day,temp,condition}]",
    "worldclock": "zones[{label, tz}] (IANA names like Asia/Colombo)",
    "terminal": "lines[] (typed out one by one), title?, prompt?",
    "ticker": "items[] (a scrolling news-ticker strip)",
    "equalizer": "bars? 6-32, label?, active? (animated bars, good for a vibe or 'listening')",
    "radar": "axes[{label, value 0-100}] (3 to 8) , name?",
    "heatmap": "rows[[numbers]], row_labels?[], col_labels?[]",
    "rating": "label, value, max (default 5)",
    "badge": "text, tone?",
    "avatars": "items[{name, role?}]",
    "sticky": "text, title?, color yellow|pink|blue|green",
    "nowplaying": "title, artist?, progress? (0-100), image? (https)",
    "orbit": "center, items[] (labels orbiting a centre: a concept map)",
    "gallery": "items[{url, caption?}] (https images)",
    "poll": "question, options[{label, votes?}] (buttons send the choice back to you)",
}
CONDITIONS = ("sunny", "cloudy", "rain", "storm", "snow", "fog", "night", "wind")
STICKY = ("yellow", "pink", "blue", "green")


def _s(v: Any, n: int = 400) -> str:
    return " ".join(str(v if v is not None else "").split())[:n] if not isinstance(v, (dict, list)) else ""


def _text(v: Any, n: int = 4000) -> str:
    return str(v if v is not None else "")[:n]


def _num(v: Any, default: float = 0.0) -> float:
    try:
        f = float(str(v).replace(",", "."))
        return f if f == f and abs(f) < 1e12 else default
    except ValueError:
        return default


def _url(v: Any) -> str:
    u = str(v or "").strip()
    p = urlparse(u)
    return u[:1000] if p.scheme in ("http", "https") and p.netloc else ""


def _tone(v: Any) -> str:
    return v if v in TONES else "neutral"


def _list(v: Any, n: int = 60) -> list:
    return list(v)[:n] if isinstance(v, (list, tuple)) else []


def _id(v: Any) -> str:
    return re.sub(r"[^\w.-]", "", str(v or ""))[:32]


class _Ctx:
    def __init__(self) -> None:
        self.count = 0
        self.warnings: list[str] = []

    def warn(self, msg: str) -> None:
        if len(self.warnings) < 8:
            self.warnings.append(msg)


def _block(b: Any, ctx: _Ctx, depth: int) -> dict | None:
    if isinstance(b, str):
        b = {"type": "text", "text": b}
    if not isinstance(b, dict):
        ctx.warn("a block was not an object and was dropped")
        return None
    ctx.count += 1
    if ctx.count > MAX_BLOCKS:
        ctx.warn(f"only the first {MAX_BLOCKS} blocks are kept")
        return None
    t = str(b.get("type") or "").lower()
    if t not in BLOCK_DOC:
        ctx.warn(f"unknown block type '{t}' (use one of: {', '.join(BLOCK_DOC)})")
        return None
    out: dict[str, Any] = {"type": t}
    if b.get("id"):
        out["id"] = _id(b["id"])
    if t == "heading":
        out |= {"text": _s(b.get("text"), 160), "level": min(3, max(1, int(_num(b.get("level"), 2))))}
    elif t == "text":
        out["text"] = _text(b.get("text"))
    elif t == "stat":
        out |= {"label": _s(b.get("label"), 60), "value": _s(b.get("value"), 40), "unit": _s(b.get("unit"), 12),
                "delta": _s(b.get("delta"), 20), "tone": _tone(b.get("tone")), "hint": _s(b.get("hint"), 80)}
    elif t in ("gauge", "progress"):
        out |= {"label": _s(b.get("label"), 60), "value": _num(b.get("value")), "max": _num(b.get("max"), 100) or 100,
                "unit": _s(b.get("unit"), 12)}
    elif t == "chart":
        kind = b.get("kind") if b.get("kind") in CHARTS else "bar"
        labels = [_s(x, 24) for x in _list(b.get("labels"), 40)]
        series = []
        for s in _list(b.get("series"), 6):
            if isinstance(s, dict):
                series.append({"name": _s(s.get("name"), 30), "values": [_num(x) for x in _list(s.get("values"), 40)]})
        pts = [p for p in _list(b.get("points"), 40) if isinstance(p, dict)]
        if pts and not series:
            labels = [_s(p.get("label"), 24) for p in pts]
            series = [{"name": "", "values": [_num(p.get("value")) for p in pts]}]
        if not series:
            ctx.warn("a chart had no data (give labels and series, or points)")
            return None
        out |= {"kind": kind, "labels": labels, "series": series, "unit": _s(b.get("unit"), 12)}
    elif t == "table":
        cols = [_s(c, 40) for c in _list(b.get("columns"), 10)]
        rows = [[_s(c, 120) for c in _list(r, 10)] for r in _list(b.get("rows"), 60) if isinstance(r, (list, tuple))]
        out |= {"columns": cols, "rows": rows}
    elif t == "list":
        items = []
        for it in _list(b.get("items"), 40):
            items.append({"text": _s(it.get("text"), 200), "done": bool(it.get("done"))} if isinstance(it, dict)
                         else {"text": _s(it, 200), "done": False})
        out |= {"items": items, "ordered": bool(b.get("ordered")), "checkable": bool(b.get("checkable"))}
    elif t == "kv":
        pairs = b.get("pairs")
        if isinstance(pairs, dict):
            pairs = list(pairs.items())
        out["pairs"] = [[_s(p[0], 60), _s(p[1], 160)] for p in _list(pairs, 30) if isinstance(p, (list, tuple)) and len(p) >= 2]
    elif t == "steps":
        out["items"] = [{"title": _s(i.get("title"), 120), "text": _s(i.get("text"), 300), "done": bool(i.get("done"))}
                        for i in _list(b.get("items"), 30) if isinstance(i, dict)]
    elif t == "timeline":
        out["items"] = [{"time": _s(i.get("time"), 40), "title": _s(i.get("title"), 120), "text": _s(i.get("text"), 300)}
                        for i in _list(b.get("items"), 30) if isinstance(i, dict)]
    elif t == "cards":
        out["items"] = [{"title": _s(i.get("title"), 100), "text": _s(i.get("text"), 300), "image": _url(i.get("image")),
                         "url": _url(i.get("url")), "badge": _s(i.get("badge"), 24)}
                        for i in _list(b.get("items"), 24) if isinstance(i, dict)]
    elif t == "image":
        out |= {"url": _url(b.get("url")), "caption": _s(b.get("caption"), 160)}
        if not out["url"]:
            ctx.warn("an image needs an https url")
            return None
    elif t == "code":
        out |= {"text": _text(b.get("text"), 8000), "lang": _s(b.get("lang"), 16)}
    elif t == "callout":
        out |= {"tone": _tone(b.get("tone") or "info"), "title": _s(b.get("title"), 80), "text": _text(b.get("text"), 600)}
    elif t == "quote":
        out |= {"text": _text(b.get("text"), 500), "by": _s(b.get("by"), 60)}
    elif t == "tags":
        out["items"] = [_s(i, 30) for i in _list(b.get("items"), 30)]
    elif t == "countdown":
        out |= {"to": _s(b.get("to"), 40), "label": _s(b.get("label"), 80)}
    elif t == "clock":
        out |= {"label": _s(b.get("label"), 40), "tz": _s(b.get("tz"), 40)}
    elif t == "button":
        out |= {"label": _s(b.get("label"), 60) or "Go", "say": _s(b.get("say"), 300), "open": _url(b.get("open")),
                "tone": _tone(b.get("tone"))}
    elif t == "buttons":
        out["items"] = [{"label": _s(i.get("label"), 60), "say": _s(i.get("say") or i.get("label"), 300)}
                        for i in _list(b.get("items"), 12) if isinstance(i, dict)]
    elif t == "input":
        out |= {"label": _s(b.get("label"), 60), "placeholder": _s(b.get("placeholder"), 80),
                "prefix": _s(b.get("prefix"), 120), "button": _s(b.get("button"), 24) or "Send"}
    elif t in ("columns", "tabs"):
        if depth >= MAX_DEPTH:
            ctx.warn("blocks are nested too deeply; the inner ones were dropped")
            return None
        if t == "columns":
            kids = [k for k in (_block(c, ctx, depth + 1) for c in _list(b.get("children"), 8)) if k]
            out |= {"cols": min(4, max(1, int(_num(b.get("cols"), len(kids) or 1)))), "children": kids}
        else:
            tabs = []
            for tb in _list(b.get("tabs"), 8):
                if isinstance(tb, dict):
                    tabs.append({"title": _s(tb.get("title"), 30) or "Tab",
                                 "blocks": [k for k in (_block(c, ctx, depth + 1) for c in _list(tb.get("blocks"), 20)) if k]})
            out["tabs"] = tabs
    elif t == "html":
        out["html"] = _text(b.get("html"), 40000)
    elif t == "embed":
        out["url"] = _url(b.get("url"))
        if not out["url"]:
            ctx.warn("an embed needs an https url")
            return None
    elif t == "timer":
        mode = b.get("mode") if b.get("mode") in ("countdown", "stopwatch", "pomodoro") else "countdown"
        out |= {"mode": mode, "seconds": int(min(86400, max(1, _num(b.get("seconds"), 300)))),
                "work": int(min(120, max(1, _num(b.get("work"), 25)))), "rest": int(min(60, max(1, _num(b.get("rest"), 5)))),
                "label": _s(b.get("label"), 60)}
    elif t == "weather":
        cond = str(b.get("condition") or "").lower()
        out |= {"place": _s(b.get("place"), 60), "temp": _s(b.get("temp"), 8), "unit": "F" if str(b.get("unit")).upper() == "F" else "C",
                "condition": cond if cond in CONDITIONS else "cloudy", "high": _s(b.get("high"), 8), "low": _s(b.get("low"), 8),
                "humidity": _s(b.get("humidity"), 8), "wind": _s(b.get("wind"), 16),
                "forecast": [{"day": _s(f.get("day"), 10), "temp": _s(f.get("temp"), 8),
                              "condition": f.get("condition") if f.get("condition") in CONDITIONS else "cloudy"}
                             for f in _list(b.get("forecast"), 7) if isinstance(f, dict)]}
    elif t == "worldclock":
        out["zones"] = [{"label": _s(z.get("label"), 30), "tz": _s(z.get("tz"), 40)} for z in _list(b.get("zones"), 8) if isinstance(z, dict)]
    elif t == "terminal":
        out |= {"lines": [_s(x, 160) for x in _list(b.get("lines"), 40)], "title": _s(b.get("title"), 40), "prompt": _s(b.get("prompt"), 12) or "$"}
    elif t == "ticker":
        out["items"] = [_s(x, 120) for x in _list(b.get("items"), 20)]
    elif t == "equalizer":
        out |= {"bars": int(min(32, max(6, _num(b.get("bars"), 16)))), "label": _s(b.get("label"), 40), "active": b.get("active") is not False}
    elif t == "radar":
        axes = [{"label": _s(a.get("label"), 16), "value": min(100.0, max(0.0, _num(a.get("value"))))}
                for a in _list(b.get("axes"), 8) if isinstance(a, dict)]
        if len(axes) < 3:
            ctx.warn("a radar needs at least 3 axes")
            return None
        out |= {"axes": axes, "name": _s(b.get("name"), 30)}
    elif t == "heatmap":
        rows = [[_num(c) for c in _list(r, 24)] for r in _list(b.get("rows"), 16) if isinstance(r, (list, tuple))]
        if not rows:
            ctx.warn("a heatmap needs rows of numbers")
            return None
        out |= {"rows": rows, "row_labels": [_s(x, 16) for x in _list(b.get("row_labels"), 16)],
                "col_labels": [_s(x, 8) for x in _list(b.get("col_labels"), 24)]}
    elif t == "rating":
        mx = int(min(10, max(1, _num(b.get("max"), 5))))
        out |= {"label": _s(b.get("label"), 60), "value": min(float(mx), max(0.0, _num(b.get("value")))), "max": mx}
    elif t == "badge":
        out |= {"text": _s(b.get("text"), 40), "tone": _tone(b.get("tone"))}
    elif t == "avatars":
        out["items"] = [{"name": _s(i.get("name"), 30), "role": _s(i.get("role"), 30)} for i in _list(b.get("items"), 12) if isinstance(i, dict)]
    elif t == "sticky":
        out |= {"text": _text(b.get("text"), 400), "title": _s(b.get("title"), 50),
                "color": b.get("color") if b.get("color") in STICKY else "yellow"}
    elif t == "nowplaying":
        out |= {"title": _s(b.get("title"), 80), "artist": _s(b.get("artist"), 60),
                "progress": min(100.0, max(0.0, _num(b.get("progress")))), "image": _url(b.get("image"))}
    elif t == "orbit":
        out |= {"center": _s(b.get("center"), 30), "items": [_s(x, 24) for x in _list(b.get("items"), 10)]}
    elif t == "gallery":
        out["items"] = [{"url": _url(i.get("url")), "caption": _s(i.get("caption"), 80)}
                        for i in _list(b.get("items"), 12) if isinstance(i, dict) and _url(i.get("url"))]
        if not out["items"]:
            ctx.warn("a gallery needs https image urls")
            return None
    elif t == "poll":
        out |= {"question": _s(b.get("question"), 160),
                "options": [{"label": _s(o.get("label") if isinstance(o, dict) else o, 60),
                             "votes": int(max(0, _num(o.get("votes") if isinstance(o, dict) else 0)))}
                            for o in _list(b.get("options"), 8)]}
    return out


def sanitize(blocks: Any) -> tuple[list[dict], list[str]]:
    """Validate and normalise a block list. Returns (clean blocks, notes about what was fixed)."""
    ctx = _Ctx()
    if isinstance(blocks, dict):
        blocks = [blocks]
    clean = [b for b in (_block(x, ctx, 0) for x in _list(blocks, MAX_BLOCKS)) if b]
    return clean, ctx.warnings


def patch(blocks: list[dict], block_id: str, changes: dict) -> bool:
    """Change the props of the block with ``id`` in place (searches nested blocks). True if found."""
    for b in blocks:
        if b.get("id") == block_id:
            merged, _ = sanitize([{**b, **{k: v for k, v in changes.items() if k not in ("type", "id")}, "id": block_id}])
            if merged:
                b.clear()
                b.update(merged[0])
                return True
            return False
        kids = list(b.get("children") or []) + [x for t in b.get("tabs") or [] for x in t.get("blocks", [])]
        if kids and patch(kids, block_id, changes):
            return True
    return False


# ------------------------------------------------------------------- templates

def _t_briefing(d: dict) -> list[dict]:
    out: list[dict] = []
    if d.get("summary"):
        out.append({"type": "callout", "tone": "info", "text": d["summary"]})
    if d.get("stats"):
        out.append({"type": "columns", "children": [{"type": "stat", **s} for s in _list(d["stats"], 4) if isinstance(s, dict)]})
    if d.get("points"):
        out += [{"type": "heading", "text": d.get("points_title", "Key points"), "level": 3},
                {"type": "list", "items": d["points"]}]
    if d.get("links"):
        out.append({"type": "cards", "items": d["links"]})
    return out


def _t_dashboard(d: dict) -> list[dict]:
    out: list[dict] = []
    if d.get("stats"):
        out.append({"type": "columns", "children": [{"type": "stat", **s} for s in _list(d["stats"], 4) if isinstance(s, dict)]})
    if d.get("chart"):
        out.append({"type": "chart", **d["chart"]})
    if d.get("gauges"):
        out.append({"type": "columns", "children": [{"type": "gauge", **g} for g in _list(d["gauges"], 4) if isinstance(g, dict)]})
    if d.get("table"):
        out.append({"type": "table", **d["table"]})
    return out


def _t_compare(d: dict) -> list[dict]:
    items = [i for i in _list(d.get("items"), 4) if isinstance(i, dict)]
    out: list[dict] = [{"type": "columns", "children": [
        {"type": "cards", "items": [{"title": i.get("name", ""), "text": i.get("summary", ""), "badge": str(i.get("score", ""))}]}
        for i in items]}]
    rows = d.get("rows")
    if rows:
        out.append({"type": "table", "columns": [""] + [i.get("name", "") for i in items], "rows": rows})
    else:
        out.append({"type": "columns", "children": [
            {"type": "list", "items": [f"+ {p}" for p in _list(i.get("pros"), 6)] + [f"- {c}" for c in _list(i.get("cons"), 6)]}
            for i in items]})
    if d.get("verdict"):
        out.append({"type": "callout", "tone": "good", "title": "My pick", "text": d["verdict"]})
    return out


def _t_checklist(d: dict) -> list[dict]:
    return [{"type": "list", "checkable": True, "items": d.get("items", [])}]


def _t_howto(d: dict) -> list[dict]:
    out = [{"type": "text", "text": d["intro"]}] if d.get("intro") else []
    return out + [{"type": "steps", "items": d.get("steps", [])}] + (
        [{"type": "callout", "tone": "warn", "text": d["warning"]}] if d.get("warning") else [])


def _t_timeline(d: dict) -> list[dict]:
    return [{"type": "timeline", "items": d.get("events", d.get("items", []))}]


def _t_news(d: dict) -> list[dict]:
    return [{"type": "cards", "items": [{"title": i.get("title"), "text": i.get("summary", ""), "badge": i.get("source", ""),
                                         "url": i.get("url"), "image": i.get("image")}
                                        for i in _list(d.get("items"), 12) if isinstance(i, dict)]}]


def _t_profile(d: dict) -> list[dict]:
    out: list[dict] = []
    if d.get("image"):
        out.append({"type": "image", "url": d["image"], "caption": d.get("subtitle", "")})
    if d.get("facts"):
        out.append({"type": "kv", "pairs": d["facts"]})
    if d.get("about"):
        out.append({"type": "text", "text": d["about"]})
    if d.get("tags"):
        out.append({"type": "tags", "items": d["tags"]})
    return out


def _t_choice(d: dict) -> list[dict]:
    return [{"type": "text", "text": d.get("question", "")},
            {"type": "buttons", "items": [{"label": o, "say": f"{d.get('prefix', '')}{o}".strip()} for o in _list(d.get("options"), 8)]}]


def _t_kanban(d: dict) -> list[dict]:
    cols = d.get("columns") or {}
    return [{"type": "columns", "children": [
        {"type": "list", "items": [f"{name}"] + [str(i) for i in _list(items, 10)]} for name, items in list(cols.items())[:4]]}]


def _t_countdown(d: dict) -> list[dict]:
    return [{"type": "countdown", "to": d.get("to", ""), "label": d.get("label", "")}] + (
        [{"type": "text", "text": d["note"]}] if d.get("note") else [])


def _t_scoreboard(d: dict) -> list[dict]:
    rows = [[str(i + 1), r.get("name", ""), str(r.get("score", ""))] for i, r in enumerate(_list(d.get("rows"), 12)) if isinstance(r, dict)]
    return [{"type": "table", "columns": ["#", "Name", "Score"], "rows": rows}]


def _t_weather(d: dict) -> list[dict]:
    out = [{"type": "weather", **{k: d.get(k, "") for k in ("place", "temp", "unit", "condition", "high", "low", "humidity", "wind")},
            "forecast": d.get("forecast", [])}]
    if d.get("advice"):
        out.append({"type": "callout", "tone": "info", "text": d["advice"]})
    return out


def _t_focus(d: dict) -> list[dict]:
    return [{"type": "timer", "mode": "pomodoro", "work": d.get("work", 25), "rest": d.get("rest", 5), "label": d.get("label", "Focus")},
            {"type": "list", "checkable": True, "items": d.get("tasks", [])}]


def _t_research(d: dict) -> list[dict]:
    out: list[dict] = []
    if d.get("question"):
        out.append({"type": "heading", "text": d["question"], "level": 2})
    if d.get("summary"):
        out.append({"type": "callout", "tone": "info", "title": "Short answer", "text": d["summary"]})
    if d.get("findings"):
        out += [{"type": "heading", "text": "What I found", "level": 3}, {"type": "list", "items": d["findings"]}]
    if d.get("sources"):
        out += [{"type": "heading", "text": "Sources", "level": 3}, {"type": "cards", "items": d["sources"]}]
    if d.get("next"):
        out.append({"type": "buttons", "items": [{"label": n, "say": n} for n in _list(d["next"], 4)]})
    return out


def _t_status(d: dict) -> list[dict]:
    out = [{"type": "columns", "children": [{"type": "badge", "text": f"{i.get('label', '')}: {i.get('state', '')}", "tone": i.get("tone", "neutral")}
                                            for i in _list(d.get("items"), 8) if isinstance(i, dict)]}]
    if d.get("log"):
        out.append({"type": "terminal", "lines": d["log"], "title": d.get("log_title", "log")})
    if d.get("ticker"):
        out.append({"type": "ticker", "items": d["ticker"]})
    return out


def _t_terminal(d: dict) -> list[dict]:
    return [{"type": "terminal", "lines": d.get("lines", []), "title": d.get("title", "terminal"), "prompt": d.get("prompt", "$")}]


def _t_meeting(d: dict) -> list[dict]:
    out: list[dict] = []
    if d.get("attendees"):
        out.append({"type": "avatars", "items": [a if isinstance(a, dict) else {"name": str(a)} for a in _list(d["attendees"], 12)]})
    if d.get("agenda"):
        out += [{"type": "heading", "text": "Agenda", "level": 3}, {"type": "steps", "items": [i if isinstance(i, dict) else {"title": str(i)} for i in _list(d["agenda"], 12)]}]
    if d.get("actions"):
        out += [{"type": "heading", "text": "Action items", "level": 3}, {"type": "list", "checkable": True, "items": d["actions"]}]
    return out


def _t_trip(d: dict) -> list[dict]:
    out: list[dict] = []
    if d.get("weather"):
        out.append({"type": "weather", **d["weather"]})
    days = [x for x in _list(d.get("days"), 7) if isinstance(x, dict)]
    if days:
        out.append({"type": "tabs", "tabs": [{"title": x.get("day", f"Day {i + 1}"), "blocks": [
            {"type": "timeline", "items": [i2 if isinstance(i2, dict) else {"title": str(i2)} for i2 in _list(x.get("items"), 12)]}]}
            for i, x in enumerate(days)]})
    return out


def _t_poll(d: dict) -> list[dict]:
    return [{"type": "poll", "question": d.get("question", ""), "options": d.get("options", [])}]


def _t_world(d: dict) -> list[dict]:
    return [{"type": "worldclock", "zones": d.get("zones", [])}]


def _t_stickies(d: dict) -> list[dict]:
    notes = [n if isinstance(n, dict) else {"text": str(n)} for n in _list(d.get("notes"), 12)]
    cols = 3 if len(notes) > 4 else 2 if len(notes) > 1 else 1
    return [{"type": "columns", "cols": cols, "children": [{"type": "sticky", **n} for n in notes]}]


def _t_radar(d: dict) -> list[dict]:
    out = [{"type": "radar", "axes": d.get("axes", []), "name": d.get("name", "")}]
    if d.get("note"):
        out.append({"type": "text", "text": d["note"]})
    return out


def _t_nowplaying(d: dict) -> list[dict]:
    out = [{"type": "nowplaying", **{k: d.get(k, "") for k in ("title", "artist", "progress", "image")}}]
    if d.get("queue"):
        out += [{"type": "heading", "text": "Up next", "level": 3}, {"type": "list", "ordered": True, "items": d["queue"]}]
    return out


TEMPLATES = {
    "briefing": (_t_briefing, "summary?, stats[{label,value,unit,delta}], points[], links[{title,text,url,badge}]"),
    "dashboard": (_t_dashboard, "stats[], chart{kind,labels,series}, gauges[{label,value,max}], table{columns,rows}"),
    "compare": (_t_compare, "items[{name,summary,pros[],cons[],score}], rows?[[...]], verdict?"),
    "checklist": (_t_checklist, "items[] (strings or {text,done})"),
    "howto": (_t_howto, "intro?, steps[{title,text}], warning?"),
    "timeline": (_t_timeline, "events[{time,title,text}]"),
    "news": (_t_news, "items[{title,summary,source,url,image}]"),
    "profile": (_t_profile, "image?, subtitle?, facts[[k,v]], about?, tags[]"),
    "choice": (_t_choice, "question, options[], prefix? (put before the chosen option when sent to Theo)"),
    "kanban": (_t_kanban, "columns{name:[items]}"),
    "countdown": (_t_countdown, "to (ISO date/time), label, note?"),
    "scoreboard": (_t_scoreboard, "rows[{name,score}]"),
    "weather": (_t_weather, "place, temp, unit?, condition, high?, low?, humidity?, wind?, forecast?[{day,temp,condition}], advice?"),
    "focus": (_t_focus, "work? (minutes), rest?, label?, tasks[]  (a pomodoro timer plus a checklist)"),
    "research": (_t_research, "question, summary, findings[], sources[{title,text,url,badge}], next?[] (follow-up buttons)"),
    "status": (_t_status, "items[{label,state,tone}], log?[], ticker?[]"),
    "terminal": (_t_terminal, "lines[], title?, prompt?"),
    "meeting": (_t_meeting, "attendees?[names or {name,role}], agenda?[], actions?[]"),
    "trip": (_t_trip, "weather?{...}, days[{day, items[{time,title,text}]}]"),
    "poll": (_t_poll, "question, options[] (labels or {label,votes})"),
    "world": (_t_world, "zones[{label,tz}]"),
    "stickies": (_t_stickies, "notes[text or {text,title,color}]"),
    "radar": (_t_radar, "axes[{label,value 0-100}], name?, note?"),
    "nowplaying": (_t_nowplaying, "title, artist?, progress?, image?, queue?[]"),
}


def build_template(name: str, data: dict) -> tuple[list[dict], list[str]]:
    entry = TEMPLATES.get(name)
    if entry is None:
        return [], [f"unknown template '{name}' (use one of: {', '.join(TEMPLATES)})"]
    try:
        return sanitize(entry[0](data if isinstance(data, dict) else {}))
    except (TypeError, AttributeError, KeyError) as exc:
        return [], [f"template '{name}' could not use that data ({exc}); expected: {entry[1]}"]
