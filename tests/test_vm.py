import asyncio
import json
import os
from types import SimpleNamespace as NS

import pytest

wasmtime = pytest.importorskip("wasmtime")

from theo.access import Level
from theo.computer.vm import Vm, VmResult, find_javy, wrap_js
from theo.computer.workspace import Workspace
from theo.llm.pacer import LLMPacer
from theo.llm.tools import ToolContext, build_default_registry

WASI = "wasi_snapshot_preview1"


def esc(data: bytes) -> str:
    return "".join(f"\\{b:02x}" for b in data)


def printer(text: str) -> str:
    """A WASI program that writes ``text`` to stdout."""
    raw = text.encode()
    return f'''(module
 (import "{WASI}" "fd_write" (func $fd_write (param i32 i32 i32 i32) (result i32)))
 (memory (export "memory") 1)
 (data (i32.const 16) "{esc(raw)}")
 (func (export "_start")
  (i32.store (i32.const 0) (i32.const 16)) (i32.store (i32.const 4) (i32.const {len(raw)}))
  (drop (call $fd_write (i32.const 1) (i32.const 0) (i32.const 1) (i32.const 8)))))'''


ECHO = f'''(module
 (import "{WASI}" "fd_read" (func $fd_read (param i32 i32 i32 i32) (result i32)))
 (import "{WASI}" "fd_write" (func $fd_write (param i32 i32 i32 i32) (result i32)))
 (memory (export "memory") 1)
 (func (export "_start")
  (i32.store (i32.const 0) (i32.const 64)) (i32.store (i32.const 4) (i32.const 4096))
  (drop (call $fd_read (i32.const 0) (i32.const 0) (i32.const 1) (i32.const 8)))
  (i32.store (i32.const 4) (i32.load (i32.const 8)))
  (drop (call $fd_write (i32.const 1) (i32.const 0) (i32.const 1) (i32.const 12)))))'''

LOOP = '(module (func (export "_start") (loop $l (br $l))))'

HOG = '(module (memory 3000) (func (export "_start")))'  # asks for ~190 MB up front

GROW = '''(module (memory 1) (func (export "_start")
  (loop $l (if (i32.eq (memory.grow (i32.const 100)) (i32.const -1)) (then unreachable)) (br $l))))'''

ENV = f'''(module
 (import "{WASI}" "environ_sizes_get" (func $es (param i32 i32) (result i32)))
 (import "{WASI}" "proc_exit" (func $exit (param i32)))
 (memory (export "memory") 1)
 (func (export "_start") (drop (call $es (i32.const 0) (i32.const 4))) (call $exit (i32.load (i32.const 0)))))'''

# prints the names of the two preopened folders, then exits with the error code for a third (must not exist)
PREOPENS = f'''(module
 (import "{WASI}" "fd_prestat_get" (func $pg (param i32 i32) (result i32)))
 (import "{WASI}" "fd_prestat_dir_name" (func $pn (param i32 i32 i32) (result i32)))
 (import "{WASI}" "fd_write" (func $fw (param i32 i32 i32 i32) (result i32)))
 (import "{WASI}" "proc_exit" (func $exit (param i32)))
 (memory (export "memory") 1)
 (func $show (param $fd i32)
  (drop (call $pg (local.get $fd) (i32.const 0)))
  (drop (call $pn (local.get $fd) (i32.const 64) (i32.load (i32.const 4))))
  (i32.store (i32.const 16) (i32.const 64)) (i32.store (i32.const 20) (i32.load (i32.const 4)))
  (drop (call $fw (i32.const 1) (i32.const 16) (i32.const 1) (i32.const 24))))
 (func (export "_start") (call $show (i32.const 3)) (call $show (i32.const 4))
  (call $exit (call $pg (i32.const 5) (i32.const 0)))))'''

BIG = f'''(module
 (import "{WASI}" "fd_write" (func $fw (param i32 i32 i32 i32) (result i32)))
 (memory (export "memory") 2)
 (func (export "_start")
  (i32.store (i32.const 0) (i32.const 1024)) (i32.store (i32.const 4) (i32.const 100000))
  (drop (call $fw (i32.const 1) (i32.const 0) (i32.const 1) (i32.const 8)))))'''


@pytest.fixture
def ws(tmp_path):
    return Workspace(tmp_path / "pc")


@pytest.fixture
def vm(ws):
    return Vm(ws, timeout_s=0.6, fuel=50_000_000, memory_mb=16, out_cap=4000)


