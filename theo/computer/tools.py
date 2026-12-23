"""Tools for Theo's computer. ``register`` adds them to any ToolRegistry (conversation and free time alike)."""
from __future__ import annotations

import asyncio
import json
import time

from theo.access import Level
from theo.computer.vm import Vm, VmResult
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

    def _tree(ws, path):
        lines = []
        def walk(rows, indent):
            for r in rows:
                if r["type"] == "dir":
                    lines.append(f"{indent}[dir] {r['path']}/")
                    walk(r.get("children", []), indent + "  ")
                else:
                    lines.append(f"{indent}{r['path']}  ({r['size']} bytes)")
        walk(ws.tree(path, 3), "")
        return "\n".join(lines[:200]) or "(empty)"

    @registry.register(_fn("fs_list", "Show everything in a folder of your own computer, nested folders included, in one go (empty path = the whole computer).",
                           {"path": PATH}, []), min_level=Level.MEMBER)
    async def fs_list(ctx: ToolContext, args: dict) -> str:
        return await run(ctx, _tree, str(args.get("path") or ""))

    @registry.register(_fn("fs_read", "Read a file on your computer. Give rev (from computer_log) to read how it looked then.",
                           {"path": PATH, "rev": {"type": "string", "description": "Optional earlier version, e.g. a1b2c3d or HEAD~1"}},
                           ["path"]), min_level=Level.MEMBER)
    async def fs_read(ctx: ToolContext, args: dict) -> str:
        def go(ws, p, r):
            try:
                return ws.read(p, r or None)
            except WorkspaceError:
                if not r and ws.resolve(p, must_exist=True).is_dir():
                    return f"{p} is a folder. Contents:\n" + _tree(ws, p)
                raise
        return await run(ctx, go, str(args.get("path") or ""), str(args.get("rev") or ""))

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


# ------------------------------------------------------------------------------------------ running code

def _vm(ctx: ToolContext) -> Vm | None:
    bot = ctx.bot
    ws = getattr(bot, "workspace", None) if bot is not None else None
    if ws is None:
        return None
    vm = getattr(bot, "vm", None)
    if vm is None:
        cfg = bot.cfg
        vm = Vm(ws, fuel=cfg.vm_fuel, timeout_s=cfg.vm_timeout_s, memory_mb=cfg.vm_memory_mb, out_cap=cfg.vm_output_cap,
                javy_path=cfg.javy_path or None, isolate=cfg.vm_isolate)
        bot.vm = vm
    return vm


def _afford(ctx: ToolContext, est: int) -> VmResult | None:
    """Running code spends the same token budget as thinking does, because its output is read back by the model.
    If the budget can't take it right now the run is deferred, not failed: she sees it and decides to come back."""
    pacer = getattr(getattr(ctx.bot, "nim", None), "pacer", None)
    if pacer is None:
        return None
    ok, wait, why = pacer.try_charge(est)
    if ok:
        return None
    return VmResult(status="deferred", reason=f"tpm_budget: not enough room in the token budget right now ({why}"
                    + (f", about {wait:.0f}s" if wait else "") + "). Nothing ran. Save your plan and run it in a later round.")


def register_vm(registry: ToolRegistry) -> None:
    @registry.register(_fn("run_js", "Run a small plain-JavaScript program in a sandbox (not Node: no require, no process, no fs, no fetch, no "
                           "async file APIs). console.log is the output. To read files, name them in `inputs` and use the global "
                           "object `files` (files['notes.md'] is a string). To save a file, assign it: files['out.txt'] = 'text'; "
                           "it is written under `cwd`. `argv` (array) and `stdin` (string) are globals too. Example: "
                           "files['hi.txt'] = 'hello ' + new Date().toISOString(); console.log('saved'). Takes several seconds. ",
                           {"source": {"type": "string"}, "stdin": {"type": "string"},
                            "inputs": {"type": "array", "items": {"type": "string"}, "description": "Workspace files to hand to the program"},
                            "cwd": {"type": "string", "description": "Folder for relative file names (default scratch)"}}, ["source"]),
                       min_level=Level.MEMBER)
    async def run_js(ctx: ToolContext, args: dict) -> str:
        vm = _vm(ctx)
        if vm is None:
            return NO_COMPUTER
        source, cwd = str(args.get("source") or ""), str(args.get("cwd") or "scratch").strip("/") or "scratch"
        if (d := _afford(ctx, len(source) // 3 + 500)) is not None:
            return d.summary()
        files: dict[str, str] = {}
        try:
            for path in (args.get("inputs") or [])[:20]:
                full = vm.ws.resolve(str(path), must_exist=True)
                rel = full.relative_to(vm.ws.resolve(cwd)).as_posix() if full.is_relative_to(vm.ws.resolve(cwd)) else full.name
                files[rel] = vm.ws.read(str(path))
        except WorkspaceError as exc:
            return str(exc)
        res = await asyncio.to_thread(vm.run_js, source, str(args.get("stdin") or "") or None, files, cwd)
        return res.summary()

    @registry.register(_fn("run_wasm", "Run a WebAssembly (WASI) module that is saved on your computer, e.g. projects/x/tool.wasm. "
                           "It gets the project folder as /work, no internet, a few seconds.",
                           {"path": PATH, "args": {"type": "array", "items": {"type": "string"}}, "stdin": {"type": "string"},
                            "project": {"type": "string", "description": "Folder mounted as /work (default: the module's own folder)"}},
                           ["path"]), min_level=Level.MEMBER)
    async def run_wasm(ctx: ToolContext, args: dict) -> str:
        vm = _vm(ctx)
        if vm is None:
            return NO_COMPUTER
        path = str(args.get("path") or "")
        if (d := _afford(ctx, 600)) is not None:
            return d.summary()
        project = str(args.get("project") or "").strip("/") or (path.rsplit("/", 1)[0] if "/" in path else "scratch")
        res = await asyncio.to_thread(vm.run_wasm, path, [str(a) for a in args.get("args") or []], str(args.get("stdin") or "") or None, project)
        return res.summary()
