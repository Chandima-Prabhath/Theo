"""Environment-driven configuration for Theo.

All settings come from environment variables (load .env via python-dotenv),
so no secret is ever committed to the repository.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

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


@dataclass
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

    # TTS tuning (edge-tts syntax: rate "+10%", pitch "-5Hz", volume "+0%")
    tts_voice_override: str = ""  # set by /tts voice; beats the per-language defaults
    tts_rate: str = "+0%"
    tts_pitch: str = "+0Hz"
    tts_volume: str = "+0%"

    # access control (see theo/access.py). owner_ids comes from THEO_OWNER_IDS;
    # access_config is edited with /access and saved in settings.json
    owner_ids: tuple[int, ...] = ()
    access_config: dict = field(default_factory=dict)

    # who-is-talking-to-whom (see theo/voice/awareness.py)
    follow_up_s: float = 15.0  # a reply within this long after Theo spoke to you is a follow-up
    room_context_s: float = 90.0  # how far back "recent room chatter" reaches
    auto_setup: bool = True  # create Theo's access roles in every server on startup

    # LLM providers, tried in this order ("nim,ollama"; change live with /llm)
    llm_order: str = "nim,ollama"
    llm_cooldown_s: float = 30.0  # a failed provider is skipped for this long
    # self-hosted backup (Ollama): small models only, this runs on CPU
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:3b"
    ollama_timeout_s: float = 60.0
    # HUD: live screen for Theo (off by default: it shows live conversation)
    hud_enabled: bool = False
    hud_host: str = "127.0.0.1"
    hud_port: int = 8765
    hud_voice: bool = True  # Theo speaks through the browser when nobody is in a call
    hud_public_url: str = ""  # e.g. https://hud.example.com, used when building the /hud link
    hud_token: str = ""  # legacy, unused: the HUD now logs in with one-time passports (/hud link)
    hud_viewer_token: str = ""  # optional: a view-only shared secret for headless viewers (OBS); empty = off
    # extra personality text appended to Theo's prompt, e.g. "You are a woman called Theo; you love astronomy."
    persona_extra: str = ""
    # memory (see theo/memory): a SQLite file next to the bot
    memory_enabled: bool = True
    memory_path: str = "theo_memory.db"
    memory_budget_chars: int = 1400  # how much memory goes into each prompt (small models: keep it small)
    memory_scene_idle_s: float = 180.0  # a conversation is "over" after this much silence
    greet_on_join: bool = True  # say hello to known people when they join the call
    greet_cooldown_s: float = 6 * 3600
    # TTS engines, tried in this order ("phonon,edge"; change live with /tts engine)
    tts_order: str = "phonon,edge"
    # Phonon: self-hosted OpenAI-compatible TTS. Empty URL = not used.
    phonon_base_url: str = ""
    phonon_voice: str = "Zoey"
    phonon_languages: tuple[str, ...] = ("en",)  # languages the Phonon server speaks (PTTS_LANG)
    phonon_timeout_s: float = 20.0
    # IANA timezone Theo reports times in (empty = the host's own)
    timezone: str = ""

    # free web access (see theo/web): search ddgs -> DuckDuckGo HTML -> Wikipedia, no API keys
    web_enabled: bool = True
    web_search_order: str = "ddgs,html,wikipedia"
    web_timeout_s: float = 12.0
    web_max_bytes: int = 1_500_000
    web_cache_s: float = 600.0
    web_searches_per_10min: int = 20
    web_allow_private: bool = False  # tests only: lets the fetcher reach 127.0.0.1

    # the desk: Theo's workspace on the HUD (windows survive restarts in this file; empty = memory only)
    desk_path: str = "theo_desk.json"

    # Theo's free time (see theo/life): she explores, journals and sets her own goals when idle
    life_enabled: bool = True
    life_db_path: str = "theo_life.db"
    life_tick_s: float = 420.0  # how often she considers doing something on her own
    life_idle_s: float = 90.0  # ...but only after this long without anyone talking to her
    life_max_steps: int = 6  # tool calls she may chain in one free-time episode
    life_episodes_per_hour: int = 6  # hard budget so a free LLM tier is never burned through
    life_may_speak: bool = True  # may she say something out loud when someone is in the call?
    life_speak_cooldown_s: float = 900.0
    life_sleep: bool = True  # tidy her own mind when nobody is around, once a day
    life_sleep_idle_s: float = 1800.0
    life_thoughts: bool = True  # quiet background thoughts (cheap, capped)
    life_thoughts_per_hour: int = 6
    life_chat_quiet_s: float = 35.0  # silence in the call before she may start talking
    life_chat_gap_s: float = 150.0  # minimum time between conversation starters (grows if nobody answers)

    # resilience
    nim_timeout_s: float = 30.0
    pacer_enabled: bool = True
    pacer_rpm: int = 180
    pacer_tpm: int = 11000
    pacer_latency_hi_s: float = 4.0
    pacer_latency_lo_s: float = 3.0
    pacer_db_path: str = "pacer_state.db"
    episode_tpm: int = 9000
    vm_fuel: int = 2_000_000_000
    vm_timeout_s: float = 5.0
    vm_memory_mb: int = 64
    vm_output_cap: int = 65536
    vm_isolate: bool = False
    javy_path: str = ""
    workspace_enabled: bool = True
    workspace_path: str = "/srv/theo/workspace"
    workspace_file_cap: int = 262144
    workspace_total_cap: int = 52428800
    episode_wall_s: float = 45.0
    filler_after_s: float = 5.0  # say "One moment" if the LLM takes longer (0 = off)
    turn_timeout_s: float = 90.0  # hard cap for one whole turn
    stale_utterance_s: float = 30.0  # drop queued speech older than this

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
            nim_max_tool_iterations=_int("NIM_MAX_TOOL_ITERATIONS", 6),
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
            tts_rate=os.environ.get("EDGE_TTS_RATE", "+0%"),
            tts_pitch=os.environ.get("EDGE_TTS_PITCH", "+0Hz"),
            tts_volume=os.environ.get("EDGE_TTS_VOLUME", "+0%"),
            owner_ids=tuple(int(x) for x in _csv("THEO_OWNER_IDS", "") if x.isdigit()),
            follow_up_s=_float("FOLLOW_UP_S", 15.0),
            room_context_s=_float("ROOM_CONTEXT_S", 90.0),
            auto_setup=_bool("AUTO_SETUP", True),
            llm_order=os.environ.get("LLM_PROVIDERS", "nim,ollama").strip().lower(),
            llm_cooldown_s=_float("LLM_COOLDOWN_S", 30.0),
            ollama_base_url=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
            ollama_model=os.environ.get("OLLAMA_MODEL", "qwen2.5:3b"),
            ollama_timeout_s=_float("OLLAMA_TIMEOUT_S", 60.0),
            timezone=os.environ.get("THEO_TIMEZONE", "").strip(),
            web_enabled=_bool("WEB_ENABLED", True),
            web_search_order=os.environ.get("WEB_SEARCH_ORDER", "ddgs,html,wikipedia").strip().lower(),
            web_timeout_s=_float("WEB_TIMEOUT_S", 12.0),
            web_max_bytes=_int("WEB_MAX_BYTES", 1_500_000),
            web_cache_s=_float("WEB_CACHE_S", 600.0),
            web_searches_per_10min=_int("WEB_SEARCHES_PER_10MIN", 20),
            desk_path=os.environ.get("DESK_PATH", "theo_desk.json").strip(),
            life_enabled=_bool("LIFE_ENABLED", True),
            life_db_path=os.environ.get("LIFE_DB_PATH", "theo_life.db").strip(),
            life_tick_s=_float("LIFE_TICK_S", 420.0),
            life_idle_s=_float("LIFE_IDLE_S", 90.0),
            life_max_steps=_int("LIFE_MAX_STEPS", 6),
            life_episodes_per_hour=_int("LIFE_EPISODES_PER_HOUR", 6),
            life_may_speak=_bool("LIFE_MAY_SPEAK", True),
            life_speak_cooldown_s=_float("LIFE_SPEAK_COOLDOWN_S", 900.0),
            life_sleep=_bool("LIFE_SLEEP", True),
            life_sleep_idle_s=_float("LIFE_SLEEP_IDLE_S", 1800.0),
            life_thoughts=_bool("LIFE_THOUGHTS", True),
            life_thoughts_per_hour=_int("LIFE_THOUGHTS_PER_HOUR", 6),
            life_chat_quiet_s=_float("LIFE_CHAT_QUIET_S", 35.0),
            life_chat_gap_s=_float("LIFE_CHAT_GAP_S", 150.0),
            persona_extra=os.environ.get("THEO_PERSONA_EXTRA", "").strip(),
            hud_enabled=_bool("HUD_ENABLED", False),
            hud_host=os.environ.get("HUD_HOST", "127.0.0.1").strip(),
            hud_port=int(_float("HUD_PORT", 8765)),
            hud_voice=os.environ.get("HUD_VOICE", "1").strip().lower() not in ("0", "false", "no", "off"),
            hud_public_url=os.environ.get("HUD_PUBLIC_URL", "").strip().rstrip("/"),
            hud_token=os.environ.get("HUD_TOKEN", "").strip(),
            hud_viewer_token=os.environ.get("HUD_VIEWER_TOKEN", "").strip(),
            memory_enabled=_bool("MEMORY_ENABLED", True),
            memory_path=os.environ.get("MEMORY_PATH", "theo_memory.db"),
            memory_budget_chars=int(_float("MEMORY_BUDGET_CHARS", 1400)),
            memory_scene_idle_s=_float("MEMORY_SCENE_IDLE_S", 180.0),
            greet_on_join=_bool("GREET_ON_JOIN", True),
            greet_cooldown_s=_float("GREET_COOLDOWN_S", 6 * 3600),
            tts_order=os.environ.get("TTS_PROVIDERS", "phonon,edge").strip().lower(),
            phonon_base_url=os.environ.get("PHONON_BASE_URL", "").strip().rstrip("/"),
            phonon_voice=os.environ.get("PHONON_VOICE", "Zoey").strip(),
            phonon_languages=tuple(x.strip().lower()[:2] for x in _csv("PHONON_LANGUAGES", "en") if x.strip()),
            phonon_timeout_s=_float("PHONON_TIMEOUT_S", 20.0),
            nim_timeout_s=_float("NIM_TIMEOUT_S", 30.0),
            pacer_enabled=os.environ.get("PACER", "1").strip().lower() not in ("0", "false", "no", "off"),
            pacer_rpm=int(_float("PACER_RPM", 40)),
            pacer_tpm=int(_float("PACER_TPM", 500000)),
            pacer_latency_hi_s=_float("PACER_LATENCY_HI_S", 10.0),
            pacer_latency_lo_s=_float("PACER_LATENCY_LO_S", 6.0),
            pacer_db_path=os.environ.get("PACER_DB_PATH", "pacer_state.db").strip(),
            episode_tpm=int(_float("EPISODE_TPM", 9000)),
            vm_fuel=int(_float("VM_FUEL", 2_000_000_000)),
            vm_timeout_s=_float("VM_TIMEOUT_S", 5.0),
            vm_memory_mb=int(_float("VM_MEMORY_MB", 64)),
            vm_output_cap=int(_float("VM_OUTPUT_CAP", 65536)),
            vm_isolate=os.environ.get("VM_ISOLATE", "0").strip().lower() in ("1", "true", "yes", "on"),
            javy_path=os.environ.get("JAVY_PATH", "").strip(),
            workspace_enabled=os.environ.get("WORKSPACE", "1").strip().lower() not in ("0", "false", "no", "off"),
            workspace_path=os.environ.get("WORKSPACE_PATH", "/srv/theo/workspace").strip(),
            workspace_file_cap=int(_float("WORKSPACE_FILE_CAP", 262144)),
            workspace_total_cap=int(_float("WORKSPACE_TOTAL_CAP", 52428800)),
            episode_wall_s=_float("EPISODE_WALL_S", 45.0),
            filler_after_s=_float("FILLER_AFTER_S", 5.0),
            turn_timeout_s=_float("TURN_TIMEOUT_S", 90.0),
            stale_utterance_s=_float("STALE_UTTERANCE_S", 30.0),
        )

    @property
    def web_search_providers(self) -> list[str]:
        return [n.strip() for n in self.web_search_order.replace(";", ",").split(",") if n.strip()]

    @property
    def providers(self) -> list[str]:
        """Provider names in priority order, unknown names dropped."""
        out: list[str] = []
        for name in self.llm_order.replace(";", ",").split(","):
            name = name.strip().lower()
            if name in ("nim", "ollama") and name not in out:
                out.append(name)
        return out

    def validate(self) -> list[str]:
        """Returns a list of human-readable problems (empty means OK)."""
        problems = []
        if not self.discord_token:
            problems.append("DISCORD_TOKEN is not set (get one from the Discord dev portal).")
        providers = self.providers
        if not providers:
            problems.append("LLM_PROVIDERS must list at least one of: nim, ollama")
        if "nim" in providers and not self.nvidia_api_key:
            problems.append(
                "NVIDIA_API_KEY is not set (get one from build.nvidia.com), "
                "or set LLM_PROVIDERS=ollama to run fully self-hosted."
            )
        if self.timezone:
            try:
                from zoneinfo import ZoneInfo

                ZoneInfo(self.timezone)
            except Exception:  # noqa: BLE001
                problems.append(f"THEO_TIMEZONE '{self.timezone}' is not a valid IANA timezone (e.g. Asia/Colombo)")
        if self.stt_language not in STT_LANGUAGES:
            problems.append(
                f"STT_LANGUAGE '{self.stt_language}' has no moonshine model; "
                f"choose one of: {', '.join(STT_LANGUAGES)}"
            )
        if self.wake_mode not in {"auto", "always", "off"}:
            problems.append(f"WAKE_MODE '{self.wake_mode}' must be auto, always or off")
        return problems
