"""Rolling conversation memory in OpenAI message format."""
from __future__ import annotations

from collections import deque


class ConversationHistory:
    """Stores messages for one conversation (voice session or text channel).

    ``set_system`` updates the system message in place each turn (dynamic
    context: speaker, roster, time).  Trimming drops the oldest non-system
    messages but never leaves orphaned ``tool`` messages behind, because the
    OpenAI-compatible API rejects a ``tool`` message that follows anything
    other than an assistant message with ``tool_calls``.
    """

    def __init__(self, max_messages: int = 40) -> None:
        self._max = max_messages
        self._messages: deque = deque()
        self._added = 0  # total messages ever appended (for checkpoint/rollback)

    def set_system(self, text: str) -> None:
        message = {"role": "system", "content": text}
        if self._messages and self._messages[0].get("role") == "system":
            self._messages[0] = message
        else:
            self._messages.appendleft(message)

    def add(self, role: str, content: str) -> None:
        self._messages.append({"role": role, "content": content})
        self._added += 1
        self._trim()

    def add_raw(self, message: dict) -> None:
        self._messages.append(message)
        self._added += 1
        self._trim()

    def checkpoint(self) -> int:
        """Marker for :meth:`rollback`."""
        return self._added

    def rollback(self, checkpoint: int) -> None:
        """Forget everything appended since ``checkpoint`` (e.g. a turn Theo stayed silent on)."""
        n = self._added - checkpoint
        while n > 0 and self._messages and self._messages[-1].get("role") != "system":
            self._messages.pop()
            n -= 1
        self._added = checkpoint
        self._fix_dangling_tools()

    def clear(self) -> None:
        self._messages.clear()

    @property
    def messages(self) -> list[dict]:
        return list(self._messages)

    @property
    def turn_count(self) -> int:
        return sum(1 for m in self._messages if m.get("role") in {"user", "assistant"})

    # ------------------------------------------------------------------

    def _trim(self) -> None:
        while len(self._messages) > self._max:
            drop_index = self._first_droppable()
            if drop_index is None:
                break
            del self._messages[drop_index]
        self._fix_dangling_tools()

    def _first_droppable(self) -> int | None:
        for i, message in enumerate(self._messages):
            if message.get("role") != "system":
                return i
        return None

    def _fix_dangling_tools(self) -> None:
        """Remove leading orphaned tool messages after trimming."""
        while True:
            first = self._first_non_system()
            if first is None:
                return
            if self._messages[first].get("role") == "tool":
                del self._messages[first]
                continue
            nxt = first + 1
            if (
                self._messages[first].get("role") == "assistant"
                and "tool_calls" in self._messages[first]
                and nxt < len(self._messages)
                and self._messages[nxt].get("role") != "tool"
            ):
                # assistant tool-call message lost its results; drop the pair head
                del self._messages[first]
                continue
            return

    def _first_non_system(self) -> int | None:
        for i, message in enumerate(self._messages):
            if message.get("role") != "system":
                return i
        return None
