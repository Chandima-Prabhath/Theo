"""Split a reply into speakable chunks so playback can start before the whole
reply has been synthesized."""
from __future__ import annotations

import re

_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+(?=[\"'(\[]?[A-Z0-9])")


def split_for_speech(text: str, min_chars: int = 60, max_chunks: int = 4) -> list[str]:
    """Sentences grouped into at most ``max_chunks`` chunks of roughly ``min_chars``+.

    The first chunk is kept short (one sentence) so the first sound comes quickly;
    the rest are merged so short sentences are not synthesized one by one.
    """
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    sentences = [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]
    if len(sentences) <= 1:
        return [text]
    chunks: list[str] = []
    current = ""
    for s in sentences:
        current = f"{current} {s}".strip()
        if len(current) >= min_chars and len(chunks) < max_chunks - 1:
            chunks.append(current)
            current = ""
    if current:
        if chunks and len(current) < min_chars // 2:
            chunks[-1] = f"{chunks[-1]} {current}"
        else:
            chunks.append(current)
    return chunks
