"""Who is talking to whom in a busy voice channel.

Theo hears everybody. This module decides, from cheap signals, whether an
utterance is for him, and keeps a short rolling log of the room so the model
knows what is going on around it.

Decision ladder (``Addressing``), used only when more than one human is present
and a wake word is required:

    DIRECT     the wake word was said              -> answer
    OTHER      "Sam, did you see ..." (a vocative  -> ignore, but remember it
               naming someone else, no wake word)
    FOLLOW_UP  the same person answers Theo within
               ``follow_up_s`` and nobody else spoke -> answer
    AMBIGUOUS  inside the unlock window but not an obvious follow-up -> ask the
               model, which may reply ``<silent>``
    IGNORE     everything else                      -> ignore, but remember it

Everything stays in memory and is dropped after ``room_context_s`` seconds
(set ``ROOM_CONTEXT_S=0`` to keep no room log at all).
"""
from __future__ import annotations

import enum
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Iterable

_GREETINGS = {"hey", "hi", "hello", "yo", "ok", "okay", "so", "well", "and", "oh", "um", "uh"}


class Addressing(enum.Enum):
    OPEN = "open"  # one human, or wake mode off: everything is for Theo
    DIRECT = "direct"
    FOLLOW_UP = "follow_up"
    AMBIGUOUS = "ambiguous"
    OTHER = "other"
    IGNORE = "ignore"

    @property
    def answer(self) -> bool:
        return self in {Addressing.OPEN, Addressing.DIRECT, Addressing.FOLLOW_UP, Addressing.AMBIGUOUS}


@dataclass
class RoomLine:
    user_id: int
    name: str
    text: str
    at: float
    to_theo: bool = False


def name_tokens(member) -> set[str]:
    """Lower-case names people might call this member (display name, username)."""
    out: set[str] = set()
    for raw in (getattr(member, "display_name", ""), getattr(member, "name", "")):
        for tok in re.findall(r"[^\W_]{3,}", (raw or "").lower()):
            out.add(tok)
    return out


def addressed_other(text: str, others: Iterable) -> str | None:
    """Display name of the person the speaker opens with ("Sam, ...") or None.

    Only the first two words count (a vocative), so a name later in a sentence
    ("tell Sam I said hi") does not make Theo ignore a real request.
    """
    words = re.findall(r"[^\W_]+", text.lower())
    head = [w for w in words[:3] if w not in _GREETINGS][:1]
    if not head:
        return None
    for member in others:
        if head[0] in name_tokens(member):
            return getattr(member, "display_name", head[0])
    return None


class RoomTracker:
    """Rolling log of recent speech plus who Theo last answered."""

    def __init__(self, window_s: float = 90.0, follow_up_s: float = 15.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.window_s = window_s
        self.follow_up_s = follow_up_s
        self._clock = clock
        self._lines: deque[RoomLine] = deque(maxlen=40)
        self._theo_replied_at: dict[int, float] = {}
        self._theo_last_spoke = 0.0

    # --------------------------------------------------------------- record

    def record(self, member, text: str, *, to_theo: bool) -> RoomLine | None:
        if self.window_s <= 0:
            return None
        line = RoomLine(member.id, getattr(member, "display_name", str(member.id)), text.strip(), self._clock(), to_theo)
        self._lines.append(line)
        return line

    def mark_answered(self, user_id: int) -> None:
        """Theo just spoke an answer to ``user_id``."""
        now = self._clock()
        self._theo_replied_at[user_id] = now
        self._theo_last_spoke = now

    def clear(self) -> None:
        self._lines.clear()
        self._theo_replied_at.clear()

    # ---------------------------------------------------------------- query

    def _prune(self) -> None:
        cutoff = self._clock() - self.window_s
        while self._lines and self._lines[0].at < cutoff:
            self._lines.popleft()

    def is_follow_up(self, user_id: int, *, since: float | None = None) -> bool:
        """The same person speaking again soon after Theo answered them, with
        nobody else cutting in between."""
        replied = self._theo_replied_at.get(user_id)
        if replied is None:
            return False
        now = self._clock()
        if now - replied > self.follow_up_s:
            return False
        for line in reversed(self._lines):
            if line.at <= replied:
                break
            if line.user_id != user_id:
                return False
        return True

    def recent(self, exclude_last_of: int | None = None, limit: int = 8) -> list[RoomLine]:
        """Recent lines, oldest first. ``exclude_last_of``: leave out the newest line of
        that user (the one currently being answered)."""
        self._prune()
        lines = list(self._lines)
        if exclude_last_of is not None:
            for i in range(len(lines) - 1, -1, -1):
                if lines[i].user_id == exclude_last_of:
                    del lines[i]
                    break
        return lines[-limit:]

    def last_spoke_ago(self, user_id: int) -> float | None:
        for line in reversed(self._lines):
            if line.user_id == user_id:
                return self._clock() - line.at
        return None

    def format_context(self, exclude_last_of: int | None = None, limit: int = 8) -> str:
        now = self._clock()
        rows = []
        for line in self.recent(exclude_last_of, limit):
            tag = " (to you)" if line.to_theo else ""
            rows.append(f"- {line.name}{tag}, {int(now - line.at)}s ago: {line.text[:160]}")
        return "\n".join(rows)


def classify(
    text: str,
    speaker,
    others: list,
    *,
    wake_hit: bool,
    unlocked: bool,
    needs_wake: bool,
    tracker: RoomTracker,
) -> Addressing:
    """Decide whether ``text`` spoken by ``speaker`` is meant for Theo."""
    if not needs_wake:
        return Addressing.OPEN
    if wake_hit:
        return Addressing.DIRECT
    if addressed_other(text, others):
        return Addressing.OTHER
    if unlocked:
        return Addressing.FOLLOW_UP if tracker.is_follow_up(speaker.id) else Addressing.AMBIGUOUS
    return Addressing.IGNORE
