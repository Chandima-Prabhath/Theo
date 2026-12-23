"""Tools for Theo's computer. ``register`` adds them to any ToolRegistry (conversation and free time alike)."""
from __future__ import annotations

import asyncio
import json
import time

from theo.access import Level
from theo.computer.workspace import Workspace, WorkspaceError
from theo.llm.tools import ToolContext, ToolRegistry

NO_COMPUTER = "Your computer isn't switched on right now."


def _ws(ctx: ToolContext) -> Workspace | None:
    return getattr(ctx.bot, "workspace", None) if ctx.bot is not None else None


def _fn(name: str, description: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": description,
                                             "parameters": {"type": "object", "properties": props, "required": required}}}


PATH = {"type": "string", "description": "Path inside your computer, like projects/tides/notes.md"}


def register(registry: ToolRegistry) -> None:
    async def run(ctx, fn, *a, **kw):
        ws = _ws(ctx)
        if ws is None:
            return NO_COMPUTER
        try:
            return await asyncio.to_thread(fn, ws, *a, **kw)
        except WorkspaceError as exc:
            return str(exc)

    @registry.register(_fn("fs_list", "List the files and folders in a folder of your own computer (empty path = the top).",
                           {"path": PATH}, []), min_level=Level.MEMBER)
    async def fs_list(ctx: ToolContext, args: dict) -> str:
        def go(ws, path):
            rows = ws.list(path)
            return "\n".join(f"{'[dir] ' if r['type'] == 'dir' else ''}{r['path']}" + ("" if r["type"] == "dir" else f"  ({r['size']} bytes)")
                             for r in rows) or "(empty)"
        return await run(ctx, go, str(args.get("path") or ""))

    @registry.register(_fn("fs_read", "Read a file on your computer. Give rev (from computer_log) to read how it looked then.",
                           {"path": PATH, "rev": {"type": "string", "description": "Optional earlier version, e.g. a1b2c3d or HEAD~1"}},
                           ["path"]), min_level=Level.MEMBER)
    async def fs_read(ctx: ToolContext, args: dict) -> str:
        return await run(ctx, lambda ws, p, r: ws.read(p, r or None), str(args.get("path") or ""), str(args.get("rev") or ""))

    @registry.register(_fn("fs_write", "Create or replace a file on your computer. Small files; keep projects tidy.",
                           {"path": PATH, "content": {"type": "string"}}, ["path", "content"]), min_level=Level.MEMBER)
    async def fs_write(ctx: ToolContext, args: dict) -> str:
        def go(ws, p, c):
            return f"Saved {p} ({ws.write(p, c)} bytes)."
        return await run(ctx, go, str(args.get("path") or ""), str(args.get("content") or ""))

    @registry.register(_fn("fs_append", "Add text to the end of a file on your computer (creates it if new).",
                           {"path": PATH, "content": {"type": "string"}}, ["path", "content"]), min_level=Level.MEMBER)
    async def fs_append(ctx: ToolContext, args: dict) -> str:
        def go(ws, p, c):
            return f"Added to {p} (now {ws.append(p, c)} bytes)."
        return await run(ctx, go, str(args.get("path") or ""), str(args.get("content") or ""))

    @registry.register(_fn("fs_delete", "Delete a file (or a folder with recursive=true) from your computer. History keeps old versions.",
                           {"path": PATH, "recursive": {"type": "boolean"}}, ["path"]), min_level=Level.MEMBER)
    async def fs_delete(ctx: ToolContext, args: dict) -> str:
        def go(ws, p, rec):
            ws.delete(p, rec)
            return f"Deleted {p}."
        return await run(ctx, go, str(args.get("path") or ""), bool(args.get("recursive")))

    @registry.register(_fn("fs_move", "Rename or move a file or folder on your computer.",
                           {"src": PATH, "dst": PATH}, ["src", "dst"]), min_level=Level.MEMBER)
    async def fs_move(ctx: ToolContext, args: dict) -> str:
        def go(ws, a, b):
            ws.move(a, b)
            return f"Moved {a} to {b}."
        return await run(ctx, go, str(args.get("src") or ""), str(args.get("dst") or ""))

    @registry.register(_fn("computer_log", "See your saved history: recent snapshots, newest first, with what you were doing. "
                           "Pass path to see one file's history, or a and b (revisions) to see what changed between them.",
                           {"n": {"type": "integer"}, "path": PATH, "a": {"type": "string"}, "b": {"type": "string"}}, []),
                       min_level=Level.MEMBER)
    async def computer_log(ctx: ToolContext, args: dict) -> str:
        def go(ws, n, path, a, b):
            if a:
                return ws.diff(a, b or "HEAD", path or None) or "(no differences)"
            rows = ws.log(n, path or None)
            return "\n".join(f"{r['rev']}  {time.strftime('%m-%d %H:%M', time.localtime(r['ts']))}  {r['subject']}"
                             + (f"  {json.dumps(r['meta'])[:160]}" if r["meta"] else "") for r in rows) or "(no history yet)"
        return await run(ctx, go, int(args.get("n") or 10), str(args.get("path") or ""), str(args.get("a") or ""), str(args.get("b") or ""))

    @registry.register(_fn("computer_snapshot", "Save everything now as a snapshot, with a short reason. Happens automatically "
                           "at the end of your free time too.", {"reason": {"type": "string"}}, ["reason"]), min_level=Level.MEMBER)
    async def computer_snapshot(ctx: ToolContext, args: dict) -> str:
        def go(ws, reason):
            rev = ws.snapshot(reason or "manual snapshot", {"by": "tool"})
            return f"Saved as {rev}." if rev else "Nothing has changed since the last snapshot."
        return await run(ctx, go, str(args.get("reason") or ""))

    @registry.register(_fn("computer_status", "How full your computer is and what hasn't been saved yet.", {}, []), min_level=Level.MEMBER)
    async def computer_status(ctx: ToolContext, args: dict) -> str:
        def go(ws):
            s = ws.status()
            last = s["last_snapshot"]
            return (f"{s['files']} files, {s['bytes'] // 1024} KB of {s['byte_cap'] // 1048576} MB used. "
                    f"{s['unsaved']} unsaved change(s). Last snapshot: " + (f"{last['rev']} {last['subject']}" if last else "none") + ".")
        return await run(ctx, go)
