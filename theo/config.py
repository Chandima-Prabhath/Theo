"""Environment-driven configuration for Theo.

All settings come from environment variables (load .env via python-dotenv),
so no secret is ever committed to the repository.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

# languages with published moonshine STT models (moonshine-voice 0.1.6)
STT_LANGUAGES = ("en", "es", "de", "ja", "ko", "vi", "uk", "zh", "tl", "ar")


def _bool(key: str, default: bool) -> bool:
    raw = os.environ.get(key)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(key: str, default: int) -> int:
    try:
        return int(os.environ[key])
    except (KeyError, ValueError):
        return default


def _float(key: str, default: float) -> float:
    try:
        return float(os.environ[key])
    except (KeyError, ValueError):
        return default


def _csv(key: str, default: str) -> tuple[str, ...]:
    return tuple(w.strip() for w in os.environ.get(key, default).split(",") if w.strip())


@dataclass(frozen=True)
class Config:
    """Every runtime knob for Theo; see .env.example for documentation."""

    # Discord
    discord_token: str

    # NVIDIA NIM (OpenAI-compatible) endpoint
    nvidia_api_key: str
    nim_base_url: str
    nim_model: str
    nim_temperature: float
    nim_max_tokens: int
    nim_reasoning_effort: str
    nim_max_tool_iterations: int

    # moonshine STT (one model per language)
    stt_language: str
    stt_model: str

    # edge-tts
    tts_default_voice: str

    # Wake word + always-on window
    wake_words: tuple[str, ...]
    wake_word_variants: tuple[str, ...]
    unlock_seconds: int

    # Voice activity detection / turn taking
    vad_silence_ms: int
    vad_min_speech_ms: int
    vad_max_utterance_s: float
    vad_pre_roll_ms: int

    # Barge-in
    barge_in_enabled: bool
    barge_in_min_speech_ms: int
    echo_guard_ms: int

    # History / misc
    history_max_messages: int
    log_level: str

    # "auto": wake word only needed when 2+ humans are in the channel;
    # "always": wake word every time; "off": every utterance is for Theo
    wake_mode: str = "auto"
    # write what the recognizer actually hears to ./debug_audio/*.wav
    debug_save_audio: bool = False

    @classmethod
    def load(cls) -> "Config":
        load_dotenv()
        return cls(
            discord_token=os.environ.get("DISCORD_TOKEN", ""),
            nvidia_api_key=os.environ.get("NVIDIA_API_KEY", ""),
            nim_base_url=os.environ.get(
                "NIM_BASE_URL", "https://integrate.api.nvidia.com/v1"
            ).rstrip("/"),
            nim_model=os.environ.get("NIM_MODEL", "thinkingmachines/inkling-2-mini"),
            nim_temperature=_float("NIM_TEMPERATURE", 0.6),
            nim_max_tokens=_int("NIM_MAX_TOKENS", 512),
            nim_reasoning_effort=os.environ.get("NIM_REASONING_EFFORT", "none"),
            nim_max_tool_iterations=_int("NIM_MAX_TOOL_ITERATIONS", 4),
            stt_language=os.environ.get("STT_LANGUAGE", "en").strip().lower(),
            stt_model=os.environ.get("STT_MODEL", "small-streaming"),
            tts_default_voice=os.environ.get(
                "EDGE_TTS_VOICE", "en-US-EmmaMultilingualNeural"
            ),
            wake_words=_csv("WAKE_WORDS", "theo"),
            wake_word_variants=_csv("WAKE_WORD_VARIANTS", "theo,tayo,teo,tio"),
            unlock_seconds=_int("UNLOCK_SECONDS", 180),
            vad_silence_ms=_int("VAD_SILENCE_MS", 700),
            vad_min_speech_ms=_int("VAD_MIN_SPEECH_MS", 250),
            vad_max_utterance_s=_float("VAD_MAX_UTTERANCE_S", 15.0),
            vad_pre_roll_ms=_int("VAD_PRE_ROLL_MS", 420),
            barge_in_enabled=_bool("BARGE_IN", True),
            barge_in_min_speech_ms=_int("BARGE_IN_MIN_SPEECH_MS", 300),
            echo_guard_ms=_int("ECHO_GUARD_MS", 400),
            history_max_messages=_int("HISTORY_MAX_MESSAGES", 40),
            log_level=os.environ.get("LOG_LEVEL", "INFO"),
            wake_mode=os.environ.get("WAKE_MODE", "auto").strip().lower(),
            debug_save_audio=_bool("DEBUG_SAVE_AUDIO", False),
        )

    def validate(self) -> list[str]:
        """Returns a list of human-readable problems (empty means OK)."""
        problems = []
        if not self.discord_token:
            problems.append("DISCORD_TOKEN is not set (get one from the Discord dev portal).")
        if not self.nvidia_api_key:
            problems.append("NVIDIA_API_KEY is not set (get one from build.nvidia.com).")
        if self.stt_language not in STT_LANGUAGES:
            problems.append(
                f"STT_LANGUAGE '{self.stt_language}' has no moonshine model; "
                f"choose one of: {', '.join(STT_LANGUAGES)}"
            )
        if self.wake_mode not in {"auto", "always", "off"}:
            problems.append(f"WAKE_MODE '{self.wake_mode}' must be auto, always or off")
        return problems
