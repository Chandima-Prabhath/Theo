"""Runtime settings that survive restarts.

``.env`` provides the defaults. Anything changed with a slash command is stored
in ``settings.json`` and wins over ``.env`` on the next start; ``/settings reset``
removes the overrides again. Only keys listed in ``PERSISTED`` can be stored.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from theo.config import Config

log = logging.getLogger("theo.settings")

PERSISTED: dict[str, type] = {
    "tts_voice_override": str,
    "tts_rate": str,
    "tts_pitch": str,
    "tts_volume": str,
    "stt_model": str,
    "wake_mode": str,
    "nim_model": str,
    "nim_temperature": float,
    "ollama_model": str,
    "tts_order": str,
    "phonon_voice": str,
    "hud_token": str,
    "life_enabled": bool,
    "life_may_speak": bool,
    "life_thoughts": bool,
    "life_sleep": bool,
    "llm_order": str,
    "access_config": dict,
}


class SettingsStore:
    def __init__(self, cfg: Config, path: str | None = None) -> None:
        self.cfg = cfg
        self.path = Path(path or os.environ.get("THEO_SETTINGS", "settings.json"))
        self.overrides: dict = {}

    def load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            log.exception("could not read %s; ignoring it", self.path)
            return
        for key, value in data.items():
            kind = PERSISTED.get(key)
            if kind is None:
                continue
            try:
                value = kind(value)
            except (TypeError, ValueError):
                continue
            setattr(self.cfg, key, value)
            self.overrides[key] = value
        if self.overrides:
            log.info("loaded %d saved setting(s): %s", len(self.overrides), ", ".join(self.overrides))

    def set(self, **values) -> None:
        for key, value in values.items():
            if key not in PERSISTED:
                raise KeyError(key)
            setattr(self.cfg, key, value)
            self.overrides[key] = value
        self._write()

    def reset(self, *keys: str) -> list[str]:
        """Drop overrides (everything except the access roles when no keys given); returns the cleared keys.

        Values go back to what ``.env`` / the defaults say at the next restart
        (live values for the cleared keys are restored from a fresh Config.load).
        """
        fresh = Config.load()
        cleared = []
        # a blanket reset must not silently wipe who is allowed to do what
        for key in keys or [k for k in self.overrides if k != "access_config"]:
            if key in self.overrides:
                del self.overrides[key]
                setattr(self.cfg, key, getattr(fresh, key))
                cleared.append(key)
        self._write()
        return cleared

    def _write(self) -> None:
        try:
            self.path.write_text(json.dumps(self.overrides, indent=2), encoding="utf-8")
        except OSError:
            log.exception("could not save settings to %s", self.path)
