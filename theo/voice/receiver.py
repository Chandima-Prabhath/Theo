"""The voice-receive sink: per-user VAD segmentation feeding the session.

``write()`` is called from the voice client's reader thread, so everything
here must be quick: convert PCM, run the state machine, and hand completed
utterances to the asyncio loop via ``run_coroutine_threadsafe``.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any, Callable

import numpy as np
from discord.ext import voice_recv

from theo.config import Config
from theo.voice.vad import (
    Decimator48to16,
    FrameAssembler,
    SpeechTracker,
    pcm16k_to_float32,
)

log = logging.getLogger("theo.voice.receiver")

UtteranceCallback = Callable[[Any, np.ndarray], "asyncio.Future | None"]
BargeInCallback = Callable[[Any], "asyncio.Future | None"]


class TheoSink(voice_recv.AudioSink):
    """Segments per-user speech; emits utterances and barge-in events."""

    def __init__(
        self,
        cfg: Config,
        bot_user_id: int,
        loop: asyncio.AbstractEventLoop,
        on_utterance: UtteranceCallback,
        on_barge_in: BargeInCallback,
    ) -> None:
        super().__init__()
        self.cfg = cfg
        self._bot_user_id = bot_user_id
        self._loop = loop
        self._on_utterance = on_utterance  # async (member, audio_f32)
        self._on_barge_in = on_barge_in  # async (member)
        self._trackers: dict[int, SpeechTracker] = {}
        self._assemblers: dict[int, FrameAssembler] = {}
        self._decimators: dict[int, Decimator48to16] = {}
        self._members: dict[int, Any] = {}
        self._barge_in_fired = False
        self._last_packet: dict[int, float] = {}
        self._lock = threading.Lock()  # reader thread vs. idle-flush thread
        self._stop = threading.Event()
        self._flusher = threading.Thread(
            target=self._flush_loop, name="theo-vad-flush", daemon=True
        )
        self._flusher.start()

    # ------------------------------------------------------------- AudioSink

    def wants_opus(self) -> bool:
        return False  # we want decoded PCM (48 kHz stereo s16le)

    def write(self, user, data: voice_recv.VoiceData) -> None:
        try:
            with self._lock:
                self._write(user, data)
        except Exception:  # noqa: BLE001 - never kill the reader thread
            log.exception("sink write failed")

    def cleanup(self) -> None:
        log.info("sink cleanup: %d tracked users", len(self._trackers))
        self._stop.set()
        self._trackers.clear()
        self._assemblers.clear()
        self._decimators.clear()
        self._members.clear()

    # ----------------------------------------------------------------- guts

    def _write(self, user, data: voice_recv.VoiceData) -> None:
        if user is None or user.id == self._bot_user_id or getattr(user, "bot", False):
            return
        self._members[user.id] = user
        self._last_packet[user.id] = time.monotonic()

        pcm = data.pcm
        if not pcm:
            return
        decimator = self._decimators.get(user.id)
        if decimator is None:
            decimator = self._decimators[user.id] = Decimator48to16()
        mono16 = decimator.push(bytes(pcm))
        if not mono16:
            return

        tracker = self._trackers.get(user.id)
        if tracker is None:
            tracker = SpeechTracker(
                silence_ms=self.cfg.vad_silence_ms,
                min_speech_ms=self.cfg.vad_min_speech_ms,
                max_utterance_ms=int(self.cfg.vad_max_utterance_s * 1000),
                pre_roll_ms=self.cfg.vad_pre_roll_ms,
            )
            self._trackers[user.id] = tracker

        assembler = self._assemblers.get(user.id)
        if assembler is None:
            assembler = FrameAssembler()
            self._assemblers[user.id] = assembler

        for frame in assembler.push(mono16):
            utterance, _is_speech = tracker.feed(frame)
            self._maybe_barge_in(user, tracker)
            if utterance:
                audio_f32 = pcm16k_to_float32(utterance)
                self._submit_utterance(user, audio_f32)

    def _flush_loop(self) -> None:
        """End utterances for users who stopped sending packets."""
        idle_s = self.cfg.vad_silence_ms / 1000.0
        while not self._stop.wait(0.1):
            now = time.monotonic()
            with self._lock:
                for uid, tracker in list(self._trackers.items()):
                    if not tracker.in_speech:
                        continue
                    if now - self._last_packet.get(uid, now) < idle_s:
                        continue
                    utterance = tracker.flush()
                    self._assemblers.pop(uid, None)
                    self._decimators.pop(uid, None)
                    if utterance:
                        self._submit_utterance(
                            self._members.get(uid), pcm16k_to_float32(utterance)
                        )

    def _submit_utterance(self, user, audio_f32: np.ndarray) -> None:
        log.info("utterance from %s: %.1fs", user, audio_f32.size / 16000.0)
        member = self._members.get(user.id, user)
        future = asyncio.run_coroutine_threadsafe(
            self._on_utterance(member, audio_f32), self._loop
        )

        def _on_done(fut: asyncio.Future) -> None:
            exc = fut.exception()
            if exc is not None:
                log.error("utterance handler failed: %r", exc)

        future.add_done_callback(_on_done)

    def _maybe_barge_in(self, user, tracker: SpeechTracker) -> None:
        if not self.cfg.barge_in_enabled or self._barge_in_fired:
            return
        if tracker.consecutive_speech_ms < self.cfg.barge_in_min_speech_ms:
            return
        self._barge_in_fired = True
        log.info("possible barge-in from %s", user)
        asyncio.run_coroutine_threadsafe(self._on_barge_in(user), self._loop)

    # ------------------------------------------------------- session control

    def reset_barge_in(self) -> None:
        """Called by the session each time playback starts."""
        self._barge_in_fired = False
