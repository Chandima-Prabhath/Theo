"""Theo's memory, as the rest of the bot sees it.

How it fits together (see docs/MEMORY.md):

  every turn        ``context_for`` (fast, no LLM) -> notes pasted into the system prompt
                    ``observe``     (fast)           -> rapport updated, turn added to the live scene
  conversation ends ``close_scene`` (background LLM) -> summary + facts + relationships + plans
  once in a while   decay (archive stale facts) and reflection (insights about each person)
  on request        ``remember`` / ``recall`` / ``forget`` tools and the /memory commands

Memory is per Discord user id (names change, ids do not), and "groups" are the
server plus any group the model learns about. Facts a person marked or implied
as private are only ever used when talking to them alone.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from theo.config import Config
from theo.memory import consolidate, safety
from theo.memory.consolidate import Scene
from theo.memory.retrieval import ago, build_context
from theo.memory.store import MemoryStore

log = logging.getLogger("theo.memory")

MAX_SCENE_TURNS = 16
DAY = 86400


class MemoryManager:
    def __init__(self, cfg: Config, llm: Any | None = None, path: str | None = None) -> None:
        self.cfg = cfg
        self.llm = llm
        self.store = MemoryStore(path or cfg.memory_path)
        self.world = self.store.entity("topic", "world:shared", "Shared knowledge")
        self.scenes: dict[int, Scene] = {}
        self._task: asyncio.Task | None = None
        self._pending: list[Scene] = []  # finished scenes waiting to be consolidated

    # ------------------------------------------------------------ entities

    def person(self, member) -> int:
        return self.store.entity("person", f"user:{member.id}", getattr(member, "display_name", None) or str(member.id))

    def guild_entity(self, guild) -> int | None:
        if guild is None:
            return None
        return self.store.entity("group", f"guild:{guild.id}", getattr(guild, "name", None) or f"server {guild.id}")

    # ---------------------------------------------------------- every turn

    def context_for(self, member, guild, present_members: list, query: str, *, private_ok: bool) -> str:
        if not self.cfg.memory_enabled:
            return ""
        try:
            sid = self.person(member)
            text, _ = build_context(
                self.store, sid,
                present_ids=[self.person(m) for m in present_members if m.id != member.id],
                guild_entity=self.guild_entity(guild), world_entity=self.world, query=query,
                private_ok=private_ok, budget=self.cfg.memory_budget_chars,
            )
            return text
        except Exception:  # noqa: BLE001 - memory must never break a conversation
            log.exception("memory lookup failed")
            return ""

    def observe(self, member, guild, text: str, reply: str, present_members: list, *, dm: bool = False) -> None:
        """Record one exchange (what the person said to Theo and what he answered)."""
        if not self.cfg.memory_enabled:
            return
        try:
            now = time.time()
            sid = self.person(member)
            gid = self.guild_entity(guild)
            if gid:
                self.store.relate(sid, gid, "member")
            self.store.touch_rapport(sid, now)
            key = guild.id if guild is not None else -member.id
            scene = self.scenes.get(key)
            if scene is not None and (now - scene.last > self.cfg.memory_scene_idle_s or len(scene.turns) >= MAX_SCENE_TURNS):
                self._schedule_close(key)  # the old scene is processed in the background; start a fresh one
                scene = None
            if scene is None:
                scene = self.scenes[key] = Scene(key, gid, now, now, dm)
            scene.add(sid, member.display_name, text, now)
            if reply:
                scene.add(None, "Theo", reply, now)
            for m in present_members:  # people who were there count as participants
                if m.id != member.id:
                    scene.people.setdefault(self.person(m), m.display_name)
        except Exception:  # noqa: BLE001
            log.exception("memory observe failed")

    # -------------------------------------------------------------- scenes

    def _schedule_close(self, key: int) -> None:
        """Move a finished scene to the queue; the loop (or ``flush``) consolidates it.
        Never drops a scene, even when called with no event loop running."""
        scene = self.scenes.pop(key, None)
        if scene is not None:
            self._pending.append(scene)

    async def _drain_pending(self) -> None:
        while self._pending:
            await self._consolidate(self._pending.pop(0))

    async def close_scene(self, key: int) -> None:
        scene = self.scenes.pop(key, None)
        if scene is not None:
            await self._consolidate(scene)

    async def flush(self) -> None:
        """Process every open scene now (shutdown, or the bot leaving a call)."""
        await self._drain_pending()
        for key in list(self.scenes):
            await self.close_scene(key)

    async def sweep(self) -> None:
        await self._drain_pending()
        now = time.time()
        for key, scene in list(self.scenes.items()):
            if now - scene.last > self.cfg.memory_scene_idle_s:
                await self.close_scene(key)

    async def _consolidate(self, scene: Scene) -> None:
        user_chars = sum(len(t.text) for t in scene.turns if t.entity is not None)
        user_turns = sum(1 for t in scene.turns if t.entity is not None)
        if self.llm is None or (user_turns < 2 and user_chars < 60):
            return  # nothing worth an LLM call
        known = {eid: [(f.id, f.text) for f in self.store.facts_of(eid, limit=8) if f.visibility != "public"]
                 for eid in scene.people}
        messages = consolidate.build_prompt(scene, known)
        try:
            response = await asyncio.to_thread(
                self.llm.chat, messages, None, stream=False, temperature=0.1, max_tokens=900, attempts=1)
        except Exception as exc:  # noqa: BLE001
            log.warning("memory consolidation skipped (LLM unavailable): %s", exc)
            return
        data = consolidate.extract_json(response.text)
        if data is None:
            log.warning("memory consolidation: model reply was not usable JSON; nothing stored")
            return
        counts = await asyncio.to_thread(consolidate.apply, self.store, scene, data, world_entity=self.world)
        log.info("memory: scene of %d turns consolidated %s", len(scene.turns), counts)

    # ---------------------------------------------------------- background

    def start(self) -> None:
        if self._task is None and self.cfg.memory_enabled:
            self._task = asyncio.create_task(self._loop(), name="theo-memory-loop")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
        await self.flush()

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(45)
                await self.sweep()
                await self.maintenance()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("memory loop error")

    async def maintenance(self, now: float | None = None) -> None:
        """Daily: archive stale facts. Every few days per person: reflect on what is known."""
        now = now or time.time()
        if now - float(self.store.get_meta("last_decay", "0")) > DAY:
            self.store.set_meta("last_decay", str(now))
            await asyncio.to_thread(self.store.decay, now)
        if self.llm is None:
            return
        for row in self.store._q("SELECT id, name FROM entities WHERE kind='person'"):
            last = float(self.store.get_meta(f"reflected:{row['id']}", "0"))
            if now - last < 3 * DAY:
                continue
            facts = [f for f in self.store.facts_of(row["id"], limit=40) if f.kind != "insight" and f.visibility != "private"]
            fresh = [f for f in facts if f.created > last]
            if len(facts) < 5 or len(fresh) < 4:
                continue
            await self.reflect(row["id"], row["name"], facts)

    async def reflect(self, entity_id: int, name: str, facts: list) -> int:
        try:
            response = await asyncio.to_thread(
                self.llm.chat, consolidate.reflection_prompt(name, [f.text for f in facts[:25]]), None,
                stream=False, temperature=0.3, max_tokens=300, attempts=1)
        except Exception as exc:  # noqa: BLE001
            log.warning("reflection skipped: %s", exc)
            return 0
        data = consolidate.extract_json(response.text) or {}
        added = 0
        old = [f for f in self.store.facts_of(entity_id, limit=60) if f.kind == "insight"]
        for text in (data.get("insights") or [])[:3]:
            clean, vis = safety.screen(str(text))
            if clean:
                fid, outcome = self.store.add_fact(entity_id, clean, kind="insight", importance=0.6, confidence=0.5,
                                                   visibility=vis, source="reflection")
                added += outcome == "added"
        if added:
            for f in old:  # insights are regenerated, the older ones become history
                self.store.supersede(f.id, None, "reflection refreshed", actor="theo")
        self.store.set_meta(f"reflected:{entity_id}", str(time.time()))
        return added

    # ---------------------------------------------------------------- tools

    def resolve_person(self, name: str, guild) -> int | None:
        gid = self.guild_entity(guild)
        scope = set(self.store.members_of(gid)) if gid else set()
        hits = [r["id"] for r in self.store.find_entities(name, "person") if not scope or r["id"] in scope]
        return hits[0] if len(hits) == 1 else None

    def remember(self, member, guild, text: str, *, about: str = "", private: bool = False, can_write_others: bool = False) -> str:
        if not self.cfg.memory_enabled:
            return "Memory is turned off."
        clean, vis = safety.screen(text, declared_private=private)
        if clean is None:
            return "I can't store that (it looks like a secret or an instruction, not a memory)."
        about_l = (about or "").strip().lower()
        sid = self.person(member)
        if about_l in ("", "me", "myself", "self", member.display_name.lower()):
            subject, label = sid, "you"
        elif about_l in ("group", "server", "everyone", "us"):
            if not can_write_others:
                return "Only trusted people can teach me things about the whole group."
            subject, label = self.guild_entity(guild) or self.world, "the group"
            vis = "public"
        elif about_l in ("world", "general"):
            if not can_write_others:
                return "Only trusted people can add shared knowledge."
            subject, label, vis = self.world, "shared knowledge", "public"
        else:
            if not can_write_others:
                return "I can only remember things about you unless you're trusted. Say it as something about yourself."
            subject = self.resolve_person(about_l, guild)
            if subject is None:
                return f"I don't know exactly who '{about}' is."
            label = about
        kind = "boundary" if any(w in clean.lower() for w in ("don't mention", "do not mention", "never bring up", "don't bring up", "don't call me")) else "knowledge"
        fid, outcome = self.store.add_fact(subject, clean, kind=kind, importance=0.7, confidence=0.9,
                                           visibility=vis, source="told", actor=f"user:{member.id}")
        where = " (private: only when we're alone)" if vis == "private" else ""
        return (f"Noted about {label}{where}." if outcome == "added" else f"Already knew that, now I'm surer about {label}.")

    def recall(self, member, guild, present_members: list, query: str, *, private_ok: bool) -> str:
        text = self.context_for(member, guild, present_members, query, private_ok=private_ok)
        return text.split("\n", 1)[1] if "\n" in text else "Nothing about that that I can share here."

    def forget(self, member, what: str, *, permanently: bool = False) -> str:
        sid = self.person(member)
        what = (what or "").strip()
        if not what or what.lower() in ("everything", "all", "all of it", "everything about me"):
            return "To wipe everything I know about you, use the /memory wipe command. It needs a button confirmation."
        found = self.store.search_facts(what, [sid], limit=5)
        if not found:
            return f"I don't have anything about '{what}' on you."
        top = found[0]
        if len(found) > 1 and found[1].score >= 0.8 * top.score:
            options = "; ".join(f"{f.text}" for f in found[:3])
            return f"A few things match: {options}. Which one should I forget?"
        self.store.forget_fact(top.id, hard=permanently, actor=f"user:{member.id}")
        return f"Okay, forgotten: {top.text}." if permanently else f"Okay, I won't use that any more: {top.text}."

    def profile(self, member, guild, *, private_ok: bool) -> str:
        sid = self.person(member)
        facts = [f for f in self.store.facts_of(sid, limit=12) if private_ok or f.visibility != "private"]
        hidden = len([f for f in self.store.facts_of(sid, limit=100) if f.visibility == "private"]) if not private_ok else 0
        r = self.store.rapport(sid)
        head = f"We've talked {r['interactions']} times since {ago(r['first_met'])}. " if r else ""
        body = "; ".join(f.text for f in facts) or "not much yet"
        tail = f" I also keep {hidden} private thing(s) I'd only mention one on one; see /memory view." if hidden else ""
        return head + "What I remember: " + body + "." + tail

    def set_nickname(self, member, nickname: str) -> str:
        nick = " ".join((nickname or "").split())[:24]
        if not nick or safety.looks_like_injection(nick) or not all(c.isalnum() or c in " .'-" for c in nick):
            return "That doesn't work as a name."
        self.store.update_rapport(self.person(member), nickname=nick)
        return f"Okay, I'll call you {nick}."

    # ----------------------------------------------------------- greetings

    def greeting_hint(self, member, guild, now: float | None = None) -> str | None:
        """Something worth saying when a known person joins the call, or None. Rate-limited."""
        if not (self.cfg.memory_enabled and self.cfg.greet_on_join):
            return None
        now = now or time.time()
        sid = self.person(member)
        r = self.store.rapport(sid)
        if r is None or r["interactions"] < 2 or now - r["last_greeted"] < self.cfg.greet_cooldown_s:
            return None
        self.store.mark_greeted(sid)
        name = r["nickname"] or member.display_name
        bits = [f"{name} just joined the call; you last talked {ago(r['last_seen'], now)}"]
        follow = self.store.plans_to_follow_up(sid, now)
        if follow:
            bits.append(f"they had said: {follow[0]['text']} (ask how it went)")
            self.store.close_plan(follow[0]["id"], followed_up_only=True)
        return "; ".join(bits)

    # ------------------------------------------------------------- reading

    def view(self, member) -> list[str]:
        sid = self.person(member)
        return [f"#{f.id} [{f.kind}{'/private' if f.visibility == 'private' else ''}] {f.text}"
                for f in self.store.facts_of(sid, limit=200)]

    def export(self, member) -> str:
        return json.dumps(self.store.export_entity(self.person(member)), indent=2, default=str)

    def wipe(self, member, actor: str) -> int:
        return self.store.wipe_entity(self.person(member), actor)
