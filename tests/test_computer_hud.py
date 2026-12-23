import asyncio
from types import SimpleNamespace as NS

import pytest
from aiohttp.test_utils import TestClient, TestServer

from theo.access import Level
from theo.computer.workspace import Workspace, WorkspaceError
from theo.hud.auth import HudAuth
from theo.hud.bus import HudBus
from theo.hud.server import build_app, handle_command
from theo.llm.pacer import LLMPacer
from theo.llm.tools import ToolContext, build_default_registry
from tests.test_hud import login, principal


def run(coro):
    return asyncio.run(coro)


def rig(tmp_path):
    bus, auth = HudBus(), HudAuth()
    bus.workspace = Workspace(tmp_path / "pc")
    bus.workspace.on_change.append(bus.files_changed)
    bus.workspace.write("projects/viz/app.html", "<h1>v1</h1>")
    bus.workspace.snapshot("first", {"urge": "build"})
    bus.session_started(1, "General", [])
    return bus, auth


async def client_for(bus, auth, who):
    c = TestClient(TestServer(build_app(bus, auth)))
    await c.start_server()
    if who is not None:
        await login(c, auth, who)
    return c


def test_fs_endpoints_are_gated_scoped_and_jailed(tmp_path):
    async def go():
        bus, auth = rig(tmp_path)
        anon = await client_for(bus, auth, None)
        assert (await anon.get("/api/fs/tree")).status == 401
        guest = await client_for(bus, auth, principal(5, "Gina", Level.GUEST))
        assert (await guest.get("/api/fs/tree")).status == 403 and (await guest.get("/pub/x")).status == 404
        m = await client_for(bus, auth, principal(2, "Mo", Level.MEMBER))
        try:
            tree = await (await m.get("/api/fs/tree")).json()
            assert {e["name"] for e in tree["tree"]} >= {"projects", "notes", "public"}
            f = await (await m.get("/api/fs/file?path=projects/viz/app.html")).json()
            assert f["content"] == "<h1>v1</h1>" and f["history"][0]["subject"] == "first"
            assert (await m.get("/api/fs/file?path=../../etc/passwd")).status == 400
            assert (await m.get("/api/fs/file?path=.git/config")).status == 400
            r = await m.post("/api/fs/write", json={"path": "notes/hi.md", "content": "hello"})
            assert r.status == 200 and bus.workspace.read("notes/hi.md") == "hello"
            assert bus.workspace.log(1)[0]["meta"]["by"] == "Mo"  # edits from the HUD are attributed
            assert (await m.post("/api/fs/write", json={"path": "../x", "content": "y"})).status == 400
            assert (await m.post("/api/fs/write", json={"path": "public/x", "content": "y"})).status == 400  # not by hand either
            assert (await m.post("/api/fs/write", json={"nope": 1})).status == 400
            assert (await m.post("/api/fs/write", json={"path": "a", "content": "b"}, headers={"Origin": "https://evil.example"})).status == 403
            d = await (await m.get("/api/fs/diff?a=HEAD~1&b=HEAD")).json()
            assert "hello" in d["diff"]
            assert (await m.get("/api/fs/diff?a=--output=x&b=HEAD")).status == 400
            log = await (await m.get("/api/fs/log")).json()
            assert log["log"][0]["by"] == "Mo"
        finally:
            for c in (anon, guest, m):
                await c.close()

    run(go())


def test_rate_limited_snapshots_are_flagged_in_the_history(tmp_path):
    async def go():
        bus, auth = rig(tmp_path)
        bus.workspace.write("projects/viz/app.html", "<h1>v2</h1>")
        bus.workspace.snapshot("build: halfway", {"urge": "build", "paused": "token budget", "pacing": {"backoff": True}})
        c = await client_for(bus, auth, principal(2, "Mo", Level.MEMBER))
        try:
            rows = (await (await c.get("/api/fs/file?path=projects/viz/app.html")).json())["history"]
            assert [r["limited"] for r in rows] == [True, False]
        finally:
            await c.close()

    run(go())


def test_promotion_is_owner_only_reviewable_and_served_sandboxed(tmp_path):
    async def go():
        bus, auth = rig(tmp_path)
        ws = bus.workspace
        owner, member = principal(9, "Boss", Level.OWNER), principal(2, "Mo", Level.MEMBER)
        q = bus.subscribe(1, admin=True)
        await handle_command(bus, {"type": "admin", "action": "promote", "path": "projects/viz/app.html", "dry_run": True}, member)
        assert q.empty() and not (ws.root / "public/viz/app.html").exists()  # a member can't even ask
        await handle_command(bus, {"type": "admin", "action": "promote", "path": "projects/viz/app.html", "dry_run": True}, owner)
        plan = q.get_nowait()
        assert plan["type"] == "promote_plan" and plan["data"]["dest"] == "public/viz/app.html" and plan["data"]["items"][0]["state"] == "new"
        assert not (ws.root / "public/viz/app.html").exists()  # a dry run changes nothing
        await handle_command(bus, {"type": "admin", "action": "promote", "path": "projects/viz/app.html"}, member)
        assert not (ws.root / "public/viz/app.html").exists()
        await handle_command(bus, {"type": "admin", "action": "promote", "path": "projects/viz/app.html"}, owner)
        for _ in range(30):
            if (ws.root / "public/viz/app.html").exists():
                break
            await asyncio.sleep(0.05)
        assert ws.read("public/viz/app.html") == "<h1>v1</h1>" and ws.log(1)[0]["meta"]["promoted"] == "public/viz/app.html"
        ws.write("projects/viz/app.html", "<h1>v2</h1>")
        again = ws.promote_plan("projects/viz/app.html")
        assert again["items"][0]["state"] == "changed" and "+<h1>v2</h1>" in again["diff"] and "-<h1>v1</h1>" in again["diff"]
        for bad in ("public/viz/app.html", "notes/hi.md", ""):
            with pytest.raises(WorkspaceError):
                ws.promote_plan(bad or "README.md")

        c = await client_for(bus, auth, member)
        anon = await client_for(bus, auth, None)
        try:
            assert (await anon.get("/pub/viz/app.html")).status == 401
            r = await c.get("/pub/viz/app.html")
            assert r.status == 200 and await r.text() == "<h1>v1</h1>"  # the published version, not the working copy
            csp = r.headers["Content-Security-Policy"]
            assert csp.startswith("sandbox") and "connect-src 'none'" in csp and r.headers["Content-Type"].startswith("text/html")
            assert (await c.get("/pub/missing.html")).status == 404
            assert (await c.get("/pub/../projects/viz/app.html")).status in (400, 404)
            assert (await c.get("/pub/%2e%2e/projects/viz/app.html")).status == 404
        finally:
            await c.close()
            await anon.close()

    run(go())


