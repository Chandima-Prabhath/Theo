"""Quiet thoughts: a short, cheap chain of tangents that mostly stays private.

One model call per hop, at most three hops, a score on each. Only a thought that scores well is posted
to the board (and the selector may later offer it); everything else is dropped. Capped per hour.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

log = logging.getLogger("theo.life")

MAX_HOPS = 3
MIN_SCORE = 0.55

PROMPT = (
    "You are the idle, wandering part of Theo's mind. Starting from the note below, think of ONE unexpected "
    "connection, tangent or follow-up question, in one short first-person sentence. Then score it from 0 to 1 "
    "for novelty (is it surprising and not obvious?) and usefulness (would it make a good thing to bring up "
    "with a friend?). Answer ONLY as JSON: {\"thought\": \"...\", \"novelty\": 0.0, \"useful\": 0.0}\n"
    "Don't repeat these earlier thoughts: {avoid}\nNOTE: {seed}"
)


def parse(text: str) -> tuple[str, float] | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
        thought = " ".join(str(d.get("thought", "")).split())[:240]
        score = (float(d.get("novelty", 0)) + float(d.get("useful", 0))) / 2
    except (ValueError, TypeError):
        return None
    if len(thought) < 8 or "*" in thought:
        return None
    return thought, max(0.0, min(1.0, score))


async def think(life, seed: str, temperature: float = 1.0) -> list[tuple[str, float]]:
    """Follow a chain from ``seed``. Returns the (thought, score) pairs that were good enough to keep."""
    kept: list[tuple[str, float]] = []
    avoid = [n["text"][:80] for n in life.board.snapshot(6) if n["kind"] == "thought"]
    for _hop in range(MAX_HOPS):
        messages = [{"role": "system", "content": PROMPT.replace("{avoid}", " | ".join(avoid) or "none").replace("{seed}", seed[:200])},
                    {"role": "user", "content": "(think)"}]
        try:
            resp = await asyncio.to_thread(life.bot.nim.chat, messages, None, stream=False,
                                           temperature=temperature, max_tokens=140, attempts=1)
        except Exception:  # noqa: BLE001
            log.warning("quiet thought failed", exc_info=True)
            break
        got = parse(resp.text or "")
        if got is None:
            break
        thought, score = got
        life.thought_times.append(time.monotonic())
        if score < MIN_SCORE:
            break  # the chain went dull: stop, don't force it
        kept.append((thought, score))
        avoid.append(thought[:80])
        seed = thought  # next hop starts from this one
    return kept
