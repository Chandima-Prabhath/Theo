"""Text-to-speech provider chain: Phonon (fast, self-hosted) -> Edge (cloud).

Same public surface as ``EdgeTTS`` (``synthesize``, ``voice_for``,
``apply_catalog``) so the rest of the bot does not care which engine answers.

Which engine speaks a given line:
  * a voice chosen with ``/tts voice`` (an Edge name) always uses Edge;
    ``phonon:<Name>`` always uses Phonon,
  * otherwise the order in ``cfg.tts_order`` ("phonon,edge"), skipping engines
    that do not speak the language or are cooling down after a failure.
"""
from __future__ import annotations

import asyncio
import logging
import time

from theo.config import Config
from theo.voice.phonon import PhononTTS
from theo.voice.tts import EdgeTTS
from theo.voice.voices import VoiceCatalog

log = logging.getLogger("theo.tts")


def sniff_ext(audio: bytes) -> str:
    """File extension matching the audio container (WAV from Phonon, MP3 from Edge)."""
    if audio[:4] == b"RIFF":
        return ".wav"
    return ".mp3"


class TTSRouter:
    def __init__(self, cfg: Config, catalog: VoiceCatalog | None = None) -> None:
        self.cfg = cfg
        self.edge = EdgeTTS(cfg, catalog)
        self.phonon = PhononTTS(cfg)
        self._down_until: dict[str, float] = {}
        self.last_engine: str | None = None
        self.last_latency_s: float | None = None

    # ---- EdgeTTS-compatible surface -------------------------------------

    @property
    def catalog(self) -> VoiceCatalog:
        return self.edge.catalog

    def apply_catalog(self) -> None:
        self.edge.apply_catalog()

    def voice_for(self, language: str | None) -> str:
        engine = self._plan(language, None)[0]
        if engine == "phonon":
            return f"phonon:{self.phonon.voice_name()}"
        return self.edge.voice_for(language)

    # ---- routing ----------------------------------------------------------

    def _order(self) -> list[str]:
        names = [n.strip() for n in self.cfg.tts_order.replace(";", ",").split(",")]
        out = [n for n in names if n in ("phonon", "edge")]
        return out or ["edge"]

    def _plan(self, language: str | None, voice: str | None) -> list[str]:
        """Engines to try, best first. Edge is always last so something can speak."""
        chosen = voice or self.cfg.tts_voice_override
        if chosen:
            if chosen.lower().startswith("phonon:"):
                return ["phonon", "edge"] if self.phonon.enabled else ["edge"]
            return ["edge"]  # an explicit Edge voice: honour it
        now = time.monotonic()
        ready, cooling = [], []
        for name in self._order():
            if name == "phonon" and not self.phonon.supports(language):
                continue
            (cooling if self._down_until.get(name, 0.0) > now and name != "edge" else ready).append(name)
        plan = ready + cooling
        if "edge" not in plan:
            plan.append("edge")
        return plan

    async def synthesize(self, text: str, language: str | None = None, *, voice: str | None = None) -> bytes:
        plan = self._plan(language, voice)
        last: Exception | None = None
        for i, engine in enumerate(plan):
            t0 = time.monotonic()
            try:
                if engine == "phonon":
                    audio = await asyncio.to_thread(self.phonon.synthesize_sync, text, voice or self.cfg.tts_voice_override or None)
                else:
                    audio = await self.edge.synthesize(text, language, voice=voice if voice and not voice.lower().startswith("phonon:") else None)
            except Exception as exc:  # noqa: BLE001
                last = exc
                if engine == "phonon":
                    self._down_until["phonon"] = time.monotonic() + self.cfg.llm_cooldown_s
                if i + 1 < len(plan):
                    log.warning("tts %s failed (%s); falling back to %s", engine, exc, plan[i + 1])
                continue
            if audio:
                self._down_until.pop(engine, None)
                self.last_engine = engine
                self.last_latency_s = time.monotonic() - t0
                return audio
            return b""
        raise RuntimeError(f"all TTS engines failed: {last!r}")

    # ---- status -----------------------------------------------------------

    def status_line(self) -> str:
        order = " -> ".join(n for n in self._order() if n != "phonon" or self.phonon.enabled)
        last = f" · last: {self.last_engine} {self.last_latency_s:.1f}s" if self.last_engine and self.last_latency_s else ""
        return f"{order}{last}"

    async def probe(self) -> str:
        return await asyncio.to_thread(self.phonon.probe)
