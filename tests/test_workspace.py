import asyncio
import os
from types import SimpleNamespace as NS

import pytest

from theo.access import Level
from theo.computer.workspace import Workspace, WorkspaceError, open_workspace
from theo.llm.tools import ToolContext, build_default_registry


@pytest.fixture
def ws(tmp_path):
    return Workspace(tmp_path / "ws", file_cap=2000, total_cap=10000, max_files=40)


def test_first_boot_seeds_a_readme_and_a_commit(ws):
    assert "My computer" in ws.read("README.md")
    assert {"projects", "notes", "scratch"} <= {e["name"] for e in ws.list("")}
    assert ws.log(5)[0]["subject"] == "boot"
    assert ws.snapshot("nothing changed") is None


def test_jail_refuses_every_way_out(ws, tmp_path):
    (tmp_path / "outside.txt").write_text("secret")
    for bad in ["../outside.txt", "projects/../../outside.txt", "a/../../x", ".git/config", "projects/.git/x", "x\x00y", "a/" * 20 + "f"]:
        with pytest.raises(WorkspaceError):
            ws.write(bad, "x")
    # a leading slash is just "the root", not the host's root
    ws.write("/etc/passwd", "mine")
    assert ws.read("etc/passwd") == "mine" and (ws.root / "etc/passwd").exists()
    # symlinks (file or folder) are never followed
    os.symlink(tmp_path / "outside.txt", ws.root / "link.txt")
    os.symlink(tmp_path, ws.root / "linkdir")
    with pytest.raises(WorkspaceError):
        ws.read("link.txt")
    with pytest.raises(WorkspaceError):
        ws.write("linkdir/evil.txt", "x")
    assert not (tmp_path / "evil.txt").exists()
    assert "link.txt" not in [e["name"] for e in ws.list("")]


def test_quotas(tmp_path):
    ws = Workspace(tmp_path / "q", file_cap=2000, total_cap=9000, max_files=8)
    base_bytes, base_files = ws.usage()
    with pytest.raises(WorkspaceError, match="limit"):
        ws.write("big.txt", "x" * 2001)
    ws.write("a.txt", "x" * 1500)
    with pytest.raises(WorkspaceError, match="limit"):
        ws.append("a.txt", "y" * 600)
    ws.write("a.txt", "x" * 100)  # replacing frees its old size
    ws.total_cap = ws.usage()[0] + 1500
    ws.write("b.txt", "x" * 1500)
    with pytest.raises(WorkspaceError, match="disk is full"):
        ws.write("c.txt", "x" * 10)
    ws.delete("b.txt")
    for i in range(8 - ws.usage()[1]):
        ws.write(f"n{i}", "x")
    with pytest.raises(WorkspaceError, match="Too many files"):
        ws.write("one-more", "x")


def test_file_operations(ws):
    ws.write("projects/p/app.js", "console.log(1)\n")
    ws.append("projects/p/app.js", "console.log(2)\n")
    assert ws.read("projects/p/app.js").count("console") == 2
    ws.move("projects/p", "projects/q")
    assert ws.rel(ws.resolve("projects/q/app.js")) == "projects/q/app.js"
    with pytest.raises(WorkspaceError):
        ws.move("projects/q", "projects/q/inner")
    with pytest.raises(WorkspaceError, match="isn.t empty"):
        ws.delete("projects/q")
    ws.delete("projects/q", recursive=True)
    with pytest.raises(WorkspaceError):
        ws.read("projects/q/app.js")
    with pytest.raises(WorkspaceError):
        ws.delete("")


def test_one_snapshot_one_commit_with_metadata_and_diffs(ws):
    ws.write("notes/a.md", "one\n")
    r1 = ws.snapshot("first", {"urge": "build", "pacing": {"tpm_used": 1200}})
    ws.write("notes/a.md", "one\ntwo\n")
    r2 = ws.snapshot("second", {"urge": "continue"})
    assert r1 and r2 and r1 != r2
    log = ws.log(3)
    assert [r["subject"] for r in log[:2]] == ["second", "first"]
    assert log[1]["meta"]["pacing"]["tpm_used"] == 1200
    d = ws.diff(r1, r2)
    assert "+two" in d and "-one" not in d
    assert ws.file_at(r1, "notes/a.md") == "one\n" and ws.read("notes/a.md", rev=r1) == "one\n"
    assert ws.log(5, "notes/a.md")[0]["subject"] == "second"
    with pytest.raises(WorkspaceError):
        ws.diff("--output=/tmp/x", "HEAD")  # revisions are validated, not passed through
    with pytest.raises(WorkspaceError):
        ws.file_at(r1, "nope.txt")


def test_scratch_is_not_versioned_and_status_counts_unsaved(ws):
    ws.write("scratch/tmp.txt", "x")
    assert ws.snapshot("scratch only") is None
    ws.write("notes/n.md", "hi")
    assert "notes/n.md" in ws.changed() and ws.status()["unsaved"] >= 1
    ws.snapshot("saved")
    assert ws.status()["unsaved"] == 0 and ws.status()["last_snapshot"]["subject"] == "saved"


def test_recent_files_newest_first(ws):
    ws.write("projects/old/a.txt", "a")
    os.utime(ws.root / "projects/old/a.txt", (1, 1))
    ws.write("projects/new/b.txt", "b")
    assert [r["path"] for r in ws.recent_files()][0] == "projects/new/b.txt"


def test_unusable_root_falls_back(tmp_path, monkeypatch):
    f = tmp_path / "afile"
    f.write_text("x")
    monkeypatch.chdir(tmp_path)
    got = open_workspace(str(f / "sub"))  # a path under a regular file cannot be made
    assert got is not None and got.root == (tmp_path / "workspace").resolve()


def test_tools_work_through_the_registry(ws):
    reg = build_default_registry()
    ctx = ToolContext(bot=NS(workspace=ws), level=Level.TRUSTED)

    def call(name, **a):
        return asyncio.run(reg.execute(name, a, ctx))

    assert "Saved projects/t/a.md" in call("fs_write", path="projects/t/a.md", content="hello")
    assert "hello" in call("fs_read", path="projects/t/a.md")
    assert "projects/t/a.md" in call("fs_list", path="projects/t")
    assert "leaves your folder" in call("fs_read", path="/../../etc/passwd") or "can't use '..'" in call("fs_read", path="../../etc/passwd")
    assert "Saved as" in call("computer_snapshot", reason="tool test")
    assert "tool test" in call("computer_log")
    assert "unsaved" in call("computer_status")
    no_pc = ToolContext(bot=NS(), level=Level.TRUSTED)
    assert "isn't switched on" in asyncio.run(reg.execute("fs_list", {}, no_pc))


def test_fs_tools_tree_and_folder_read(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from theo.computer.workspace import Workspace
    from theo.computer.tools import register
    from theo.llm.tools import ToolRegistry
    ws = Workspace(tmp_path / "w")
    ws.write("projects/a/notes.md", "hi")
    reg = ToolRegistry(); register(reg)
    ctx = SimpleNamespace(bot=SimpleNamespace(workspace=ws), level=5)
    lst = asyncio.run(reg.execute("fs_list", {}, ctx))
    assert "projects/a/notes.md" in lst
    rd = asyncio.run(reg.execute("fs_read", {"path": "projects"}, ctx))
    assert "projects/a/notes.md" in rd
