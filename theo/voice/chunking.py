"""Split a reply into speakable chunks so playback can start before the whole
reply has been synthesized.

Chunks are kept short (a sentence or two). Short requests are what keep a small
self-hosted TTS server fast and make a time-out on one chunk unlikely, so a long
answer never ends up half in one voice and half in another.
"""
from __future__ import annotations

import re

_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+(?=[\"'(\[]?[A-Z0-9])")
_CLAUSE = re.compile(r"(?<=[,;:])\s+")


def _hard_split(sentence: str, limit: int) -> list[str]:
    """A sentence longer than ``limit``: cut at commas, then at spaces."""
    out: list[str] = []
    cur = ""
    for part in _CLAUSE.split(sentence):
        if len(cur) + len(part) + 1 <= limit:
            cur = f"{cur} {part}".strip()
            continue
        if cur:
            out.append(cur)
        while len(part) > limit:
            cut = part.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            out.append(part[:cut].strip())
            part = part[cut:].strip()
        cur = part
    if cur:
        out.append(cur)
    return out


def split_for_speech(text: str, first_chars: int = 90, max_chars: int = 220) -> list[str]:
    """Sentences grouped into chunks of at most ``max_chars``.

    The first chunk is one short sentence (or two very short ones) so sound starts quickly.
    """
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    sentences: list[str] = []
    for s in (x.strip() for x in _SENTENCE_END.split(text) if x.strip()):
        sentences.extend(_hard_split(s, max_chars) if len(s) > max_chars else [s])
    chunks: list[str] = []
    cur = ""
    for s in sentences:
        limit = first_chars if not chunks else max_chars
        if cur and len(cur) + 1 + len(s) > limit:
            chunks.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}".strip()
        if not chunks and len(cur) >= first_chars // 2:  # first chunk: go as soon as it is a real phrase
            chunks.append(cur)
            cur = ""
    if cur:
        chunks.append(cur)
    return chunks
