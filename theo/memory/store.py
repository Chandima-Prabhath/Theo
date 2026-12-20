"""SQLite storage for Theo's memory.

Tables
  entities   people (``user:<discord id>``), groups (``guild:<id>``, ``group:<name>``),
             and anything else worth remembering (``topic:...``)
  facts      one statement about an entity. Never overwritten: a fact that stops being
             true gets ``valid_to`` + ``superseded_by`` (bi-temporal, like Zep/Graphiti), so
             "what was true then" stays answerable and nothing is lost silently.
  episodes   short summaries of conversations ("scenes")
  edges      relations between entities (alex --sibling--> sam, alex --member--> guild)
  rapport    how well Theo knows a person: familiarity, affinity, how they like to be spoken to
  plans      things people said they will do, with optional due dates, for follow-ups
  audit      who/what changed memory and why (everything is attributable)
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

FACT_KINDS = ("identity", "preference", "trait", "event", "plan", "relationship", "knowledge", "boundary", "insight")
VISIBILITIES = ("private", "shared", "public")

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS entities(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  aliases TEXT NOT NULL DEFAULT '[]', created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS facts(
  id INTEGER PRIMARY KEY, subject INTEGER NOT NULL REFERENCES entities(id),
  kind TEXT NOT NULL, text TEXT NOT NULL, object INTEGER REFERENCES entities(id),
  importance REAL NOT NULL DEFAULT 0.5, confidence REAL NOT NULL DEFAULT 0.7,
  visibility TEXT NOT NULL DEFAULT 'shared', source TEXT NOT NULL DEFAULT 'conversation',
  episode INTEGER, valid_from REAL NOT NULL, valid_to REAL, superseded_by INTEGER, end_reason TEXT,
  created REAL NOT NULL, last_seen REAL NOT NULL, last_access REAL, access_count INTEGER NOT NULL DEFAULT 0,
  archived INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS facts_subject ON facts(subject, valid_to, archived);
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(text, content='facts', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
  INSERT INTO facts_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
  INSERT INTO facts_fts(facts_fts, rowid, text) VALUES('delete', old.id, old.text); END;
CREATE TRIGGER IF NOT EXISTS facts_au AFTER UPDATE OF text ON facts BEGIN
  INSERT INTO facts_fts(facts_fts, rowid, text) VALUES('delete', old.id, old.text);
  INSERT INTO facts_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TABLE IF NOT EXISTS episodes(
  id INTEGER PRIMARY KEY, guild INTEGER, started REAL NOT NULL, ended REAL NOT NULL,
  participants TEXT NOT NULL DEFAULT '[]', summary TEXT NOT NULL, importance REAL NOT NULL DEFAULT 0.4);
CREATE TABLE IF NOT EXISTS edges(
  id INTEGER PRIMARY KEY, a INTEGER NOT NULL REFERENCES entities(id), b INTEGER NOT NULL REFERENCES entities(id),
  type TEXT NOT NULL, strength REAL NOT NULL DEFAULT 0.5, note TEXT NOT NULL DEFAULT '',
  valid_from REAL NOT NULL, valid_to REAL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS edges_a ON edges(a, valid_to); CREATE INDEX IF NOT EXISTS edges_b ON edges(b, valid_to);
CREATE TABLE IF NOT EXISTS rapport(
  entity INTEGER PRIMARY KEY REFERENCES entities(id), familiarity REAL NOT NULL DEFAULT 0,
  affinity REAL NOT NULL DEFAULT 0, interactions INTEGER NOT NULL DEFAULT 0, first_met REAL NOT NULL,
  last_seen REAL NOT NULL, style TEXT NOT NULL DEFAULT '', nickname TEXT NOT NULL DEFAULT '',
  last_greeted REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS plans(
  id INTEGER PRIMARY KEY, entity INTEGER NOT NULL REFERENCES entities(id), text TEXT NOT NULL,
  due REAL, created REAL NOT NULL, done INTEGER NOT NULL DEFAULT 0, followed_up INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
  target TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
"""

_WORD = re.compile(r"[^\W_]{3,}", re.UNICODE)
STOP = frozenset(
    "the and for that this with you your are was were have has had not but what when where who how why "
    "can could would should will just like about from they them their there then than into out now "
    "tell say said does did get got going want know think really very also some any all one two "
    "theo please okay yeah yes".split()
)


def terms(text: str, limit: int = 12) -> list[str]:
    seen: list[str] = []
    for w in _WORD.findall((text or "").lower()):
        if w not in STOP and w not in seen:
            seen.append(w)
    return seen[:limit]


