"""Everything Theo keeps about herself, in one SQLite file (easy to inspect and export for research)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path


class LifeStore:
    def __init__(self, path: str) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS journal(id INTEGER PRIMARY KEY, ts REAL, kind TEXT, text TEXT);
                CREATE TABLE IF NOT EXISTS interests(name TEXT PRIMARY KEY, weight REAL, added REAL, last REAL);
                CREATE TABLE IF NOT EXISTS goals(id INTEGER PRIMARY KEY, text TEXT, status TEXT, ts REAL, done REAL);
                CREATE TABLE IF NOT EXISTS tells(id INTEGER PRIMARY KEY, text TEXT, ts REAL, told INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS episodes(id INTEGER PRIMARY KEY, ts REAL, urge TEXT, tools TEXT,
                                                    reflection TEXT, seconds REAL, ok INTEGER, mood TEXT);
                CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
                CREATE TABLE IF NOT EXISTS gaps(id INTEGER PRIMARY KEY, text TEXT, status TEXT DEFAULT 'open',
                                                ts REAL, tries INTEGER DEFAULT 0, answer TEXT DEFAULT '');
                CREATE TABLE IF NOT EXISTS seen(id INTEGER PRIMARY KEY, kind TEXT, key TEXT, ts REAL);
                """
            )

    def _run(self, sql: str, args: tuple = ()):
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    def _all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    # journal
    def journal(self, text: str, kind: str = "thought") -> int:
        return self._run("INSERT INTO journal(ts,kind,text) VALUES(?,?,?)", (time.time(), kind, text.strip()[:1500])).lastrowid

    def recent_journal(self, n: int = 5) -> list[dict]:
        return list(reversed(self._all("SELECT * FROM journal ORDER BY id DESC LIMIT ?", (n,))))

    # what she has already looked at, so she does not do the same thing again
    def saw(self, kind: str, key: str) -> None:
        self._run("INSERT INTO seen(kind,key,ts) VALUES(?,?,?)", (kind, key.strip().lower()[:300], time.time()))

    def recent_seen(self, kind: str, n: int = 12, hours: float = 72.0) -> list[str]:
        rows = self._all("SELECT key FROM seen WHERE kind=? AND ts>=? ORDER BY id DESC LIMIT ?", (kind, time.time() - hours * 3600, n))
        return [r["key"] for r in rows]

    def recent_urges(self, n: int = 4) -> list[str]:
        return [r["urge"] for r in self._all("SELECT urge FROM episodes ORDER BY id DESC LIMIT ?", (n,))]

    # interests
    def add_interest(self, name: str) -> str:
        """Add (or strengthen) an interest. Near-duplicates ("apple music replay 2026" vs "... features") merge
        into the existing one; long phrases are shortened. Returns the stored name."""
        name = " ".join(name.strip().lower().split())
        name = " ".join(name.split()[:5])[:40]
        if not name:
            return ""
        now = time.time()
        words = set(name.split())
        for row in self._all("SELECT name FROM interests"):
            other = set(row["name"].split())
            if words and other and len(words & other) / min(len(words), len(other)) >= 0.6:
                self._run("UPDATE interests SET weight=weight+0.5,last=? WHERE name=?", (now, row["name"]))
                return row["name"]
        if self._all("SELECT COUNT(*) c FROM interests")[0]["c"] >= 30:
            self._run("DELETE FROM interests WHERE name=(SELECT name FROM interests ORDER BY weight, last LIMIT 1)")
        self._run(
            "INSERT INTO interests(name,weight,added,last) VALUES(?,1,?,?) "
            "ON CONFLICT(name) DO UPDATE SET weight=weight+0.5,last=excluded.last",
            (name, now, now),
        )
        return name

    def interests(self, n: int = 8) -> list[str]:
        return [r["name"] for r in self._all("SELECT name FROM interests ORDER BY weight DESC, last DESC LIMIT ?", (n,))]

    def all_interests(self) -> list[dict]:
        return self._all("SELECT * FROM interests")

    def delete_interest(self, name: str) -> None:
        self._run("DELETE FROM interests WHERE name=?", (name,))

    def set_interest_weight(self, name: str, weight: float) -> None:
        self._run("UPDATE interests SET weight=? WHERE name=?", (weight, name))

    # things she does not understand yet (curiosity comes from these)
    def add_gap(self, text: str) -> int | None:
        text = " ".join((text or "").split())[:160]
        if len(text) < 6:
            return None
        words = set(text.lower().split())
        for g in self._all("SELECT id,text FROM gaps ORDER BY id DESC LIMIT 60"):
            o = set(g["text"].lower().split())
            if words and o and len(words & o) / min(len(words), len(o)) >= 0.6:
                return None  # already known (open or closed): never re-open the same question
        return self._run("INSERT INTO gaps(text,ts) VALUES(?,?)", (text, time.time())).lastrowid

    def open_gaps(self, n: int = 3) -> list[dict]:
        return self._all("SELECT id,text,tries FROM gaps WHERE status='open' AND tries<2 ORDER BY id LIMIT ?", (n,))

    def try_gap(self, gid: int) -> None:
        self._run("UPDATE gaps SET tries=tries+1 WHERE id=?", (gid,))

    def close_gap(self, gid: int, answer: str = "") -> None:
        self._run("UPDATE gaps SET status='closed', answer=? WHERE id=?", (answer[:400], gid))

    # goals
    def add_goal(self, text: str) -> int:
        return self._run("INSERT INTO goals(text,status,ts) VALUES(?, 'open', ?)", (text.strip()[:200], time.time())).lastrowid

    def finish_goal(self, match: str, status: str = "done") -> int:
        match = f"%{match.strip().lower()}%"
        return self._run(
            "UPDATE goals SET status=?, done=? WHERE status='open' AND lower(text) LIKE ?", (status, time.time(), match)
        ).rowcount

    def open_goals(self, n: int = 5) -> list[str]:
        return [r["text"] for r in self._all("SELECT text FROM goals WHERE status='open' ORDER BY id DESC LIMIT ?", (n,))]

    # things she wants to tell people
    def add_tell(self, text: str) -> None:
        self._run("INSERT INTO tells(text,ts) VALUES(?,?)", (text.strip()[:300], time.time()))

    def pending_tells(self, n: int = 3) -> list[dict]:
        return self._all("SELECT id,text FROM tells WHERE told=0 ORDER BY id LIMIT ?", (n,))

    def mark_told(self, ids: list[int]) -> None:
        for i in ids:
            self._run("UPDATE tells SET told=1 WHERE id=?", (i,))

    # episodes (the research record)
    def add_episode(self, urge: str, tools: list[str], reflection: str, seconds: float, ok: bool, mood: str) -> None:
        self._run(
            "INSERT INTO episodes(ts,urge,tools,reflection,seconds,ok,mood) VALUES(?,?,?,?,?,?,?)",
            (time.time(), urge, json.dumps(tools), reflection[:1500], round(seconds, 1), int(ok), mood),
        )

    def episode_count(self, since: float = 0.0) -> int:
        return self._all("SELECT COUNT(*) c FROM episodes WHERE ts>=?", (since,))[0]["c"]

    # small values (drives survive restarts)
    def get(self, k: str, default: str = "") -> str:
        rows = self._all("SELECT v FROM kv WHERE k=?", (k,))
        return rows[0]["v"] if rows else default

    def set(self, k: str, v: str) -> None:
        self._run("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    def prune(self, journal_keep: int = 200, seen_days: float = 14.0) -> dict:
        cut = time.time() - seen_days * 86400
        a = self._run("DELETE FROM seen WHERE ts<?", (cut,)).rowcount
        b = self._run("DELETE FROM journal WHERE id NOT IN (SELECT id FROM journal ORDER BY id DESC LIMIT ?)",
                      (journal_keep,)).rowcount
        return {"seen": a, "journal": b}

    def delete_journal(self, jid: int) -> None:
        self._run("DELETE FROM journal WHERE id=?", (jid,))

    def export(self) -> dict:
        return {
            "journal": self._all("SELECT * FROM journal ORDER BY id"),
            "interests": self._all("SELECT * FROM interests"),
            "goals": self._all("SELECT * FROM goals ORDER BY id"),
            "episodes": self._all("SELECT * FROM episodes ORDER BY id"),
        }

    def close(self) -> None:
        with self._lock:
            self._db.close()