def test_theo_cannot_write_into_public(tmp_path):
    bus, _ = rig(tmp_path)
    reg = build_default_registry()
    ctx = ToolContext(bot=NS(workspace=bus.workspace), level=Level.TRUSTED)
    out = asyncio.run(reg.execute("fs_write", {"path": "public/evil.html", "content": "x"}, ctx))
    assert "only changed by the owner" in out and not (bus.workspace.root / "public/evil.html").exists()
    assert "only changed by the owner" in asyncio.run(reg.execute("fs_delete", {"path": "public"}, ctx))


def test_windows_bound_to_files_follow_them(tmp_path):
    bus, _ = rig(tmp_path)
    q = bus.subscribe(1)
    win = bus.file_window("projects/viz/app.html", "Visualizer")
    assert win["kind"] == "file" and win["body"] == "<h1>v1</h1>" and win["data"]["path"] == "projects/viz/app.html"
    assert bus.file_window("projects/viz/app.html", "Visualizer")["id"] == win["id"]  # same file, same window
    while not q.empty():
        q.get_nowait()
    bus.workspace.write("projects/viz/app.html", "<h1>v2</h1>")  # she edits it: the window updates by itself
    cur = next(w for w in bus.snapshot(1)["desk"] if w["id"] == win["id"])
    assert cur["body"] == "<h1>v2</h1>"
    kinds = []
    while not q.empty():
        kinds.append(q.get_nowait()["type"])
    assert "window" in kinds and "fs" in kinds
    bus.workspace.write("notes/unrelated.md", "x")
    assert next(w for w in bus.snapshot(1)["desk"] if w["id"] == win["id"])["body"] == "<h1>v2</h1>"
    bus.workspace.move("projects/viz/app.html", "projects/viz/index.html")  # rename: the binding follows
    cur = next(w for w in bus.snapshot(1)["desk"] if w["id"] == win["id"])
    assert cur["data"]["path"] == "projects/viz/index.html" and cur["body"] == "<h1>v2</h1>" and not cur["data"].get("missing")
    bus.workspace.delete("projects/viz/index.html")
    cur = next(w for w in bus.snapshot(1)["desk"] if w["id"] == win["id"])
    assert cur["data"]["missing"] and "not there" in cur["body"]


def test_hud_compose_can_show_a_file(tmp_path):
    bus, _ = rig(tmp_path)
    reg = build_default_registry()
    ctx = ToolContext(bot=NS(hud=bus, workspace=bus.workspace), level=Level.TRUSTED)
    out = asyncio.run(reg.execute("hud_compose", {"title": "Viz", "path": "projects/viz/app.html", "key": "viz"}, ctx))
    assert "updates when the file does" in out
    assert any(w["kind"] == "file" and w["key"] == "viz" for w in bus.snapshot(1)["desk"])


def test_file_window_survives_a_restart_and_shows_the_file_as_it_is_now(tmp_path):
    desk = tmp_path / "desk.json"
    bus = HudBus(str(desk))
    bus.workspace = Workspace(tmp_path / "pc")
    bus.workspace.write("projects/a.txt", "old")
    bus.file_window("projects/a.txt")
    bus.workspace.write("projects/a.txt", "new while the bot was off")
    again = HudBus(str(desk))
    again.workspace = bus.workspace
    again.files_changed("write", "*")
    assert next(w for w in again.snapshot(1)["desk"] if w["kind"] == "file")["body"] == "new while the bot was off"


def test_pacer_telemetry_only_reaches_admins_and_only_on_change(tmp_path):
    bus, _ = rig(tmp_path)
    pacer = LLMPacer(sleep=lambda s: None)
    bus.pacer = pacer
    admin_q, user_q = bus.subscribe(1, admin=True), bus.subscribe(1, admin=False)
    bus.pacer_stats()
    bus.pacer_stats()  # unchanged: silent
    assert [e["type"] for e in iter(lambda: admin_q.get_nowait() if not admin_q.empty() else None, None)] == ["pacer"] and user_q.empty()
    pacer.done(pacer.acquire(3000), {"total_tokens": 3000}, 1.0)
    bus.pacer_stats()
    assert admin_q.get_nowait()["data"]["tpm_used"] == 3000
    assert "pacer" in bus.snapshot(1, admin=True) and "pacer" not in bus.snapshot(1, admin=False)