def test_wasm_prints_hi(vm):
    r = vm.run_wasm(printer("hi\n").encode())
    assert r.ok and r.stdout == "hi\n" and r.status == "ok"


def test_stdin_reaches_the_guest(vm):
    assert vm.run_wasm(ECHO.encode(), stdin="ping").stdout == "ping"


def test_infinite_loop_times_out_without_hanging(ws):
    import time
    t0 = time.monotonic()
    r = Vm(ws, timeout_s=0.5, fuel=10**15).run_wasm(LOOP.encode())
    assert r.status == "timeout" and time.monotonic() - t0 < 3


def test_fuel_runs_out_before_the_clock(ws):
    r = Vm(ws, timeout_s=30, fuel=200_000).run_wasm(LOOP.encode())
    assert r.status == "fuel" and r.seconds < 5


def test_memory_ceiling(vm):
    assert vm.run_wasm(HOG.encode()).status == "memory"
    g = vm.run_wasm(GROW.encode())  # growth is refused at the ceiling, and the guest traps on it
    assert g.status == "trap"


def test_no_environment_leaks_in(vm, monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "super-secret")
    r = vm.run_wasm(ENV.encode())
    assert r.status == "ok" and r.exit_code == 0  # environ_sizes_get said zero variables


def test_only_work_and_scratch_are_mounted(vm):
    r = vm.run_wasm(PREOPENS.encode())
    assert r.stdout == "/work/scratch" and r.exit_code == 8 and r.status == "exit"  # fd 5: bad descriptor


def test_output_is_capped(vm):
    r = vm.run_wasm(BIG.encode())
    assert r.truncated and len(r.stdout) == 4000


def test_bad_modules_are_reported_not_raised(vm, ws):
    assert vm.run_wasm(b"not wasm at all").status == "compile_error"
    assert vm.run_wasm("missing/file.wasm").status == "error"
    assert vm.run_wasm('(module (func (export "other")))'.encode()).status == "error"  # no _start


def test_module_can_be_loaded_from_the_workspace(vm, ws):
    import wasmtime as w
    ws.write("projects/x/hi.wasm", "")
    (ws.root / "projects/x/hi.wasm").write_bytes(w.wat2wasm(printer("from disk")))
    assert vm.run_wasm("projects/x/hi.wasm", project="projects/x").stdout == "from disk"


def test_isolated_mode_runs_in_a_child_process(ws):
    r = Vm(ws, timeout_s=2, fuel=10**9, isolate=True).run_wasm(printer("child\n").encode())
    assert r.ok and r.stdout == "child\n"
    t = Vm(ws, timeout_s=0.4, fuel=10**15, isolate=True).run_wasm(LOOP.encode())
    assert t.status == "timeout"


# ---------------------------------------------------------------------------------- JavaScript lane (host side)

def fake_js(result: dict):
    """Stands in for Javy: ignores the source and produces a module that prints the JSON a real prelude would."""
    import wasmtime as w
    blob = json.dumps(result)
    return lambda wrapped: w.wat2wasm(printer(blob))


def test_js_lane_applies_returned_files_through_the_jail(ws):
    out = {"files": {"out/b.txt": "made it", "../escape.txt": "evil", "a.txt": "hi"}, "log": "hello\n", "exit": 0}
    vm = Vm(ws, compiler=fake_js(out), out_cap=10000)
    r = vm.run_js("console.log('hello')", files={"a.txt": "hi"}, cwd="projects/demo")
    assert r.ok and r.stdout == "hello\n"
    assert r.files_written == ["projects/demo/out/b.txt"] and ws.read("projects/demo/out/b.txt") == "made it"
    assert any("escape.txt" in x for x in r.files_rejected) and not (ws.root.parent / "escape.txt").exists()
    assert not (ws.root / "projects/demo/a.txt").exists()  # unchanged inputs are not rewritten


def test_js_lane_reports_program_errors_and_missing_results(ws):
    vm = Vm(ws, compiler=fake_js({"files": {}, "log": "Error: boom\n", "exit": 1}))
    r = vm.run_js("throw new Error('boom')")
    assert r.status == "exit" and r.exit_code == 1 and "boom" in r.stdout
    broken = Vm(ws, compiler=lambda w: __import__("wasmtime").wat2wasm(printer("not json")))
    assert broken.run_js("1").status == "error"
    bad = Vm(ws, compiler=lambda w: (_ for _ in ()).throw(ValueError("SyntaxError: unexpected token")))
    r = bad.run_js("let =")
    assert r.status == "compile_error" and "SyntaxError" in r.stderr


