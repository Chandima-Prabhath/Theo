"""Phonon TTS (self-hosted, OpenAI-compatible) client.

Phonon (gradium-ai/xn-ptts) is a small on-device TTS model; its Docker image
``ghcr.io/gradium-ai/ptts-openai-server`` exposes

    POST /v1/audio/speech   {"input": ..., "voice": ..., "response_format": "wav"}
    GET  /v1/audio/voices

and answers with WAV audio. It speaks one language per server (``PTTS_LANG``),
so Theo only sends it text in ``PHONON_LANGUAGES`` and leaves the rest to Edge.
"""
from __future__ import annotations

import logging
import time

import requests

from theo.config import Config

log = logging.getLogger("theo.phonon")


class PhononError(RuntimeError):
    pass


class PhononTTS:
    name = "phonon"

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._session = requests.Session()
        self._voices: list[str] = []
        self.last_latency_s: float | None = None

    # ------------------------------------------------------------- settings

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.phonon_base_url)

    @property
    def voices(self) -> list[str]:
        """Voice names the server reported at the last probe (empty until it has been reached)."""
        return list(self._voices)

    @property
    def base(self) -> str:
        b = self.cfg.phonon_base_url.rstrip("/")
        return b if b.endswith("/v1") else b + "/v1"

    def supports(self, language: str | None) -> bool:
        """Text in ``language`` (ISO code or None = assume the default) can be spoken."""
        if not self.enabled:
            return False
        if not language:
            return True
        return language[:2].lower() in self.cfg.phonon_languages

    def voice_name(self, requested: str | None = None) -> str:
        want = (requested or self.cfg.phonon_voice or "").strip()
        if want.lower().startswith("phonon:"):
            want = want[7:]
        if self._voices and want and want.lower() not in {v.lower() for v in self._voices}:
            log.warning("phonon voice %r not served (have %s); using %r", want, self._voices, self._voices[0])
            return self._voices[0]
        return want or (self._voices[0] if self._voices else "default")

    # ----------------------------------------------------------------- API

    def synthesize_sync(self, text: str, voice: str | None = None) -> bytes:
        text = text.replace("\r", " ").replace("\n", " ").strip()
        if not text:
            return b""
        t0 = time.monotonic()
        try:
            r = self._session.post(
                f"{self.base}/audio/speech",
                json={
                    "model": "phonon",
                    "input": text,
                    "voice": self.voice_name(voice),
                    "response_format": "wav",
                },
                timeout=(2.0, self.cfg.phonon_timeout_s),
            )
        except requests.RequestException as exc:
            raise PhononError(f"unreachable: {exc.__class__.__name__}: {exc}") from exc
        if r.status_code != 200:
            raise PhononError(f"HTTP {r.status_code}: {r.text[:200]}")
        if not r.content:
            raise PhononError("empty audio")
        self.last_latency_s = time.monotonic() - t0
        return r.content

    def probe(self) -> str:
        """One line for the startup log: is the server up, which voices does it serve?"""
        if not self.enabled:
            return "disabled (PHONON_BASE_URL is empty)"
        try:
            r = self._session.get(f"{self.base}/audio/voices", timeout=3)
            r.raise_for_status()
            self._voices = _parse_voices(r.json())
        except (requests.RequestException, ValueError) as exc:
            hint = ""
            if isinstance(exc, requests.ConnectionError):
                hint = (
                    " If Theo runs outside Docker, publish the port (ports: '8880:8880') "
                    "and use http://localhost:8880; if it runs in Docker, join the same network "
                    "and use http://phonon-tts:8880."
                )
            return f"not reachable at {self.cfg.phonon_base_url} ({exc.__class__.__name__}).{hint}"
        voices = ", ".join(self._voices) or "none listed"
        return f"ready at {self.cfg.phonon_base_url}, voices: {voices}"


def _parse_voices(body) -> list[str]:
    """Voice names from the server's answer (list of names, or of {id|name|voice_id} objects)."""
    items = body
    if isinstance(body, dict):
        items = body.get("voices") or body.get("data") or []
    out: list[str] = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            name = item.get("id") or item.get("name") or item.get("voice_id") or item.get("voice")
            if name:
                out.append(str(name))
    return out
