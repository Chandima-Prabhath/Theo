"""Moonshine STT wrapper (CPU, no torch).

The native engine (``libmoonshine.so``) ships inside the ``moonshine-voice``
wheel and runs quantized ``.ort`` weights on CPU, so there is no torch /
transformers dependency at all. The only heavyweight step is the one-time
model download from the Moonshine CDN (~45 MB for ``tiny-streaming``,
cached under ``~/.cache/moonshine_voice``).

Two integration details that matter (both measured live in the dev sandbox):
- keyterms: the wake words are pushed into the recognizer via
  ``set_keyterms()``. Without this bias, clean "Theo, can you..." audio
  came back as "Do you..." in a control test; with it, the wake word is
  transcribed reliably.
- language is fixed per config (one model per language): moonshine does
  not auto-detect the language the way whisper did.

Heavy import + download are deferred to first use / ``warmup()``.
"""
from __future__ import annotations

import logging
import threading
import time
import wave
from pathlib import Path

import numpy as np

from theo.config import Config

log = logging.getLogger("theo.stt")

SAMPLE_RATE = 16000

# hyphenated arch strings accepted by string_to_model_arch()
VALID_ARCHS = ("tiny-streaming", "small-streaming", "medium-streaming", "tiny", "base")


class MoonshineSTT:
    """Loads one language model once; transcribes float32 16 kHz mono audio.

    Kept interface-compatible with the previous whisper wrapper:
    ``transcribe(audio) -> (text, language_code)``.
    """

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._transcriber = None
        self._lock = threading.Lock()  # one C handle shared by all guild sessions

    def _ensure(self):
        if self._transcriber is not None:
            return self._transcriber
        with self._lock:
            if self._transcriber is None:
                from moonshine_voice import (
                    Transcriber,
                    get_model_for_language,
                    string_to_model_arch,
                )
                from moonshine_voice.moonshine_api import ModelArch

                try:
                    arch = string_to_model_arch(self.cfg.stt_model)
                except Exception as exc:  # noqa: BLE001
                    raise RuntimeError(
                        f"STT_MODEL '{self.cfg.stt_model}' is not a moonshine "
                        f"architecture; expected one of: {', '.join(VALID_ARCHS)}"
                    ) from exc

                log.info(
                    "loading moonshine '%s' for language '%s' (CPU; first run "
                    "downloads ~tens of MB from the moonshine CDN)...",
                    self.cfg.stt_model,
                    self.cfg.stt_language,
                )
                try:
                    path, arch_loaded = get_model_for_language(
                        self.cfg.stt_language, arch
                    )
                except ValueError as exc:  # language or arch unavailable
                    raise RuntimeError(
                        f"No moonshine model for language '{self.cfg.stt_language}' "
                        f"with arch '{self.cfg.stt_model}': {exc}"
                    ) from exc

                tr = Transcriber(path, arch_loaded)

                # Bias the recognizer toward the wake words ("Theo").
                # NOTE: set_keyterms is case-sensitive (measured: "theo" does
                # nothing, "Theo" fixes the mishearing), so capitalize them.
                keyterms = [
                    w[:1].upper() + w[1:]
                    for w in dict.fromkeys(
                        (*self.cfg.wake_words, *self.cfg.wake_word_variants)
                    )
                    if w
                ]
                if keyterms:
                    try:
                        tr.set_keyterms(keyterms)
                        log.info("stt keyterms: %s", ", ".join(keyterms))
                    except Exception:  # noqa: BLE001
                        log.exception("set_keyterms failed; continuing unbiased")

                self._transcriber = tr
        return self._transcriber

    def switch_model(self, name: str) -> None:
        """Load another Moonshine architecture at runtime (blocking; run in a
        thread). On failure the previous model is restored and the error raised."""
        if name not in VALID_ARCHS:
            raise ValueError(f"unknown model '{name}'; choose one of: {', '.join(VALID_ARCHS)}")
        previous = self.cfg.stt_model
        self.close()
        self.cfg.stt_model = name
        try:
            self._ensure()
        except Exception:
            self.cfg.stt_model = previous
            self.close()
            try:
                self._ensure()
            except Exception:  # noqa: BLE001
                log.exception("could not restore previous STT model '%s'", previous)
            raise

    def warmup(self) -> None:
        """Preload (and if needed download) the model at startup."""
        self._ensure()

    def close(self) -> None:
        """Free the native handle (safe to call multiple times)."""
        with self._lock:
            if self._transcriber is not None:
                try:
                    self._transcriber.close()
                except Exception:  # noqa: BLE001
                    log.exception("failed to close transcriber")
                self._transcriber = None

    @staticmethod
    def prepare(audio: np.ndarray) -> np.ndarray:
        """Condition an utterance for the recognizer.

        Discord voice is often quiet and clipped at the edges: remove DC,
        normalize the level (bounded gain so noise is not blown up), and pad
        with a little silence so the first/last phoneme is not at the border.
        """
        a = np.asarray(audio, dtype=np.float32)
        if a.size == 0:
            return a
        a = a - a.mean()
        peak = float(np.abs(a).max())
        if peak > 1e-4:
            a = a * min(10.0, 0.8 / peak)
        pad = np.zeros(int(0.3 * SAMPLE_RATE), dtype=np.float32)
        return np.concatenate([pad, a, pad])

    def _save_debug(self, audio: np.ndarray) -> None:
        try:
            d = Path("debug_audio")
            d.mkdir(exist_ok=True)
            path = d / f"{time.strftime('%H%M%S')}_{int(time.time() * 1000) % 1000:03d}.wav"
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(SAMPLE_RATE)
                w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
        except Exception:  # noqa: BLE001
            log.exception("could not save debug audio")

    def transcribe(self, audio: np.ndarray) -> tuple[str, str | None]:
        """audio: float32 mono 16 kHz. Returns (text, language_code)."""
        tr = self._ensure()
        prepared = self.prepare(audio)
        if self.cfg.debug_save_audio:
            self._save_debug(prepared)
        samples = np.clip(prepared, -1.0, 1.0).astype(np.float32).tolist()
        t0 = time.monotonic()
        with self._lock:  # serialize the shared C handle across sessions
            transcript = tr.transcribe_without_streaming(samples, SAMPLE_RATE)
        text = " ".join(line.text.strip() for line in transcript.lines).strip()
        log.debug("stt %.2fs for %.1fs audio", time.monotonic() - t0, audio.size / SAMPLE_RATE)
        return text, self.cfg.stt_language
