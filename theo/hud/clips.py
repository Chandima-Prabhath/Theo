"""Short-lived spoken clips for the browser: Theo's voice on the HUD when nobody is in a call."""
from __future__ import annotations

import secrets
import time
from collections import OrderedDict

MAX_CLIPS = 24
TTL_S = 600


class ClipStore:
    def __init__(self) -> None:
        self._clips: OrderedDict[str, tuple[float, bytes, str]] = OrderedDict()

    def put(self, audio: bytes, mime: str) -> str:
        self._sweep()
        cid = secrets.token_urlsafe(12)
        self._clips[cid] = (time.monotonic(), audio, mime)
        while len(self._clips) > MAX_CLIPS:
            self._clips.popitem(last=False)
        return cid

    def get(self, cid: str) -> tuple[bytes, str] | None:
        self._sweep()
        row = self._clips.get(cid)
        return (row[1], row[2]) if row else None

    def _sweep(self) -> None:
        cutoff = time.monotonic() - TTL_S
        for cid in [c for c, row in self._clips.items() if row[0] < cutoff]:
            self._clips.pop(cid, None)
