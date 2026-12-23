"""Theo's disk: one jailed directory, versioned with git.

Git is the snapshot store: every snapshot is a commit, so the folder is also a filesystem history with
diffs and replay. There is no custom virtual filesystem; the jail is path discipline:

* every path is relative to the root (a leading ``/`` just means "the root"), no ``..``, no NUL, no ``.git``
* no component may be a symlink, and the resolved path must stay under the root
* per-file, total-size and file-count caps stop a runaway loop from filling the disk
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

log = logging.getLogger("theo.computer")

FILE_CAP = 256 * 1024
TOTAL_CAP = 50 * 1024 * 1024
MAX_FILES = 5000
_REV = re.compile(r"^(?:[0-9a-fA-F]{4,40}|HEAD(?:~\d{1,4})?)$")
SEED = """\
# My computer

This is my own machine. Nobody else is in here unless I let them in.

- `projects/`: things I'm building. If I'm in the middle of something, it lives here and I pick it up next time.
- `notes/`: thoughts, plans, things I want to remember that aren't tied to a project.
- `public/`: what the owner has chosen to publish from my projects. I can't write here myself; the owner promotes things.
- `scratch/`: throwaway space. It isn't saved in history, so don't keep anything precious there.

I can list, read, write and append files, and everything I save is kept in history, so I can look back at what
I changed and when. I can run small JavaScript programs and WebAssembly modules (they get this folder, no internet,
and a short time limit). Every real change gets saved at the end of my free time with a note about what I was doing.

