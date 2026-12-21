"""The board: one place where everything that is on Theo's mind is posted, scored and allowed to fade.

Sources (her journal, goals, interests, things she wants to tell people, what she found, what is on the desk)
post short notes. Each note has a salience and expires. The selector picks the few that matter for the current
moment; only those reach a prompt, inside one clearly labelled background block. Picking is rule-based
(no model call), so it is free, fast and easy to debug.
"""
from __future__ import annotations

import difflib
import re
import time

# how long a kind of note stays relevant (seconds)
TTL = {
    "thought": 30 * 60, "journal": 12 * 3600, "finding": 3 * 86400, "goal": 7 * 86400,
    "interest": 2 * 86400, "topic": 20 * 60, "tell": 2 * 86400, "memory": 6 * 3600, "desk": 2 * 3600, "gap": 7 * 86400,
}
MAX_NOTES = 80
COOLDOWN_S = 15 * 60  # a note that was just used is left alone for a while
_WORD = re.compile(r"[a-z']{3,}")
_STOP = frozenset("the and for you that this with have was are but not what how they about really just like "
                  "can did does your from there their when who why which would could been into than then them".split())


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if w not in _STOP}


def similar(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    jac = len(wa & wb) / max(1, len(wa | wb))
    return max(jac, difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio())


class Board:
    def __init__(self, store, on_event=None) -> None:
        self.store = store
        self.on_event = on_event  # callable(kind, title, **fields) for the debug console
        store._run(
            "CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, kind TEXT, source TEXT, text TEXT, "
            "salience REAL, created REAL, expires REAL, used INTEGER DEFAULT 0, last_used REAL DEFAULT 0, "
            "about INTEGER DEFAULT 0)")

    # ---------------------------------------------------------------- writing
    def post(self, kind: str, text: str, salience: float = 0.5, ttl: float | None = None, source: str = "",
             about: int = 0, now: float | None = None) -> int | None:
        """Add a note. A near-duplicate of a live note of the same kind refreshes that note instead."""
        text = re.sub(r"\s+", " ", (text or "")).strip()[:300]
        if len(text) < 4:
            return None
        now = time.time() if now is None else now
        salience = max(0.0, min(1.0, float(salience)))
        expires = now + (TTL.get(kind, 3600) if ttl is None else ttl)
        for n in self.store._all("SELECT id,text,salience FROM notes WHERE kind=? AND expires>? AND about=?",
                                 (kind, now, int(about))):
            if similar(n["text"], text) >= 0.6:
                self.store._run("UPDATE notes SET salience=?, expires=?, created=? WHERE id=?",
                                (max(salience, n["salience"]), expires, now, n["id"]))
                return n["id"]
        nid = self.store._run(
            "INSERT INTO notes(kind,source,text,salience,created,expires,about) VALUES(?,?,?,?,?,?,?)",
            (kind, source or kind, text, salience, now, expires, int(about))).lastrowid
        if self.on_event:
            self.on_event("board", f"{kind}: {text[:80]}", note=kind, text=text, salience=round(salience, 2), about=about)
        self.sweep(now)
        return nid

    def mark_used(self, ids, now: float | None = None) -> None:
        now = time.time() if now is None else now
        for i in ids:
            self.store._run("UPDATE notes SET used=used+1, last_used=? WHERE id=?", (now, int(i)))

    def sweep(self, now: float | None = None) -> int:
        """Drop expired notes and keep the board small (lowest scoring go first)."""
        now = time.time() if now is None else now
        cur = self.store._run("DELETE FROM notes WHERE expires<=?", (now,))
        removed = cur.rowcount or 0
        rows = self.store._all("SELECT id,salience,created,expires FROM notes")
        if len(rows) > MAX_NOTES:
            rows.sort(key=lambda r: r["salience"] * self._fresh(r, now))
            for r in rows[: len(rows) - MAX_NOTES]:
                self.store._run("DELETE FROM notes WHERE id=?", (r["id"],))
                removed += 1
        return removed

    # ---------------------------------------------------------------- reading
    @staticmethod
    def _fresh(n: dict, now: float) -> float:
        life = max(1.0, n["expires"] - n["created"])
        return max(0.0, 1.0 - (now - n["created"]) / life) ** 0.7

    def _scored(self, context: str, about_ids, now: float) -> list[dict]:
        ctx = _words(context)
        out = []
        for n in self.store._all("SELECT * FROM notes WHERE expires>?", (now,)):
            if n["about"] and n["about"] not in set(about_ids or ()):
                continue  # it is about someone who is not here
            score = n["salience"] * self._fresh(n, now)
            shared = len(ctx & _words(n["text"])) if ctx else 0
            overlap = min(2, shared) / 2
            score += 0.5 * overlap
            if n["last_used"] and now - n["last_used"] < COOLDOWN_S:
                score *= 0.1
            n["score"] = round(score, 3)
            n["relevant"] = overlap > 0
            out.append(n)
        out.sort(key=lambda n: n["score"], reverse=True)
        return out

    def top(self, context: str = "", n: int = 2, about_ids=(), min_score: float = 0.25, now: float | None = None,
            kinds=None) -> list[dict]:
        now = time.time() if now is None else now
        notes = [x for x in self._scored(context, about_ids, now) if x["score"] >= min_score
                 and (kinds is None or x["kind"] in kinds)]
        return notes[:n]

    def snapshot(self, n: int = 14, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        return [{"id": x["id"], "kind": x["kind"], "text": x["text"], "score": x["score"],
                 "salience": round(x["salience"], 2), "age": int(now - x["created"]), "used": x["used"]}
                for x in self._scored("", (), now)[:n]]  # about-someone notes are hidden from the public view

    def count(self) -> int:
        return len(self.store._all("SELECT id FROM notes WHERE expires>?", (time.time(),)))


def render(notes: list[dict]) -> str:
    """The one prompt block the board is allowed to produce."""
    if not notes:
        return ""
    lines = "\n".join(f"- ({n['kind']}) {n['text']}" for n in notes)
    return ("<on_my_mind>\n" + lines + "\n</on_my_mind>\n"
            "That is background only, things you've had on your mind. Don't announce it or recite it. Use at most "
            "one, only if it fits what they just said or the call has gone quiet; otherwise ignore it completely.")