def fts_query(text: str) -> str:
    """Safe FTS5 query: quoted prefix terms joined with OR (noisy transcripts rarely match exactly)."""
    return " OR ".join(f'"{t}"*' for t in terms(text))


def jaccard(a: str, b: str) -> float:
    sa, sb = set(terms(a, 50)), set(terms(b, 50))
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


@dataclass
class Fact:
    id: int
    subject: int
    kind: str
    text: str
    importance: float
    confidence: float
    visibility: str
    valid_from: float
    valid_to: float | None
    last_seen: float
    access_count: int
    created: float
    source: str = "conversation"
    subject_name: str = ""
    object: int | None = None
    superseded_by: int | None = None
    score: float = 0.0
    extra: dict = field(default_factory=dict)


class MemoryStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---------------------------------------------------------------- utils

    def _q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _x(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur.lastrowid or cur.rowcount

    def audit(self, actor: str, action: str, target: str, detail: str = "") -> None:
        self._x("INSERT INTO audit(ts,actor,action,target,detail) VALUES(?,?,?,?,?)",
                (time.time(), actor, action, target, detail[:500]))

    def audit_log(self, limit: int = 20) -> list[sqlite3.Row]:
        return self._q("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))

    def get_meta(self, key: str, default: str = "") -> str:
        rows = self._q("SELECT value FROM meta WHERE key=?", (key,))
        return rows[0][0] if rows else default

    def set_meta(self, key: str, value: str) -> None:
        self._x("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    # ------------------------------------------------------------- entities

    def entity(self, kind: str, key: str, name: str) -> int:
        """Get or create an entity, keeping its display name current."""
        with self._lock:
            row = self._db.execute("SELECT id, name FROM entities WHERE key=?", (key,)).fetchone()
            if row:
                if name and row["name"] != name:
                    aliases = set(json.loads(self._db.execute("SELECT aliases FROM entities WHERE id=?", (row["id"],)).fetchone()[0]))
                    aliases.add(row["name"])
                    self._db.execute("UPDATE entities SET name=?, aliases=? WHERE id=?",
                                     (name, json.dumps(sorted(aliases))[:500], row["id"]))
                    self._db.commit()
                return row["id"]
            cur = self._db.execute("INSERT INTO entities(kind,key,name,created) VALUES(?,?,?,?)",
                                   (kind, key, name or key, time.time()))
            self._db.commit()
            return cur.lastrowid

    def entity_by_key(self, key: str) -> sqlite3.Row | None:
        rows = self._q("SELECT * FROM entities WHERE key=?", (key,))
        return rows[0] if rows else None

    def entity_row(self, entity_id: int) -> sqlite3.Row | None:
        rows = self._q("SELECT * FROM entities WHERE id=?", (entity_id,))
        return rows[0] if rows else None

    def find_entities(self, name: str, kind: str | None = None) -> list[sqlite3.Row]:
        """Entities whose name, alias or nickname matches ``name`` (case-insensitive, exact word)."""
        n = (name or "").strip().lower()
        if not n:
            return []
        out = []
        for row in self._q("SELECT e.*, COALESCE(r.nickname,'') AS nickname FROM entities e "
                           "LEFT JOIN rapport r ON r.entity=e.id" + (" WHERE e.kind=?" if kind else ""),
                           (kind,) if kind else ()):
            names = {row["name"].lower(), row["nickname"].lower(), *[a.lower() for a in json.loads(row["aliases"])]}
            if n in names:
                out.append(row)
        return out

    # ---------------------------------------------------------------- facts

    def _fact(self, row: sqlite3.Row) -> Fact:
        return Fact(id=row["id"], subject=row["subject"], kind=row["kind"], text=row["text"],
                    importance=row["importance"], confidence=row["confidence"], visibility=row["visibility"],
                    valid_from=row["valid_from"], valid_to=row["valid_to"], last_seen=row["last_seen"],
                    access_count=row["access_count"], created=row["created"], source=row["source"],
                    object=row["object"], superseded_by=row["superseded_by"],
                    subject_name=row["sname"] if "sname" in row.keys() else "")

    def add_fact(self, subject: int, text: str, *, kind: str = "knowledge", importance: float = 0.5,
                 confidence: float = 0.7, visibility: str = "shared", source: str = "conversation",
                 episode: int | None = None, object: int | None = None, actor: str = "theo") -> tuple[int, str]:
        """Store a fact. Returns (id, outcome) where outcome is 'added', 'reinforced' (a near-duplicate
        already existed) — so repeated mentions strengthen a memory instead of cluttering it."""
        text = " ".join((text or "").split())[:240]
        kind = kind if kind in FACT_KINDS else "knowledge"
        visibility = visibility if visibility in VISIBILITIES else "shared"
        importance = max(0.0, min(1.0, float(importance)))
        now = time.time()
        for f in self.facts_of(subject, limit=200):
            if jaccard(f.text, text) >= 0.75:
                self._x("UPDATE facts SET last_seen=?, confidence=MIN(1.0, confidence+0.1), importance=MAX(importance,?) WHERE id=?",
                        (now, importance, f.id))
                return f.id, "reinforced"
        fid = self._x(
            "INSERT INTO facts(subject,kind,text,object,importance,confidence,visibility,source,episode,"
            "valid_from,created,last_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (subject, kind, text, object, importance, max(0.0, min(1.0, confidence)), visibility, source,
             episode, now, now, now))
        self.audit(actor, "add_fact", f"fact:{fid}", f"[{kind}/{visibility}] {text}")
        return fid, "added"

    def supersede(self, old_id: int, new_id: int | None, reason: str, actor: str = "theo") -> None:
        """Close a fact instead of deleting it (it stays queryable as history)."""
        self._x("UPDATE facts SET valid_to=?, superseded_by=?, end_reason=? WHERE id=? AND valid_to IS NULL",
                (time.time(), new_id, reason[:120], old_id))
        self.audit(actor, "supersede", f"fact:{old_id}", f"by {new_id}: {reason}")

    def facts_of(self, subject: int, *, include_history: bool = False, limit: int = 100) -> list[Fact]:
        sql = ("SELECT f.*, e.name AS sname FROM facts f JOIN entities e ON e.id=f.subject "
               "WHERE f.subject=? AND f.archived=0" + ("" if include_history else " AND f.valid_to IS NULL")
               + " ORDER BY f.importance DESC, f.last_seen DESC LIMIT ?")
        return [self._fact(r) for r in self._q(sql, (subject, limit))]

    def get_fact(self, fact_id: int) -> Fact | None:
        rows = self._q("SELECT f.*, e.name AS sname FROM facts f JOIN entities e ON e.id=f.subject WHERE f.id=?", (fact_id,))
        return self._fact(rows[0]) if rows else None

    def search_facts(self, query: str, subjects: list[int] | None = None, limit: int = 30) -> list[Fact]:
        """BM25 over current facts. ``Fact.score`` is a relevance in (0, 1] (best match = 1)."""
        q = fts_query(query)
        if not q:
            return []
        sql = ("SELECT f.*, e.name AS sname, bm25(facts_fts) AS rank FROM facts_fts "
               "JOIN facts f ON f.id=facts_fts.rowid JOIN entities e ON e.id=f.subject "
               "WHERE facts_fts MATCH ? AND f.valid_to IS NULL AND f.archived=0")
        args: list = [q]
        if subjects is not None:
            if not subjects:
                return []
            sql += f" AND f.subject IN ({','.join('?' * len(subjects))})"
            args += subjects
        sql += " ORDER BY rank LIMIT ?"
        args.append(limit)
        rows = self._q(sql, tuple(args))
        out = []
        best = max((-r["rank"] for r in rows), default=0.0) or 1.0
        for r in rows:
            f = self._fact(r)
            f.score = max(0.0, -r["rank"]) / best if best else 0.0
            out.append(f)
        return out

    def touch(self, fact_ids: list[int]) -> None:
        if fact_ids:
            now = time.time()
            with self._lock:
                self._db.executemany("UPDATE facts SET access_count=access_count+1, last_access=? WHERE id=?",
                                     [(now, i) for i in fact_ids])
                self._db.commit()

    def forget_fact(self, fact_id: int, *, hard: bool, actor: str, reason: str = "user request") -> bool:
        f = self.get_fact(fact_id)
        if not f:
            return False
        if hard:
            self._x("DELETE FROM facts WHERE id=?", (fact_id,))
            self.audit(actor, "delete_fact", f"fact:{fact_id}", reason)  # the text itself is NOT kept
        else:
            self.supersede(fact_id, None, reason, actor)
        return True

    def wipe_entity(self, entity_id: int, actor: str) -> int:
        """Hard-delete everything remembered about someone (their right to be forgotten)."""
        with self._lock:
            n = self._db.execute("SELECT COUNT(*) FROM facts WHERE subject=?", (entity_id,)).fetchone()[0]
            self._db.execute("DELETE FROM facts WHERE subject=?", (entity_id,))
            self._db.execute("DELETE FROM plans WHERE entity=?", (entity_id,))
            self._db.execute("DELETE FROM rapport WHERE entity=?", (entity_id,))
            self._db.execute("DELETE FROM edges WHERE a=? OR b=?", (entity_id, entity_id))
            eps = self._db.execute("SELECT id, participants FROM episodes").fetchall()
            for ep in eps:  # episodes they took part in lose them; solo ones are removed
                ids = [i for i in json.loads(ep["participants"]) if i != entity_id]
                if len(ids) != len(json.loads(ep["participants"])):
                    if ids:
                        self._db.execute("UPDATE episodes SET participants=? WHERE id=?", (json.dumps(ids), ep["id"]))
                    else:
                        self._db.execute("DELETE FROM episodes WHERE id=?", (ep["id"],))
            self._db.commit()
        self.audit(actor, "wipe_entity", f"entity:{entity_id}", f"{n} facts")
        return n

    def decay(self, now: float | None = None) -> int:
        """Archive facts that are old, unimportant and never used. Never hard-deletes."""
        now = now or time.time()
        n = 0
        for r in self._q("SELECT id, importance, last_seen, last_access, access_count, kind FROM facts "
                         "WHERE archived=0 AND valid_to IS NULL AND kind NOT IN ('identity','boundary')"):
            last = max(r["last_seen"], r["last_access"] or 0)
            age_days = (now - last) / 86400
            keep_days = 30 + 330 * r["importance"] + 20 * min(r["access_count"], 10)
            if age_days > keep_days:
                self._x("UPDATE facts SET archived=1 WHERE id=?", (r["id"],))
                n += 1
        if n:
            self.audit("theo", "decay", "facts", f"archived {n}")
        return n

    # ------------------------------------------------------------- episodes

    def add_episode(self, guild: int | None, started: float, ended: float, participants: list[int],
                    summary: str, importance: float = 0.4) -> int:
        return self._x("INSERT INTO episodes(guild,started,ended,participants,summary,importance) VALUES(?,?,?,?,?,?)",
                       (guild, started, ended, json.dumps(participants), " ".join(summary.split())[:600], importance))

    def recent_episodes(self, entity_id: int, limit: int = 3) -> list[sqlite3.Row]:
        out = []
        for r in self._q("SELECT * FROM episodes ORDER BY ended DESC LIMIT 200"):
            if entity_id in json.loads(r["participants"]):
                out.append(r)
                if len(out) >= limit:
                    break
        return out

    # ---------------------------------------------------------------- edges

    def relate(self, a: int, b: int, rtype: str, *, note: str = "", strength: float = 0.6, actor: str = "theo") -> int:
        rtype = re.sub(r"[^a-z_ ]", "", rtype.lower().strip())[:30] or "knows"
        now = time.time()
        rows = self._q("SELECT id FROM edges WHERE a=? AND b=? AND type=? AND valid_to IS NULL", (a, b, rtype))
        if rows:
            self._x("UPDATE edges SET strength=MIN(1.0,strength+0.1), updated=?, note=COALESCE(NULLIF(?,''),note) WHERE id=?",
                    (now, note, rows[0]["id"]))
            return rows[0]["id"]
        eid = self._x("INSERT INTO edges(a,b,type,strength,note,valid_from,updated) VALUES(?,?,?,?,?,?,?)",
                      (a, b, rtype, strength, note[:160], now, now))
        self.audit(actor, "relate", f"edge:{eid}", f"{a} -{rtype}-> {b}")
        return eid

    def edges_of(self, entity_id: int) -> list[sqlite3.Row]:
        return self._q("SELECT ed.*, ea.name AS aname, eb.name AS bname, ea.kind AS akind, eb.kind AS bkind FROM edges ed "
                       "JOIN entities ea ON ea.id=ed.a JOIN entities eb ON eb.id=ed.b "
                       "WHERE (ed.a=? OR ed.b=?) AND ed.valid_to IS NULL ORDER BY ed.strength DESC", (entity_id, entity_id))

    def members_of(self, group_id: int) -> list[int]:
        return [r["a"] for r in self._q("SELECT a FROM edges WHERE b=? AND type='member' AND valid_to IS NULL", (group_id,))]

    # -------------------------------------------------------------- rapport

    def rapport(self, entity_id: int) -> sqlite3.Row | None:
        rows = self._q("SELECT * FROM rapport WHERE entity=?", (entity_id,))
        return rows[0] if rows else None

    def touch_rapport(self, entity_id: int, now: float | None = None) -> sqlite3.Row:
        """Record one interaction. Familiarity climbs with each (saturating), so the 20th
        chat matters less than the 1st, like getting to know someone."""
        now = now or time.time()
        with self._lock:
            r = self._db.execute("SELECT * FROM rapport WHERE entity=?", (entity_id,)).fetchone()
            if r is None:
                self._db.execute("INSERT INTO rapport(entity,familiarity,interactions,first_met,last_seen) VALUES(?,?,?,?,?)",
                                 (entity_id, 1 - math.exp(-1 / 15), 1, now, now))
            else:
                n = r["interactions"] + 1
                self._db.execute("UPDATE rapport SET interactions=?, familiarity=?, last_seen=? WHERE entity=?",
                                 (n, 1 - math.exp(-n / 15), now, entity_id))
            self._db.commit()
        return self.rapport(entity_id)

    def update_rapport(self, entity_id: int, *, affinity_delta: float = 0.0, style: str | None = None,
                       nickname: str | None = None) -> None:
        if self.rapport(entity_id) is None:
            self.touch_rapport(entity_id)
        sets, args = [], []
        if affinity_delta:
            sets.append("affinity=MAX(-1.0, MIN(1.0, affinity+?))")
            args.append(max(-0.2, min(0.2, affinity_delta)))
        if style is not None:
            sets.append("style=?")
            args.append(" ".join(style.split())[:160])
        if nickname is not None:
            sets.append("nickname=?")
            args.append(nickname.strip()[:32])
        if sets:
            self._x(f"UPDATE rapport SET {', '.join(sets)} WHERE entity=?", (*args, entity_id))

    def mark_greeted(self, entity_id: int) -> None:
        self._x("UPDATE rapport SET last_greeted=? WHERE entity=?", (time.time(), entity_id))

    # ---------------------------------------------------------------- plans

    def add_plan(self, entity_id: int, text: str, due: float | None = None) -> int:
        text = " ".join(text.split())[:160]
        for r in self._q("SELECT id,text FROM plans WHERE entity=? AND done=0", (entity_id,)):
            if jaccard(r["text"], text) >= 0.75:
                return r["id"]
        return self._x("INSERT INTO plans(entity,text,due,created) VALUES(?,?,?,?)", (entity_id, text, due, time.time()))

    def open_plans(self, entity_id: int) -> list[sqlite3.Row]:
        return self._q("SELECT * FROM plans WHERE entity=? AND done=0 ORDER BY COALESCE(due, created)", (entity_id,))

    def plans_to_follow_up(self, entity_id: int, now: float | None = None) -> list[sqlite3.Row]:
        """Plans whose due time has passed (or that are a week old) and were not asked about yet."""
        now = now or time.time()
        return self._q("SELECT * FROM plans WHERE entity=? AND done=0 AND followed_up=0 AND "
                       "((due IS NOT NULL AND due<?) OR (due IS NULL AND created<?)) ORDER BY COALESCE(due, created) LIMIT 3",
                       (entity_id, now, now - 7 * 86400))

    def close_plan(self, plan_id: int, *, followed_up_only: bool = False) -> None:
        self._x("UPDATE plans SET " + ("followed_up=1" if followed_up_only else "done=1, followed_up=1") + " WHERE id=?", (plan_id,))

    # --------------------------------------------------------------- export

    def export_entity(self, entity_id: int) -> dict:
        e = self.entity_row(entity_id)
        return {
            "entity": dict(e) if e else None,
            "rapport": dict(self.rapport(entity_id) or {}),
            "facts": [
                {"id": f.id, "kind": f.kind, "text": f.text, "visibility": f.visibility,
                 "valid_from": f.valid_from, "valid_to": f.valid_to, "importance": f.importance}
                for f in self.facts_of(entity_id, include_history=True, limit=1000)
            ],
            "relationships": [{"type": r["type"], "a": r["aname"], "b": r["bname"], "note": r["note"]} for r in self.edges_of(entity_id)],
            "plans": [dict(r) for r in self.open_plans(entity_id)],
        }

    def stats(self) -> dict:
        one = lambda sql: self._q(sql)[0][0]  # noqa: E731
        return {
            "people": one("SELECT COUNT(*) FROM entities WHERE kind='person'"),
            "facts": one("SELECT COUNT(*) FROM facts WHERE valid_to IS NULL AND archived=0"),
            "history": one("SELECT COUNT(*) FROM facts WHERE valid_to IS NOT NULL"),
            "archived": one("SELECT COUNT(*) FROM facts WHERE archived=1"),
            "episodes": one("SELECT COUNT(*) FROM episodes"),
            "relationships": one("SELECT COUNT(*) FROM edges WHERE valid_to IS NULL"),
        }
