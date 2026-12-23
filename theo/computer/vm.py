"""Theo's VM: run WebAssembly in a box, with a JavaScript lane on top.

* ``run_wasm`` runs a WASI module with fuel, a wall-clock deadline (epoch interruption), a memory ceiling,
  no environment, no network, and exactly two folders: ``/work`` (her project folder) and ``/scratch`` (thrown
  away afterwards). Output is captured with a hard cap.
* ``run_js`` compiles her JavaScript to a module with Javy (a QuickJS-in-wasm toolchain, so there is nothing
  to install on the VM but one pinned binary) and runs it in the same box. A small prelude reads
  ``{files, argv, stdin}`` as JSON from stdin and, at the end, writes ``{files, log, exit}`` as JSON to
  stdout; the host applies the returned files into the workspace through its normal jail and quotas. That
  gives JavaScript real file input and output without giving the guest a filesystem.
* ``isolate=True`` runs the wasm in a child process that is killed outright on timeout, for the day a runtime
  bug matters more than speed.

Pacing is not decided here: tools charge the LLM pacer's token budget before they call in.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from theo.computer.workspace import Workspace, WorkspaceError

log = logging.getLogger("theo.vm")

TICK_S = 0.05
MAX_RETURNED_FILES = 50
JAVY_BUILD_ARGS = os.environ.get("JAVY_BUILD_ARGS", "-J javy-stream-io -J text-encoding").split()
HERE = Path(__file__).resolve().parent


@dataclass
class VmResult:
    status: str = "ok"          # ok | exit | timeout | fuel | memory | trap | error | compile_error | no_javy | deferred
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    seconds: float = 0.0
    files_written: list[str] = field(default_factory=list)
    files_rejected: list[str] = field(default_factory=list)
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok" and self.exit_code == 0

    def to_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        """What the model reads back."""
        parts = [f"status: {self.status}" + (f" (exit {self.exit_code})" if self.exit_code else "") + f" in {self.seconds:.2f}s"]
        if self.reason:
            parts.append(self.reason)
        if self.stdout:
            parts.append("output:\n" + self.stdout)
        if self.stderr:
            parts.append("errors:\n" + self.stderr)
            if any(w in self.stderr for w in ("require", "process", "fetch", "fs_", "Buffer", "module")):
                parts.append("hint: this is plain JavaScript, not Node. Use the globals files, argv, stdin and console.log; "
                             "save with files['name.txt'] = '...'. Use fs_write for files without running code.")
        if self.files_written:
            parts.append("saved: " + ", ".join(self.files_written))
        if self.files_rejected:
            parts.append("not saved: " + ", ".join(self.files_rejected))
        if self.truncated:
            parts.append("(output was cut off)")
        return "\n".join(parts)


# ---------------------------------------------------------------------------------- the box (also run by the worker)

def execute(spec: dict) -> dict:
    """Run one wasm module as described by ``spec``; returns a ``VmResult`` as a dict. No workspace logic in here."""
    import wasmtime as w

    t0 = time.monotonic()
    res = VmResult()
    tmp = Path(tempfile.mkdtemp(prefix="theo-vm-"))
    stop = threading.Event()
    try:
        cfg = w.Config()
        cfg.consume_fuel = True
        cfg.epoch_interruption = True
        engine = w.Engine(cfg)
        store = w.Store(engine)
        store.set_fuel(int(spec["fuel"]))
        store.set_epoch_deadline(max(1, int(float(spec["timeout_s"]) / TICK_S)))
        store.set_limits(memory_size=int(spec["memory_mb"]) << 20, table_elements=20000, instances=8, tables=8, memories=4)
        out_p, err_p, in_p = tmp / "stdout", tmp / "stderr", tmp / "stdin"
        in_p.write_bytes((spec.get("stdin") or "").encode("utf-8"))
        wasi = w.WasiConfig()           # no environment variables are set, none are inherited
        wasi.argv = [spec.get("name", "main.wasm"), *[str(a) for a in spec.get("args") or []]]
        wasi.stdin_file = str(in_p)
        wasi.stdout_file = str(out_p)
        wasi.stderr_file = str(err_p)
        if spec.get("work_dir"):
            wasi.preopen_dir(spec["work_dir"], "/work", bool(spec.get("work_writable", True)))
        (tmp / "scratch").mkdir()
        wasi.preopen_dir(str(tmp / "scratch"), "/scratch", True)
        store.set_wasi(wasi)
        linker = w.Linker(engine)
        linker.define_wasi()
        try:
            module = w.Module(engine, base64.b64decode(spec["wasm_b64"]))
            instance = linker.instantiate(store, module)
        except w.WasmtimeError as exc:
            msg = str(exc)
            res.status = "memory" if "memory" in msg.lower() and "limit" in msg.lower() else "compile_error"
            res.stderr = msg[:600]
            return _finish(res, t0, out_p, err_p, spec)

        def tick() -> None:
            while not stop.wait(TICK_S):
                engine.increment_epoch()
        threading.Thread(target=tick, daemon=True).start()
        try:
            start = instance.exports(store).get("_start")
            if start is None:
                res.status, res.stderr = "error", "This module has no _start function (it must be a WASI program)."
            else:
                start(store)
        except w.ExitTrap as exc:
            res.exit_code = int(exc.code)
            res.status = "ok" if res.exit_code == 0 else "exit"
        except w.Trap as exc:
            code = getattr(exc, "trap_code", None)
            if code == w.TrapCode.INTERRUPT:
                res.status, res.reason = "timeout", f"stopped after {spec['timeout_s']}s"
            elif code == w.TrapCode.OUT_OF_FUEL:
                res.status, res.reason = "fuel", "ran out of its compute allowance"
            else:
                res.status, res.stderr = "trap", str(exc).splitlines()[0][:300] if str(exc) else "trap"
                res.stderr += "\n" + "\n".join(l.strip() for l in str(exc).splitlines()[1:] if "wasm trap" in l)[:200]
        except w.WasmtimeError as exc:
            res.status, res.stderr = "error", str(exc)[:400]
        return _finish(res, t0, out_p, err_p, spec)
    finally:
        stop.set()
        shutil.rmtree(tmp, ignore_errors=True)


def _finish(res: VmResult, t0: float, out_p: Path, err_p: Path, spec: dict) -> dict:
    cap = int(spec.get("out_cap", 65536))
    for p, attr in ((out_p, "stdout"), (err_p, "stderr")):
        try:
            with open(p, "rb") as f:
                data = f.read(cap + 1)
            if len(data) > cap:
                res.truncated = True
            text = data[:cap].decode("utf-8", errors="replace")
            setattr(res, attr, text if attr == "stdout" else (text or res.stderr if not getattr(res, attr) else getattr(res, attr) + text))
        except OSError:
            pass
    res.seconds = time.monotonic() - t0
    return res.to_dict()


# ---------------------------------------------------------------------------------- JS prelude

PRELUDE = r"""
var __out = { files: {}, log: "", exit: 0 };
function __dec(b){var s="",i=0,c;while(i<b.length){c=b[i++];if(c<128)s+=String.fromCharCode(c);else if(c<224)s+=String.fromCharCode(((c&31)<<6)|(b[i++]&63));else if(c<240){s+=String.fromCharCode(((c&15)<<12)|((b[i++]&63)<<6)|(b[i++]&63));}else{var cp=(((c&7)<<18)|((b[i++]&63)<<12)|((b[i++]&63)<<6)|(b[i++]&63))-65536;s+=String.fromCharCode(55296+(cp>>10),56320+(cp&1023));}}return s;}
function __enc(s){var o=[],i,c;for(i=0;i<s.length;i++){c=s.charCodeAt(i);if(c>=55296&&c<56320&&i+1<s.length){c=65536+((c-55296)<<10)+(s.charCodeAt(++i)-56320);}if(c<128)o.push(c);else if(c<2048)o.push(192|(c>>6),128|(c&63));else if(c<65536)o.push(224|(c>>12),128|((c>>6)&63),128|(c&63));else o.push(240|(c>>18),128|((c>>12)&63),128|((c>>6)&63),128|(c&63));}return new Uint8Array(o);}
function __readAll(){var buf=new Uint8Array(65536),parts=[],total=0,n;for(;;){n=Javy.IO.readSync(0,buf);if(!n)break;parts.push(buf.slice(0,n));total+=n;}var all=new Uint8Array(total),off=0;for(var k=0;k<parts.length;k++){all.set(parts[k],off);off+=parts[k].length;}return __dec(all);}
function __writeAll(s){var b=__enc(s),off=0,n;while(off<b.length){n=Javy.IO.writeSync(1,b.subarray(off));if(!n)break;off+=n;}}
var __in = JSON.parse(__readAll() || "{}");
var files = __in.files || {}, argv = __in.argv || [], stdin = __in.stdin || "";
console.log = console.info = console.warn = console.error = console.debug = function(){ __out.log += Array.prototype.map.call(arguments, function(a){ return typeof a === "string" ? a : (function(){ try { return JSON.stringify(a); } catch (e) { return String(a); } })(); }).join(" ") + "\n"; };
"""
BODY_OPEN = "try {\n"
BODY_CLOSE = "\n} catch (__e) { __out.log += 'Error: ' + (__e && __e.stack ? __e.stack : __e) + '\\n'; __out.exit = 1; }\n"
EPILOGUE = "__out.files = files; __writeAll(JSON.stringify(__out));\n"


def wrap_js(source: str) -> str:
    return PRELUDE + BODY_OPEN + source + BODY_CLOSE + EPILOGUE


def find_javy(explicit: str | None = None) -> str | None:
    for cand in (explicit, os.environ.get("JAVY_PATH"), str(HERE / "bin" / "javy"), shutil.which("javy")):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


class Vm:
    def __init__(self, workspace: Workspace, *, fuel: int = 2_000_000_000, timeout_s: float = 5.0, memory_mb: int = 64,
                 out_cap: int = 65536, javy_path: str | None = None, isolate: bool = False,
                 compiler: Callable[[str], bytes] | None = None) -> None:
        self.ws = workspace
        self.fuel, self.timeout_s, self.memory_mb, self.out_cap = fuel, timeout_s, memory_mb, out_cap
        self.javy = find_javy(javy_path)
        self.isolate = isolate
        self._compiler = compiler           # tests (and odd setups) can supply their own JS -> wasm step
        self._cache: OrderedDict[str, bytes] = OrderedDict()

    # ------------------------------------------------------------------ wasm

    def _spec(self, wasm: bytes, *, name: str, args, stdin, work_dir: str | None, writable: bool = True) -> dict:
        return {"wasm_b64": base64.b64encode(wasm).decode(), "name": name, "args": list(args or []), "stdin": stdin or "",
                "fuel": self.fuel, "timeout_s": self.timeout_s, "memory_mb": self.memory_mb, "out_cap": self.out_cap,
                "work_dir": work_dir, "work_writable": writable}

    def _run(self, spec: dict) -> VmResult:
        if not self.isolate:
            return VmResult(**execute(spec))
        try:
            p = subprocess.run([sys.executable, "-E", "-s", "-m", "theo.computer.vm_worker"], input=json.dumps(spec), text=True,
                               capture_output=True, timeout=self.timeout_s + 3, cwd=str(HERE.parents[1]),
                               env={"PATH": os.environ.get("PATH", ""), "HOME": tempfile.gettempdir()})
            return VmResult(**json.loads(p.stdout.strip().splitlines()[-1]))
        except subprocess.TimeoutExpired:
            return VmResult(status="timeout", reason=f"killed after {self.timeout_s + 3:.0f}s")
        except (ValueError, IndexError, TypeError):
            return VmResult(status="error", stderr=(p.stderr or "worker produced no result")[-300:])

    def run_wasm(self, module: bytes | str, args=None, stdin: str | None = None, project: str = "scratch") -> VmResult:
        """Run a WASI module (bytes, or a path to a .wasm in the workspace) with ``project`` mounted at /work."""
        try:
            wasm = module if isinstance(module, (bytes, bytearray)) else self.ws.resolve(module, must_exist=True).read_bytes()
            work = self.ws.resolve(project)
            work.mkdir(parents=True, exist_ok=True)
        except WorkspaceError as exc:
            return VmResult(status="error", stderr=str(exc))
        wasm = bytes(wasm)
        if wasm[:4] != b"\x00asm":
            try:
                import wasmtime
                wasm = wasmtime.wat2wasm(wasm.decode("utf-8"))   # text format is accepted too
            except Exception as exc:  # noqa: BLE001
                return VmResult(status="compile_error", stderr=f"That isn't a wasm module: {str(exc)[:200]}")
        res = self._run(self._spec(wasm, name="main.wasm", args=args, stdin=stdin, work_dir=str(work)))
        self._trim_oversize(work)
        return res

    def _trim_oversize(self, folder: Path) -> None:
        """The guest can write to /work directly; keep it inside the same per-file limit as everything else."""
        for dp, _dirs, names in os.walk(folder):
            for n in names:
                p = Path(dp) / n
                try:
                    if p.is_symlink():
                        p.unlink()
                    elif p.stat().st_size > self.ws.file_cap:
                        with open(p, "r+b") as f:
                            f.truncate(self.ws.file_cap)
                        log.warning("vm: trimmed oversize file %s", p.name)
                except OSError:
                    pass

    # ------------------------------------------------------------------ javascript

    def compile_js(self, source: str) -> bytes:
        wrapped = wrap_js(source)
        key = hashlib.sha256(wrapped.encode()).hexdigest()
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        if self._compiler is not None:
            wasm = self._compiler(wrapped)
        else:
            if not self.javy:
                raise FileNotFoundError("javy")
            with tempfile.TemporaryDirectory(prefix="theo-js-") as d:
                src, out = Path(d) / "main.js", Path(d) / "main.wasm"
                src.write_text(wrapped, "utf-8")
                p = subprocess.run([self.javy, "build", str(src), "-o", str(out), *JAVY_BUILD_ARGS], capture_output=True, text=True, timeout=30)
                if p.returncode != 0:
                    raise ValueError((p.stderr or p.stdout).strip()[:600])
                wasm = out.read_bytes()
        self._cache[key] = wasm
        while len(self._cache) > 32:
            self._cache.popitem(last=False)
        return wasm

    def run_js(self, source: str, stdin_text: str | None = None, files: dict | None = None, cwd: str = "scratch",
               argv: list | None = None) -> VmResult:
        """Run JavaScript. ``files`` (name -> text) appear as the ``files`` object; whatever it holds afterwards is saved
        under ``cwd`` in the workspace. ``console.log`` output comes back as the program's output."""
        t0 = time.monotonic()
        if len(source) > self.ws.file_cap:
            return VmResult(status="error", stderr="That program is too long.")
        try:
            base = self.ws.resolve(cwd)
            base.mkdir(parents=True, exist_ok=True)
        except WorkspaceError as exc:
            return VmResult(status="error", stderr=str(exc))
        try:
            wasm = self.compile_js(source)
        except FileNotFoundError:
            return VmResult(status="no_javy", stderr="JavaScript needs the 'javy' compiler, which isn't installed on this machine. "
                            "The owner can run scripts/fetch_javy.sh. WebAssembly still works (run_wasm).")
        except (ValueError, subprocess.TimeoutExpired) as exc:
            return VmResult(status="compile_error", stderr=str(exc)[:600], seconds=time.monotonic() - t0)
        payload = json.dumps({"files": {str(k): str(v) for k, v in (files or {}).items()}, "argv": [str(a) for a in argv or []],
                              "stdin": stdin_text or ""}, ensure_ascii=False)
        res = self._run(self._spec(wasm, name="main.js", args=None, stdin=payload, work_dir=None))
        raw, res.stdout = res.stdout, ""
        if res.status == "ok":
            try:
                out = json.loads(raw)
            except ValueError:
                res.status, res.stderr = "error", (res.stderr + "\nThe program didn't finish cleanly (no result came back).").strip()
                out = {}
            res.stdout = str(out.get("log") or "")[: self.out_cap]
            if int(out.get("exit") or 0):
                res.status, res.exit_code = "exit", int(out["exit"])
            for name, content in list((out.get("files") or {}).items())[:MAX_RETURNED_FILES]:
                if (files or {}).get(name) == content:
                    continue                     # unchanged inputs are not rewritten
                try:
                    self.ws.write(f"{cwd.rstrip('/')}/{name}".lstrip("/"), str(content))
                    res.files_written.append(f"{cwd.rstrip('/')}/{name}".lstrip("/"))
                except WorkspaceError as exc:
                    res.files_rejected.append(f"{name} ({str(exc)[:80]})")
        res.seconds = time.monotonic() - t0
        return res
