"""edge-tts wrapper: language-appropriate neural voices, mp3 bytes out.

Voice IDs were verified against edge-tts 7.4.2 (Katja/Denise are retired;
current names are Tanja/Yvette).  The default is a multilingual voice that
handles any language, so unmapped languages still work.
"""
from __future__ import annotations

import logging

import edge_tts

from theo.config import Config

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


class EdgeTTS:
    """Synthesizes text to mp3 bytes via the free Edge TTS service."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    def voice_for(self, language: str | None) -> str:
        if language:
            voice = LANGUAGE_VOICES.get(language[:2].lower())
            if voice:
                return voice
        return self.cfg.tts_default_voice

    async def synthesize(self, text: str, language: str | None = None) -> bytes:
        """Returns the full mp3 payload for ``text`` (comma-safe, CRLF-free)."""
        text = text.replace("\r", " ").replace("\n", " ").strip()
        if not text:
            return b""
        voice = self.voice_for(language)
        communicate = edge_tts.Communicate(text, voice)
        chunks = bytearray()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                chunks.extend(chunk["data"])
        log.debug("edge-tts %s: %d bytes", voice, len(chunks))
        return bytes(chunks)
