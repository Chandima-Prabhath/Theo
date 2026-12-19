"""Live catalog of Microsoft Edge neural voices.

The authoritative list comes from ``edge_tts.list_voices()`` (fetched at
startup, cached to ``voices_cache.json`` so the bot still knows the voices when
offline). Nothing here is hard-coded: names and locales are whatever the
service reports.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import edge_tts

log = logging.getLogger("theo.voices")

CACHE_PATH = Path("voices_cache.json")


def _slim(v: dict) -> dict:
    tag = v.get("VoiceTag") or {}
    return {
        "name": v.get("ShortName", ""),
        "locale": v.get("Locale", ""),
        "gender": v.get("Gender", ""),
        "friendly": v.get("FriendlyName", ""),
        "personalities": ", ".join(tag.get("VoicePersonalities") or []),
    }


class VoiceCatalog:
    def __init__(self, cache_path: Path = CACHE_PATH) -> None:
        self.cache_path = cache_path
        self.voices: list[dict] = []
        self.source = "empty"  # empty | cache | live
        self._load_cache()

    # ------------------------------------------------------------- loading

    def _load_cache(self) -> None:
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                self.voices = data
                self.source = "cache"
                log.info("edge-tts voice catalog: %d voices from cache", len(data))
        except (OSError, ValueError):
            pass

    async def refresh(self) -> bool:
        """Fetch the live list. Returns False (keeping the cache) on failure."""
        try:
            raw = await asyncio.wait_for(edge_tts.list_voices(), timeout=25)
        except Exception as exc:  # noqa: BLE001
            log.warning("could not fetch edge-tts voice list (%r); using %s", exc, self.source)
            return False
        voices = [s for s in map(_slim, raw) if s["name"]]
        if not voices:
            return False
        self.voices, self.source = voices, "live"
        try:
            self.cache_path.write_text(json.dumps(voices, ensure_ascii=False), encoding="utf-8")
        except OSError:
            log.debug("could not write voice cache", exc_info=True)
        log.info(
            "edge-tts voice catalog: %d voices, %d locales (live)",
            len(voices), len(self.locales()),
        )
        return True

    # -------------------------------------------------------------- queries

    def __len__(self) -> int:
        return len(self.voices)

    def get(self, name: str) -> dict | None:
        low = name.lower()
        return next((v for v in self.voices if v["name"].lower() == low), None)

    def locales(self) -> list[str]:
        return sorted({v["locale"] for v in self.voices})

    def search(self, query: str = "", locale: str = "", gender: str = "", limit: int = 25) -> list[dict]:
        q, loc, g = query.lower().strip(), locale.lower().strip(), gender.lower().strip()
        out = []
        for v in self.voices:
            if loc and not v["locale"].lower().startswith(loc):
                continue
            if g and v["gender"].lower() != g:
                continue
            hay = f'{v["name"]} {v["friendly"]} {v["personalities"]}'.lower()
            if q and q not in hay:
                continue
            out.append(v)
        # multilingual voices first (they can speak any language), then by name
        out.sort(key=lambda v: ("Multilingual" not in v["name"], v["name"]))
        return out[:limit]

    def best_for_language(self, lang: str) -> str | None:
        """A sensible voice for a bare language code like 'de' (female first)."""
        cands = [v for v in self.voices if v["locale"].lower().startswith(lang.lower() + "-")]
        cands.sort(key=lambda v: (v["gender"] != "Female", "Multilingual" in v["name"], v["name"]))
        return cands[0]["name"] if cands else None
