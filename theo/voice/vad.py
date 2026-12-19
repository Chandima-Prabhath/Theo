"""webrtcvad-based segmentation of the received voice stream.

Discord decodes opus to 48 kHz stereo s16 PCM; we convert to 16 kHz mono and
feed fixed 30 ms frames to webrtcvad.  A per-user state machine turns VAD
decisions into completed utterances with a small pre-roll.
"""
from __future__ import annotations

from collections import deque

import numpy as np
import webrtcvad

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_BYTES = SAMPLE_RATE * 2 * FRAME_MS // 1000  # 960


def pcm48k_stereo_to_pcm16k_mono(data: bytes) -> bytes:
    """48 kHz stereo s16le -> 16 kHz mono s16le (channel mix + 3:1 average)."""
    if not data:
        return b""
    a = np.frombuffer(data, dtype=np.int16)
    if a.size < 6:  # need at least one full 3-sample stereo pair group
        return b""
    if a.size % 2:
        a = a[:-1]
    stereo = a.reshape(-1, 2)
    mono48 = stereo.mean(axis=1)
    rem = mono48.size % 3
    if rem:
        mono48 = mono48[: mono48.size - rem]
    if mono48.size == 0:
        return b""
    mono16 = mono48.reshape(-1, 3).mean(axis=1)
    return np.round(mono16).clip(-32768, 32767).astype(np.int16).tobytes()


def _lowpass_taps(num_taps: int = 95, cutoff_hz: float = 7000.0, fs: float = 48000.0) -> np.ndarray:
    """Windowed-sinc low-pass FIR (unity DC gain) for the 48k -> 16k decimation."""
    n = np.arange(num_taps) - (num_taps - 1) / 2.0
    fc = cutoff_hz / fs
    h = 2 * fc * np.sinc(2 * fc * n) * np.hamming(num_taps)
    return (h / h.sum()).astype(np.float32)


_TAPS = _lowpass_taps()


class Decimator48to16:
    """Stateful 48 kHz stereo s16le -> 16 kHz mono s16le with anti-aliasing.

    Plain 3-sample averaging (the old approach) folds everything above 8 kHz
    back into the speech band, which measurably hurts recognition. This keeps
    filter history across the 20 ms chunks Discord delivers, so chunk
    boundaries are seamless.
    """

    def __init__(self) -> None:
        self._tail = np.zeros(len(_TAPS) - 1, dtype=np.float32)
        self._phase = 0  # offset of the next sample to keep within the next chunk

    def push(self, data: bytes) -> bytes:
        a = np.frombuffer(data, dtype=np.int16)
        if a.size % 2:
            a = a[:-1]
        if a.size == 0:
            return b""
        mono = a.reshape(-1, 2).astype(np.float32).mean(axis=1)
        x = np.concatenate([self._tail, mono])
        y = np.convolve(x, _TAPS, mode="valid")  # len(y) == len(mono)
        self._tail = x[-(len(_TAPS) - 1):]
        out = y[self._phase::3]
        self._phase = (self._phase - y.size) % 3
        return np.round(out).clip(-32768, 32767).astype(np.int16).tobytes()


class FrameAssembler:
    """Turns arbitrary-size PCM chunks into fixed FRAME_BYTES blocks."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def push(self, pcm: bytes) -> list[bytes]:
        self._buf += pcm
        frames = []
        while len(self._buf) >= FRAME_BYTES:
            frames.append(bytes(self._buf[:FRAME_BYTES]))
            del self._buf[:FRAME_BYTES]
        return frames


class SpeechTracker:
    """Per-user VAD state machine.

    Feeding 30 ms frames returns a completed utterance (16 kHz mono s16
    bytes, pre-roll included) once trailing silence exceeds the threshold,
    or the max utterance length is reached.  ``consecutive_speech_ms`` is
    exposed for barge-in detection.
    """

    def __init__(
        self,
        silence_ms: int = 700,
        min_speech_ms: int = 250,
        max_utterance_ms: int = 15000,
        pre_roll_ms: int = 240,
        aggressiveness: int = 2,
    ) -> None:
        self._silence_limit = silence_ms
        self._min_speech = min_speech_ms
        self._max_utterance_ms = max_utterance_ms
        self._vad = webrtcvad.Vad(aggressiveness)
        self._ring: deque[bytes] = deque(maxlen=max(1, pre_roll_ms // FRAME_MS))
        self._speech = bytearray()
        self._speech_ms = 0
        self._silence_ms = 0
        self._in_speech = False
        self._consecutive_speech_ms = 0

    @property
    def consecutive_speech_ms(self) -> int:
        return self._consecutive_speech_ms

    def feed(self, frame: bytes) -> tuple[bytes | None, bool]:
        """Returns (utterance_or_None, is_speech_this_frame)."""
        try:
            is_speech = self._vad.is_speech(frame, SAMPLE_RATE)
        except Exception:  # noqa: BLE001 - malformed frame must not kill the sink
            is_speech = False

        if is_speech:
            self._consecutive_speech_ms += FRAME_MS
        else:
            self._consecutive_speech_ms = 0

        self._ring.append(frame)

        if not self._in_speech:
            if is_speech:
                self._in_speech = True
                self._speech = bytearray()
                for pre in self._ring:  # include the pre-roll
                    self._speech += pre
                self._speech_ms = FRAME_MS * self._ring.maxlen
                self._silence_ms = 0
            return None, is_speech

        self._speech += frame
        if is_speech:
            self._speech_ms += FRAME_MS
            self._silence_ms = 0
        else:
            self._silence_ms += FRAME_MS

        total_ms = (len(self._speech) // 2) * 1000 // SAMPLE_RATE
        if self._silence_ms >= self._silence_limit or total_ms >= self._max_utterance_ms:
            utterance = bytes(self._speech)
            had_speech = self._speech_ms >= self._min_speech
            self._reset()
            if had_speech:
                return utterance, is_speech
            return None, is_speech
        return None, is_speech

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    def flush(self) -> bytes | None:
        """End the current utterance now (the sender stopped transmitting).

        Discord clients send no packets while silent, so the trailing silence
        that normally ends an utterance never arrives; the sink calls this
        from a timer instead.
        """
        if not self._in_speech:
            return None
        utterance = bytes(self._speech)
        had_speech = self._speech_ms >= self._min_speech
        self._reset()
        self._consecutive_speech_ms = 0
        return utterance if had_speech else None

    def _reset(self) -> None:
        self._speech = bytearray()
        self._speech_ms = 0
        self._silence_ms = 0
        self._in_speech = False


def pcm16k_to_float32(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
