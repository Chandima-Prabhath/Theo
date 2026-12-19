"""Wake-word detection + per-user always-on windows.

v1 is transcript-based: every utterance is transcribed, and a fuzzy match on
the wake word ("theo") unlocks an always-on window (default 180 s) for that
user.  A dedicated openWakeWord ONNX detector is a drop-in upgrade later -
see docs/ARCHITECTURE.md "Wake word".
"""
from __future__ import annotations

import re
import time


def _levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


class WakeWordDetector:
    """Detects wake words in transcripts (substring for CJK, fuzzy for Latin)."""

    def __init__(self, words: tuple[str, ...], variants: tuple[str, ...]) -> None:
        targets = {w.lower() for w in (*words, *variants) if w}
        self._targets = sorted(targets, key=len, reverse=True)

    def detect(self, transcript: str) -> bool:
        if not transcript:
            return False
        lowered = transcript.lower()
        for target in self._targets:
            if not target.isascii():
                if target in lowered:
                    return True
                continue
            for word in re.findall(r"[a-z']+", lowered):
                if word == target:
                    return True
                if len(word) >= max(3, len(target) - 1) and _levenshtein(word, target) <= 1:
                    return True
        return False

    def strip(self, transcript: str) -> str:
        """Removes a wake word (and typical interjections) from the prompt."""
        cleaned = transcript.strip()
        for target in self._targets:
            if not target.isascii():
                cleaned = cleaned.replace(target, " ", 1)
                continue
            pattern = re.compile(
                r"^\s*(?:hey|hi|hello|okay|ok|yo)?[\s,]*"
                + re.escape(target)
                + r"[\s,!.,:?-]*",
                re.IGNORECASE,
            )
            cleaned_new = pattern.sub(" ", cleaned, count=1)
            if cleaned_new != cleaned:
                cleaned = cleaned_new
                break
            # wake word anywhere: "can you ... theo"
            pattern2 = re.compile(
                r"[\s,]*\b" + re.escape(target) + r"\b[\s,!.,:?-]*",
                re.IGNORECASE,
            )
            cleaned_new = pattern2.sub(" ", cleaned, count=1)
            if cleaned_new != cleaned:
                cleaned = cleaned_new
                break
        return cleaned.strip(" ,!.-")


class UnlockWindows:
    """Per-user always-on windows opened by the wake word."""

    def __init__(self, seconds: int) -> None:
        self._seconds = seconds
        self._until: dict[int, float] = {}

    def unlock(self, user_id: int) -> None:
        self._until[user_id] = time.monotonic() + self._seconds

    def is_unlocked(self, user_id: int) -> bool:
        until = self._until.get(user_id)
        if until is None:
            return False
        if until < time.monotonic():
            self._until.pop(user_id, None)
            return False
        return True

    def unlocked_ids(self) -> list[int]:
        now = time.monotonic()
        return [uid for uid, t in self._until.items() if t >= now]