def test_js_payload_and_compile_cache(ws):
    seen, compiled = [], []

    def comp(w):
        compiled.append(w)
        return __import__("wasmtime").wat2wasm(printer('{"files":{},"log":"","exit":0}'))

    vm = Vm(ws, compiler=comp)
    real_run = vm._run
    vm._run = lambda spec: (seen.append(json.loads(spec["stdin"])), real_run(spec))[1]
    vm.run_js("x", stdin_text="in", files={"k": "v"}, argv=["1"])
    vm.run_js("x")
    assert seen[0] == {"files": {"k": "v"}, "argv": ["1"], "stdin": "in"} and len(compiled) == 1  # same source compiled once
    assert "Javy.IO.readSync" in wrap_js("x") and wrap_js("x").count("console.log") >= 1


def test_without_javy_js_fails_politely_and_wasm_still_works(ws, monkeypatch):
    monkeypatch.setattr("theo.computer.vm.find_javy", lambda *a, **k: None)
    vm = Vm(ws)
    r = vm.run_js("console.log(1)")
    assert r.status == "no_javy" and "fetch_javy" in r.stderr
    assert vm.run_wasm(printer("ok").encode()).stdout == "ok"


@pytest.mark.skipif(find_javy() is None, reason="javy is not installed (scripts/fetch_javy.sh)")
def test_real_javy_end_to_end(ws):
    vm = Vm(ws, timeout_s=10)
    r = vm.run_js("console.log('x'); files['n.txt'] = files['a.txt'] + '!';", files={"a.txt": "hi"}, cwd="projects/j")
    assert r.ok and "x" in r.stdout and ws.read("projects/j/n.txt") == "hi!"


# ---------------------------------------------------------------------------------- tools + pacing

def tool_env(ws, pacer=None, compiler=None):
    bot = NS(workspace=ws, nim=NS(pacer=pacer), cfg=NS(vm_fuel=10**9, vm_timeout_s=1, vm_memory_mb=16, vm_output_cap=4000,
                                                        vm_isolate=False, javy_path=""))
    bot.vm = Vm(ws, compiler=compiler, timeout_s=1, fuel=10**9, memory_mb=16, out_cap=4000)
    return build_default_registry(), ToolContext(bot=bot, level=Level.TRUSTED)


def test_run_js_tool_spends_token_budget_and_defers_when_it_is_gone(ws):
    pacer = LLMPacer(tpm=3000, sleep=lambda s: None)
    reg, ctx = tool_env(ws, pacer, fake_js({"files": {"r.txt": "42"}, "log": "answer\n", "exit": 0}))
    out = asyncio.run(reg.execute("run_js", {"source": "console.log('answer')", "cwd": "scratch"}, ctx))
    assert "status: ok" in out and "answer" in out and "scratch/r.txt" in out
    assert pacer.snapshot()["tpm_used"] > 0 and pacer.snapshot()["rpm_used"] == 0  # tokens charged, no API call counted
    big = "x" * 9000  # estimated at ~3000 tokens: more than is left
    out = asyncio.run(reg.execute("run_js", {"source": big}, ctx))
    assert "status: deferred" in out and "tpm_budget" in out and "Nothing ran" in out
    assert not (ws.root / "scratch/r2.txt").exists()


def test_run_wasm_tool_and_episode_budget(ws):
    import wasmtime as w
    (ws.root / "projects").mkdir(exist_ok=True)
    (ws.root / "projects/hi.wasm").write_bytes(w.wat2wasm(printer("hello wasm")))
    pacer = LLMPacer(sleep=lambda s: None)
    reg, ctx = tool_env(ws, pacer)
    assert "hello wasm" in asyncio.run(reg.execute("run_wasm", {"path": "projects/hi.wasm"}, ctx))
    from theo.llm.pacer import use_episode
    with use_episode(pacer.episode(budget=300)):
        out = asyncio.run(reg.execute("run_wasm", {"path": "projects/hi.wasm"}, ctx))
    assert "deferred" in out and "episode" in out


def test_tools_without_a_computer_say_so():
    reg = build_default_registry()
    assert "isn't switched on" in asyncio.run(reg.execute("run_js", {"source": "1"}, ToolContext(bot=NS(), level=Level.TRUSTED)))
