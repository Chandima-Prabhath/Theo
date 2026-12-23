"""Text-to-speech provider chain: Phonon (fast, self-hosted) -> Edge (cloud).

Same public surface as ``EdgeTTS`` (``synthesize``, ``voice_for``,
``apply_catalog``) so the rest of the bot does not care which engine answers.

Which engine speaks a line is decided by ONE thing, the engine order
(``cfg.tts_order``, e.g. "phonon,edge"), skipping engines that do not speak the
language or are cooling down after a failure. A saved voice only chooses the
voice *inside* an engine (``phonon_voice`` for Phonon, ``tts_voice_override``
for Edge); it never changes which engine is used. Picking a voice through
``choose`` also puts that voice's engine first, so "I picked a Phonon voice"
and "Phonon speaks" can never disagree.

Older versions let a saved Edge voice silently force Edge for every sentence,
which is why Phonon looked like it was ignored. That no longer happens.

Per-call voices (``/tts test voice:...``, previews) are honoured as given:
``phonon:<Name>`` uses Phonon, anything else uses Edge.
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

PHONON_PREFIX = "phonon:"


def sniff_ext(audio: bytes) -> str:
    """File extension matching the audio container (WAV from Phonon, MP3 from Edge)."""
    if audio[:4] == b"RIFF":
        return ".wav"
    return ".mp3"


def _pct(value: str) -> int:
    try:
        return int(str(value).strip().rstrip("%"))
    except ValueError:
        return 0


def wav_filters(cfg: Config) -> str:
    """ffmpeg ``-af`` chain that gives Phonon audio the speed/volume chosen for Edge.

    Edge applies rate and volume on the server; Phonon has no such knobs, so the
    same settings are applied while playing. Pitch has no cheap equivalent and is
    left alone. Empty string when nothing needs changing.
    """
    parts: list[str] = []
    rate = _pct(cfg.tts_rate)
    if rate:
        parts.append(f"atempo={max(0.5, min(2.0, 1 + rate / 100)):.3f}")
    vol = _pct(cfg.tts_volume)
    if vol:
        parts.append(f"volume={max(0.1, 1 + vol / 100):.2f}")
    return ",".join(parts)


class TTSRouter:
    def __init__(self, cfg: Config, catalog: VoiceCatalog | None = None) -> None:
        self.cfg = cfg
        self.edge = EdgeTTS(cfg, catalog)
        self._phonon_gate = asyncio.Lock()
        self.phonon = PhononTTS(cfg)
        self._down_until: dict[str, float] = {}
        self.last_engine: str | None = None
        self.last_latency_s: float | None = None
        self.last_voice: str | None = None

    # ---- EdgeTTS-compatible surface -------------------------------------

    @property
    def catalog(self) -> VoiceCatalog:
        return self.edge.catalog

    def apply_catalog(self) -> None:
        self.edge.apply_catalog()

    def voice_for(self, language: str | None) -> str:
        engine = self._plan(language, None)[0]
        if engine == "phonon":
            return f"{PHONON_PREFIX}{self.phonon.voice_name(self._phonon_choice())}"
        return self.edge.voice_for(language)

    # ---- voices -----------------------------------------------------------

    def _phonon_choice(self) -> str:
        """The Phonon voice to use: a legacy ``phonon:Name`` override, else ``phonon_voice``."""
        override = self.cfg.tts_voice_override or ""
        if override.lower().startswith(PHONON_PREFIX):
            return override[len(PHONON_PREFIX):]
        return self.cfg.phonon_voice

    def find_voice(self, name: str) -> tuple[str, str] | None:
        """(engine, canonical voice name) for a voice either engine offers, else None."""
        n = (name or "").strip()
        if not n:
            return None
        bare = n[len(PHONON_PREFIX):] if n.lower().startswith(PHONON_PREFIX) else n
        for v in self.phonon.voices:
            if v.lower() == bare.lower():
                return "phonon", v
        if not n.lower().startswith(PHONON_PREFIX):
            hit = self.catalog.get(n)
            if hit:
                return "edge", hit["name"]
        return None

    def choose(self, settings, name: str) -> tuple[str, str] | None:
        """Make ``name`` Theo's voice: saves it and puts its engine first. None if unknown."""
        found = self.find_voice(name)
        if found is None:
            return None
        engine, canonical = found
        if engine == "phonon":
            changes = {"phonon_voice": canonical, "tts_order": "phonon,edge"}
            if (self.cfg.tts_voice_override or "").lower().startswith(PHONON_PREFIX):
                changes["tts_voice_override"] = ""  # legacy marker, replaced by phonon_voice
        else:
            changes = {"tts_voice_override": canonical,
                       "tts_order": "edge,phonon" if self.phonon.enabled else "edge"}
        settings.set(**changes)
        return found

    # ---- routing ----------------------------------------------------------

    def _order(self) -> list[str]:
        names = [n.strip() for n in self.cfg.tts_order.replace(";", ",").split(",")]
        out = [n for n in names if n in ("phonon", "edge")]
        out = out or ["edge"]
        if (self.cfg.tts_voice_override or "").lower().startswith(PHONON_PREFIX) and "phonon" in out:
            out.remove("phonon")  # a legacy "phonon:Name" override means "Phonon first"
            out.insert(0, "phonon")
        return out

    def _plan(self, language: str | None, voice: str | None) -> list[str]:
        """Engines to try, best first. Edge is always last so something can speak."""
        if voice:  # an explicit voice for this one call (previews, /tts test): honour it
            if voice.lower().startswith(PHONON_PREFIX):
                return ["phonon", "edge"] if self.phonon.enabled else ["edge"]
            return ["edge"]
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

    async def _phonon_whole(self, text: str, voice: str) -> bytes:
        """Whole-clip Phonon synthesis that takes its turn (the server does one request at a time), waits out
        "busy" answers and retries one real failure, so a busy moment never sends the HUD voice to Edge."""
        async with self._phonon_gate:
            busy, tries, last = 0, 0, None
            while tries < 2:
                try:
                    return await asyncio.to_thread(self.phonon.synthesize_sync, text, voice)
                except Exception as exc:  # noqa: BLE001
                    last = exc
                    if ("429" in str(exc) or "busy" in str(exc)) and busy < 8:
                        busy += 1
                        await asyncio.sleep(0.25 * busy)
                        continue
                    tries += 1
            raise last  # type: ignore[misc]

    async def synthesize(self, text: str, language: str | None = None, *, voice: str | None = None) -> bytes:
        plan = self._plan(language, voice)
        explicit_phonon = bool(voice) and voice.lower().startswith(PHONON_PREFIX)
        last: Exception | None = None
        for i, engine in enumerate(plan):
            t0 = time.monotonic()
            try:
                if engine == "phonon":
                    wanted = voice if explicit_phonon else self._phonon_choice()
                    audio = await self._phonon_whole(text, wanted)
                else:
                    edge_voice = voice if voice and not explicit_phonon else None
                    audio = await self.edge.synthesize(text, language, voice=edge_voice)
            except Exception as exc:  # noqa: BLE001
                last = exc
                if engine == "phonon":
                    self._phonon_fails = getattr(self, "_phonon_fails", 0) + 1
                    if self._phonon_fails >= 2:
                        self._down_until["phonon"] = time.monotonic() + self.cfg.llm_cooldown_s
                if i + 1 < len(plan):
                    log.warning("tts %s failed (%s); falling back to %s", engine, exc, plan[i + 1])
                continue
            if audio:
                self._down_until.pop(engine, None)
                if engine == "phonon":
                    self._phonon_fails = 0
                self.last_engine = engine
                self.last_latency_s = time.monotonic() - t0
                return audio
            return b""
        raise RuntimeError(f"all TTS engines failed: {last!r}")

    # ---- one reply, one voice ---------------------------------------------

    def plan_reply(self, language: str | None) -> list[str]:
        """Engines for a whole reply, best first. Chosen once so a reply is not split across voices."""
        return self._plan(language, None)

    async def start_clip(self, text: str, language: str | None, engine: str):
        """Begin making audio for one chunk with ``engine``.

        Returns bytes (Edge) or an ``AudioStream`` that is already receiving audio (Phonon).
        Raises if the engine cannot produce any. Phonon gets one retry; it is only put on
        cooldown after two failures in a row, so a single slow chunk does not turn it off.
        """
        if engine == "phonon":
            last: Exception | None = None
            # The Phonon server handles ONE request at a time and answers 429 "server_busy"
            # otherwise, so requests go through a gate that stays closed until the previous
            # clip has been fully received (it is near-instant, so playback never waits long).
            gate = self._phonon_gate
            await gate.acquire()
            released = False

            def _release() -> None:
                nonlocal released
                if not released:
                    released = True
                    gate.release()

            try:
                busy_waits = 0
                attempt = 0
                while attempt < 2:
                    stream = self.phonon.stream(text, self._phonon_choice())
                    ok = await asyncio.to_thread(stream.wait_first, self.cfg.phonon_timeout_s + 2)
                    if ok:
                        self._phonon_fails = 0
                        self._down_until.pop("phonon", None)
                        self.last_engine, self.last_latency_s = "phonon", stream.first_byte_s

                        async def _hold(st=stream):
                            try:
                                await asyncio.to_thread(st.wait_done, 60)
                            finally:
                                _release()

                        asyncio.ensure_future(_hold())
                        return stream
                    stream.close()
                    last = stream.error or TimeoutError("no audio before the timeout")
                    if ("429" in str(last) or "busy" in str(last)) and busy_waits < 8:
                        busy_waits += 1  # still finishing something else: wait, don't count a failure
                        await asyncio.sleep(0.25 * busy_waits)
                        continue
                    attempt += 1
                    log.warning("phonon chunk failed (%s)%s", last, "; retrying" if attempt < 2 else "")
            except BaseException:
                _release()
                raise
            _release()
            self._phonon_fails = getattr(self, "_phonon_fails", 0) + 1
            if self._phonon_fails >= 2:
                self._down_until["phonon"] = time.monotonic() + self.cfg.llm_cooldown_s
            raise RuntimeError(f"phonon failed: {last!r}")
        t0 = time.monotonic()
        audio = await self.edge.synthesize(text, language)
        self.last_engine, self.last_latency_s = "edge", time.monotonic() - t0
        return audio

    # ---- status -----------------------------------------------------------

    def status_line(self) -> str:
        parts = []
        for n in self._order():
            if n == "phonon":
                if self.phonon.enabled:
                    parts.append(f"phonon({self.phonon.voice_name(self._phonon_choice())})")
            else:
                parts.append(f"edge({self.edge.voice_for(self.cfg.stt_language)})")
        last = f" · last: {self.last_engine} {self.last_latency_s:.1f}s" if self.last_engine and self.last_latency_s else ""
        return " → ".join(parts) + last

    def explain(self) -> str:
        """Why the next sentence will come from the engine it will come from."""
        lang = self.cfg.stt_language
        plan = self._plan(lang, None)
        lines = [f"engine order: `{self.cfg.tts_order}` → next sentence: **{plan[0]}** (`{self.voice_for(lang)}`)"]
        if not self.phonon.enabled:
            lines.append("phonon: off (`PHONON_BASE_URL` is empty in .env)")
        else:
            cool = self._down_until.get("phonon", 0.0) - time.monotonic()
            state = f"cooling down {cool:.0f}s after a failure" if cool > 0 else "ok"
            langs = ",".join(self.cfg.phonon_languages)
            lines.append(f"phonon: {state} · {len(self.phonon.voices)} voices · speaks `{langs}` · voice `{self._phonon_choice()}`")
            if plan[0] != "phonon":
                if "phonon" not in self._order():
                    lines.append("→ Phonon is not in the engine order. Run `/tts engine phonon,edge`.")
                elif not self.phonon.supports(lang):
                    lines.append(f"→ Phonon does not speak `{lang}` (PHONON_LANGUAGES).")
                elif cool > 0:
                    lines.append("→ Phonon failed recently; Edge covers until the cooldown ends.")
        if self.cfg.tts_voice_override and not self.cfg.tts_voice_override.lower().startswith(PHONON_PREFIX):
            lines.append(f"edge voice: `{self.cfg.tts_voice_override}` (only used when Edge speaks)")
        if self.last_engine:
            lines.append(f"last sentence: {self.last_engine} in {self.last_latency_s or 0:.1f}s")
        return "\n".join(lines)

    async def probe(self) -> str:
        return await asyncio.to_thread(self.phonon.probe)