Be kind to the disk: small files, a clear name, a README in each project.
"""


class WorkspaceError(Exception):
    """A request the workspace refuses; the message is written for the model to read and adjust."""


class Workspace:
    def __init__(self, root: str | os.PathLike, *, file_cap: int = FILE_CAP, total_cap: int = TOTAL_CAP,
                 max_files: int = MAX_FILES, git_bin: str | None = None) -> None:
        self.root = Path(root).expanduser().resolve()
        self.file_cap, self.total_cap, self.max_files = file_cap, total_cap, max_files
        self.git_bin = git_bin or shutil.which("git")
        self._lock = threading.RLock()
        self._commits = 0
        self.on_change: list = []   # callbacks (event, path, extra) after files change; the HUD uses it to refresh bound windows
        self.root.mkdir(parents=True, exist_ok=True)
        self._boot()

    # ------------------------------------------------------------------ git

    def _git(self, *args: str, check: bool = True, text: bool = True) -> subprocess.CompletedProcess:
        if not self.git_bin:
            raise WorkspaceError("git is not installed on this machine, so history is unavailable.")
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_TERMINAL_PROMPT": "0"}
        r = subprocess.run([self.git_bin, "-C", str(self.root), *args], capture_output=True, text=text, env=env, timeout=30)
        if check and r.returncode != 0:
            raise WorkspaceError(f"git {args[0]} failed: {(r.stderr or '').strip()[:300]}")
        return r

    @property
    def has_git(self) -> bool:
        return bool(self.git_bin)

    def _boot(self) -> None:
        fresh = not (self.root / ".git").exists()
        if fresh and self.git_bin:
            self._git("init", "-q", "-b", "main")
            self._git("config", "user.name", "Theo")
            self._git("config", "user.email", "theo@localhost")
            self._git("config", "commit.gpgsign", "false")
            self._git("config", "gc.auto", "256")
        for d in ("projects", "notes", "scratch", "public"):
            (self.root / d).mkdir(exist_ok=True)
        ignore = self.root / ".gitignore"
        if not ignore.exists():
            ignore.write_text("scratch/\n", "utf-8")
        readme = self.root / "README.md"
        if not readme.exists():
            readme.write_text(SEED, "utf-8")
        if fresh and self.git_bin:
            self.snapshot("boot", {"note": "first start"})

    # ------------------------------------------------------------------ the jail

    def resolve(self, rel: str, *, must_exist: bool = False) -> Path:
        """Turn a path Theo wrote into a real path inside the root, or refuse with a reason."""
        if not isinstance(rel, str) or "\x00" in rel:
            raise WorkspaceError("That isn't a usable path.")
        parts = [p for p in rel.replace("\\", "/").split("/") if p not in ("", ".")]
        if any(p == ".." for p in parts):
            raise WorkspaceError("Paths can't use '..': everything lives under your own folder.")
        if any(p.lower() == ".git" for p in parts):
            raise WorkspaceError("That folder is the history itself; use computer_log to look at it.")
        if len(rel) > 300 or len(parts) > 12:
            raise WorkspaceError("That path is too long or too deep.")
        cur = self.root
        for p in parts:
            cur = cur / p
            if cur.is_symlink():
                raise WorkspaceError("Links aren't allowed in here.")
        full = cur.resolve()
        if full != self.root and not full.is_relative_to(self.root):
            raise WorkspaceError("That path leaves your folder.")
        if must_exist and not full.exists():
            raise WorkspaceError(f"There is no '{rel}'.")
        return full

    def rel(self, p: Path) -> str:
        r = p.resolve().relative_to(self.root).as_posix()
        return "" if r == "." else r

    # ------------------------------------------------------------------ usage

    def usage(self) -> tuple[int, int]:
        """(bytes, file count) under the root, history excluded."""
        total = files = 0
        for base, dirs, names in os.walk(self.root):
            if ".git" in dirs:
                dirs.remove(".git")
            for n in names:
                files += 1
                try:
                    total += os.lstat(os.path.join(base, n)).st_size
                except OSError:
                    pass
        return total, files

    def notify(self, event: str = "write", path: str = "*", extra: str = "") -> None:
        for cb in list(self.on_change):
            try:
                cb(event, path, extra)
            except Exception:  # noqa: BLE001 - a broken listener must never break a file operation
                log.exception("workspace listener failed")

    @staticmethod
    def is_public(rel: str) -> bool:
        return rel == "public" or rel.startswith("public/")

    # ------------------------------------------------------------------ operations

    def list(self, path: str = "") -> list[dict]:
        d = self.resolve(path, must_exist=True)
        if not d.is_dir():
            raise WorkspaceError(f"'{path}' is a file, not a folder.")
        out = []
        for e in sorted(d.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            if e.name == ".git" or e.is_symlink():
                continue
            st = e.stat()
            out.append({"name": e.name, "path": self.rel(e), "type": "dir" if e.is_dir() else "file",
                        "size": 0 if e.is_dir() else st.st_size, "mtime": st.st_mtime})
        return out

    def tree(self, path: str = "", depth: int = 3) -> list[dict]:
        rows = []
        for e in self.list(path):
            if e["type"] == "dir" and depth > 1:
                e["children"] = self.tree(e["path"], depth - 1)
            rows.append(e)
        return rows

    def read(self, path: str, rev: str | None = None, limit: int | None = None) -> str:
        if rev:
            return self.file_at(rev, path)[: limit or self.file_cap]
        f = self.resolve(path, must_exist=True)
        if f.is_dir():
            raise WorkspaceError(f"'{path}' is a folder; use fs_list.")
        data = f.read_bytes()[: limit or self.file_cap]
        return data.decode("utf-8", errors="replace")

    def _check_write(self, f: Path, new_size: int, old_size: int) -> None:
        if new_size > self.file_cap:
            raise WorkspaceError(f"That file would be {new_size // 1024} KB; the limit is {self.file_cap // 1024} KB. Split it up.")
        total, files = self.usage()
        if total - old_size + new_size > self.total_cap:
            raise WorkspaceError("Your disk is full. Delete something you don't need first.")
        if not f.exists() and files + 1 > self.max_files:
            raise WorkspaceError(f"Too many files ({self.max_files}). Tidy up before making more.")

    def _put(self, f: Path, data: bytes) -> None:
        f.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, f)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _guard_public(self, f: Path, *, owner: bool = False) -> None:
        """public/ is what the owner has published; Theo's own tools never write there (promotion does)."""
        if not owner and self.is_public(self.rel(f)):
            raise WorkspaceError("public/ is only changed by the owner promoting something. Work in projects/ instead.")

    def write(self, path: str, content: str) -> int:
        with self._lock:
            f = self.resolve(path)
            if f == self.root or f.is_dir():
                raise WorkspaceError("That's a folder; give a file name.")
            data = content.encode("utf-8")
            self._guard_public(f)
            self._check_write(f, len(data), f.stat().st_size if f.exists() else 0)
            self._put(f, data)
        self.notify("write", self.rel(f))
        return len(data)

    def append(self, path: str, content: str) -> int:
        with self._lock:
            f = self.resolve(path)
            if f.is_dir():
                raise WorkspaceError("That's a folder; give a file name.")
            old = f.read_bytes() if f.exists() else b""
            data = old + content.encode("utf-8")
            self._guard_public(f)
            self._check_write(f, len(data), len(old))
            self._put(f, data)
        self.notify("write", self.rel(f))
        return len(data)

    def delete(self, path: str, recursive: bool = False) -> None:
        with self._lock:
            f = self.resolve(path, must_exist=True)
            if f == self.root:
                raise WorkspaceError("You can't delete your whole computer.")
            if f.is_dir():
                if any(f.iterdir()) and not recursive:
                    raise WorkspaceError("That folder isn't empty. Say recursive to remove it with everything inside.")
                self._guard_public(f)
                shutil.rmtree(f)
            else:
                self._guard_public(f)
                f.unlink()
        self.notify("delete", path.strip("/"))

    def move(self, src: str, dst: str) -> None:
        with self._lock:
            a, b = self.resolve(src, must_exist=True), self.resolve(dst)
            if a == self.root or b == self.root:
                raise WorkspaceError("Can't move the root.")
            if b.exists():
                raise WorkspaceError(f"'{dst}' already exists.")
            if b.is_relative_to(a):
                raise WorkspaceError("Can't move a folder into itself.")
            self._guard_public(a)
            self._guard_public(b)
            b.parent.mkdir(parents=True, exist_ok=True)
            a.rename(b)
        self.notify("move", self.rel(a) if a.exists() else src.strip("/"), self.rel(b))

    # ------------------------------------------------------------------ promotion (owner only; the caller checks)

    def promote_plan(self, path: str) -> dict:
        """What promoting ``path`` would do: the destination and a diff against whatever is published there now."""
        src = self.resolve(path, must_exist=True)
        rel = self.rel(src)
        if self.is_public(rel) or not rel:
            raise WorkspaceError("That is already public (or is the whole computer).")
        if not (rel == "projects" or rel.startswith("projects/")):
            raise WorkspaceError("Only things in projects/ can be promoted.")
        dest_rel = "public/" + (rel[len("projects/"):] if rel.startswith("projects/") else rel)
        files = [src] if src.is_file() else sorted(p for p in src.rglob("*") if p.is_file() and not p.is_symlink())
        if len(files) > 200:
            raise WorkspaceError("Too many files to promote at once (200).")
        items, total = [], 0
        for f in files:
            sub = "" if src.is_file() else f.relative_to(src).as_posix()
            target = dest_rel if src.is_file() else f"{dest_rel}/{sub}"
            new = f.read_bytes()
            total += len(new)
            old = (self.root / target).read_bytes() if (self.root / target).is_file() else None
            items.append({"from": self.rel(f), "to": target, "size": len(new), "state": "new" if old is None else "same" if old == new else "changed"})
        diff = ""
        if self.git_bin:
            import difflib
            for it in items:
                if it["state"] == "changed":
                    a = (self.root / it["to"]).read_text("utf-8", errors="replace").splitlines(True)
                    b = (self.root / it["from"]).read_text("utf-8", errors="replace").splitlines(True)
                    diff += "".join(difflib.unified_diff(a, b, "public/" + it["to"][7:], it["from"], n=2))
        return {"source": rel, "dest": dest_rel, "items": items, "bytes": total, "diff": diff[:20000]}

    def promote(self, path: str, by: str = "owner") -> dict:
        plan = self.promote_plan(path)
        with self._lock:
            for it in plan["items"]:
                if it["state"] == "same":
                    continue
                dst = self.resolve(it["to"])
                self._check_write(dst, it["size"], dst.stat().st_size if dst.exists() else 0)
                self._put(dst, (self.root / it["from"]).read_bytes())
            rev = self.snapshot(f"promote {plan['source']}", {"by": by, "promoted": plan["dest"], "files": len(plan["items"])})
        self.notify("write", plan["dest"])
        return {**plan, "rev": rev}

    def public_file(self, rel: str) -> Path:
        """A file under public/ for serving, or WorkspaceError."""
        f = self.resolve("public/" + rel.strip("/"), must_exist=True)
        if not f.is_file():
            raise WorkspaceError("not a file")
        return f

    # ------------------------------------------------------------------ history

    def snapshot(self, reason: str, metadata: dict | None = None) -> str | None:
        """Commit everything that changed. Returns the short hash, or None when nothing changed (or no git)."""
        if not self.git_bin:
            return None
        with self._lock:
            self._git("add", "-A")
            if self._git("diff", "--cached", "--quiet", check=False).returncode == 0 and self._git("rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0:
                return None
            subject = re.sub(r"\s+", " ", reason).strip()[:72] or "snapshot"
            body = json.dumps(metadata or {}, ensure_ascii=False, sort_keys=True, default=str)
            msg = f"{subject}\n\n{body}\n"
            self._git("commit", "-q", "--allow-empty-message", "-m", msg)
            self._commits += 1
            if self._commits % 100 == 0:
                self._git("gc", "--auto", "-q", check=False)
            return self._git("rev-parse", "--short", "HEAD").stdout.strip()

    def log(self, n: int = 10, path: str | None = None) -> list[dict]:
        if not self.git_bin or self._git("rev-parse", "--verify", "-q", "HEAD", check=False).returncode != 0:
            return []
        args = ["log", f"-{max(1, min(n, 100))}", "--format=%h%x1f%ct%x1f%s%x1f%b%x1e"]
        if path:
            args += ["--", self.rel(self.resolve(path))]
        out = self._git(*args).stdout
        rows = []
        for rec in out.split("\x1e"):
            rec = rec.strip("\n")
            if not rec:
                continue
            h, ts, subject, body = (rec.split("\x1f") + ["", "", "", ""])[:4]
            try:
                meta = json.loads(body.strip() or "{}")
            except ValueError:
                meta = {}
            rows.append({"rev": h, "ts": int(ts or 0), "subject": subject, "meta": meta})
        return rows

    @staticmethod
    def _rev(rev: str) -> str:
        if not isinstance(rev, str) or not _REV.match(rev):
            raise WorkspaceError("A revision is a short commit id from computer_log, or HEAD~1 and so on.")
        return rev

    def file_at(self, rev: str, path: str) -> str:
        rel = self.rel(self.resolve(path))
        r = self._git("show", f"{self._rev(rev)}:{rel}", check=False)
        if r.returncode != 0:
            raise WorkspaceError(f"'{path}' didn't exist at {rev}.")
        return r.stdout

    def diff(self, a: str, b: str = "HEAD", path: str | None = None, limit: int = 20000) -> str:
        args = ["diff", "--no-color", "--unified=3", self._rev(a), self._rev(b)]
        if path:
            args += ["--", self.rel(self.resolve(path))]
        return self._git(*args).stdout[:limit]

    def changed(self) -> list[str]:
        """Paths changed since the last snapshot (for status)."""
        if not self.git_bin:
            return []
        out = self._git("status", "--porcelain", "-uall", check=False).stdout
        return [line[3:] for line in out.splitlines() if line[3:]]

    def status(self) -> dict:
        total, files = self.usage()
        last = (self.log(1) or [None])[0]
        return {"root": str(self.root), "bytes": total, "files": files, "byte_cap": self.total_cap, "file_cap": self.max_files,
                "unsaved": len(self.changed()), "last_snapshot": last, "git": self.has_git}

    def recent_files(self, under: str = "projects", n: int = 5) -> list[dict]:
        """Most recently touched files under a folder, newest first."""
        try:
            base = self.resolve(under, must_exist=True)
        except WorkspaceError:
            return []
        rows = []
        for dp, dirs, names in os.walk(base):
            for nme in names:
                p = Path(dp) / nme
                if p.is_symlink() or nme.startswith(".tmp-"):
                    continue
                try:
                    rows.append({"path": self.rel(p), "mtime": p.stat().st_mtime, "size": p.stat().st_size})
                except OSError:
                    pass
        return sorted(rows, key=lambda r: -r["mtime"])[:n]


def open_workspace(path: str, **kw) -> Workspace | None:
    """Open the workspace, or return None (with a warning) when the folder can't be used."""
    try:
        return Workspace(path, **kw)
    except OSError as exc:
        fallback = Path.cwd() / "workspace"
        log.warning("workspace %s is not usable (%s); using %s instead", path, exc, fallback)
        try:
            return Workspace(fallback, **kw)
        except OSError as exc2:
            log.error("no usable workspace: %s", exc2)
            return None
