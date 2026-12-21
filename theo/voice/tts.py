"""edge-tts wrapper: neural voices, mp3 bytes out, runtime-adjustable.

Voice resolution order for a reply:
  1. an explicit voice argument (used by /tts test),
  2. the user's chosen voice (``cfg.tts_voice_override``, set by /tts voice),
  3. a per-language default that is validated against the live voice catalog,
  4. ``cfg.tts_default_voice``.
Rate / pitch / volume come from the config and can be changed with /tts.
"""
from __future__ import annotations

import asyncio
import logging
import re

import edge_tts

from theo.config import Config
from theo.voice.voices import VoiceCatalog

log = logging.getLogger("theo.tts")

LANGUAGE_VOICES = {
    "en": "en-US-AriaNeural",
    "si": "si-LK-ThiliniNeural",  # Sinhala (Sri Lanka)
    "ta": "ta-LK-SaranyaNeural",  # Tamil (Sri Lanka)
    "zh": "zh-CN-XiaoxiaoNeural",
    "hi": "hi-IN-SwaraNeural",
    "ja": "ja-JP-NanamiNeural",
    "ko": "ko-KR-SunHiNeural",
    "de": "de-DE-TanjaNeural",
    "fr": "fr-FR-YvetteNeural",
    "es": "es-ES-ElviraNeural",
    "ru": "ru-RU-SvetlanaNeural",
    "ar": "ar-SA-ZariyahNeural",
}

_RATE_RE = re.compile(r"^[+-]\d{1,3}%$")
_PITCH_RE = re.compile(r"^[+-]\d{1,3}Hz$")


def valid_rate(s: str) -> bool:
    return bool(_RATE_RE.match(s))


def valid_pitch(s: str) -> bool:
    return bool(_PITCH_RE.match(s))


class EdgeTTS:
    """Synthesizes text to mp3 bytes via the free Edge TTS service."""

    def __init__(self, cfg: Config, catalog: VoiceCatalog | None = None) -> None:
        self.cfg = cfg
        self.catalog = catalog if catalog is not None else VoiceCatalog()
        self._lang_voices = dict(LANGUAGE_VOICES)
        self.apply_catalog()

    def apply_catalog(self) -> None:
        """Replace per-language defaults the service no longer offers."""
        if not len(self.catalog):
            return
        for lang, voice in list(self._lang_voices.items()):
            if self.catalog.get(voice) is None:
                better = self.catalog.best_for_language(lang)
                if better:
                    log.info("voice %s is not offered any more; using %s for '%s'", voice, better, lang)
                    self._lang_voices[lang] = better

    def voice_for(self, language: str | None) -> str:
        override = self.cfg.tts_voice_override
        if override and not override.lower().startswith("phonon:"):  # "phonon:..." is not an Edge voice
            return override
        if language:
            voice = self._lang_voices.get(language[:2].lower())
            if voice:
                return voice
        return self.cfg.tts_default_voice

    async def synthesize(
        self, text: str, language: str | None = None, *, voice: str | None = None
    ) -> bytes:
        """Returns the full mp3 payload for ``text`` (comma-safe, CRLF-free)."""
        text = text.replace("\r", " ").replace("\n", " ").strip()
        if not text:
            return b""
        chosen = voice or self.voice_for(language)
        candidates = [chosen]
        if voice is None and self.cfg.tts_default_voice != chosen:
            candidates.append(self.cfg.tts_default_voice)  # fallback if a voice breaks
        last_exc: Exception | None = None
        for attempt in range(3):
            name = candidates[0] if attempt == 0 else candidates[-1]
            try:
                chunks = bytearray()
                communicate = edge_tts.Communicate(
                    text,
                    name,
                    rate=self.cfg.tts_rate,
                    pitch=self.cfg.tts_pitch,
                    volume=self.cfg.tts_volume,
                )
                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        chunks.extend(chunk["data"])
                if chunks:
                    log.debug("edge-tts %s: %d bytes", name, len(chunks))
                    return bytes(chunks)
                last_exc = RuntimeError("edge-tts returned no audio")
            except Exception as exc:  # noqa: BLE001 - network / service errors
                last_exc = exc
            log.warning("edge-tts attempt %d/3 failed (%s): %r", attempt + 1, name, last_exc)
            await asyncio.sleep(0.5 * (attempt + 1))
        raise RuntimeError(f"edge-tts failed after 3 attempts: {last_exc!r}")
