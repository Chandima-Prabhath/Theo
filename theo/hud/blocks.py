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
}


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
}


def build_template(name: str, data: dict) -> tuple[list[dict], list[str]]:
    entry = TEMPLATES.get(name)
    if entry is None:
        return [], [f"unknown template '{name}' (use one of: {', '.join(TEMPLATES)})"]
    try:
        return sanitize(entry[0](data if isinstance(data, dict) else {}))
    except (TypeError, AttributeError, KeyError) as exc:
        return [], [f"template '{name}' could not use that data ({exc}); expected: {entry[1]}"]
