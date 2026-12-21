"""Curiosity: noticing what she does not understand yet, and noticing when she is going in circles."""
from __future__ import annotations

import difflib
import re

_UNSURE = re.compile(
    r"\b(i don'?t know|i'?m not sure|no idea|couldn'?t find|can'?t find|not certain|i don'?t actually know|"
    r"i haven'?t heard of|never heard of|don'?t have (?:that|any) info)\b", re.I)
_MISHEARD = re.compile(r"\b(didn'?t catch|not sure i caught|say that again|cut off|misheard)\b", re.I)
_WORDS = re.compile(r"[a-z']{3,}")


def looks_unsure(reply: str) -> bool:
    return bool(_UNSURE.search(reply or "")) and not _MISHEARD.search(reply or "")


def gap_from_turn(user_text: str, reply: str) -> str:
    """A question she could not answer becomes a gap she can look into later; otherwise ''."""
    t = " ".join((user_text or "").split())
    if len(t.split()) < 4 or not looks_unsure(reply):
        return ""
    if not (t.endswith("?") or re.match(r"(?i)(what|who|why|how|when|where|is|are|do|does|can|tell me)\b", t)):
        return ""
    return t[:160]


def boredom(texts: list[str]) -> float:
    """0..1: how alike her last few entries are. High means she is circling the same thing."""
    texts = [t for t in texts if t][:5]
    if len(texts) < 3:
        return 0.0
    sims = []
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            wa, wb = set(_WORDS.findall(texts[i].lower())), set(_WORDS.findall(texts[j].lower()))
            jac = len(wa & wb) / max(1, len(wa | wb))
            sims.append(max(jac, difflib.SequenceMatcher(None, texts[i].lower(), texts[j].lower()).ratio() * 0.8))
    return sum(sims) / len(sims)
