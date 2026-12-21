"""Sleep: while nobody is around she tidies her own mind.

It only ever touches HER OWN records (interests, journal, notes, what she has seen). The memory about
people (theo/memory) is never changed here. Every pass returns a report so it can be inspected.
"""
from __future__ import annotations

import time

from theo.life.board import similar


def sleep_pass(life, apply: bool = True, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    store, board = life.store, life.board
    rep = {"interests_merged": 0, "interests_faded": 0, "journal_dupes": 0, "pruned": {}, "notes_swept": 0, "applied": apply}

    # 1) merge near-duplicate interests, keeping the stronger
    rows = sorted(store.all_interests(), key=lambda r: -r["weight"])
    kept: list[dict] = []
    for r in rows:
        w = set(r["name"].split())
        twin = next((k for k in kept if w and set(k["name"].split())
                     and len(w & set(k["name"].split())) / min(len(w), len(k["name"].split())) >= 0.6), None)
        if twin is not None:
            rep["interests_merged"] += 1
            if apply:
                store.set_interest_weight(twin["name"], twin["weight"] + 0.25)
                twin["weight"] += 0.25
                store.delete_interest(r["name"])
        else:
            kept.append(r)

    # 2) interests she has not touched in two weeks fade, and disappear when faint
    for r in kept:
        idle_days = (now - (r["last"] or r["added"] or now)) / 86400
        if idle_days > 14:
            new_w = r["weight"] * 0.5
            rep["interests_faded"] += 1
            if apply:
                if new_w < 0.3:
                    store.delete_interest(r["name"])
                else:
                    store.set_interest_weight(r["name"], new_w)

    # 3) journal entries that say what a newer one already says
    journal = store._all("SELECT id,text FROM journal ORDER BY id DESC LIMIT 120")
    keep_texts: list[str] = []
    for j in journal:  # newest first
        if any(similar(j["text"], t) >= 0.7 for t in keep_texts):
            rep["journal_dupes"] += 1
            if apply:
                store.delete_journal(j["id"])
        else:
            keep_texts.append(j["text"])

    # 4) old bookkeeping and expired notes
    if apply:
        rep["pruned"] = store.prune()
        rep["notes_swept"] = board.sweep(now)

    # 5) one line about what she has been up to, so tomorrow-her has a thread to pick up
    queries = store.recent_seen("query", 3, hours=24)
    if queries:
        text = "Lately I've been looking into " + ", ".join(queries[:2])
        rep["summary"] = text
        if apply:
            board.post("journal", text, 0.45, ttl=36 * 3600, source="sleep", now=now)
    return rep
