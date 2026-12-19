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
import re
from pathlib import Path

import edge_tts

log = logging.getLogger("theo.voices")

CACHE_PATH = Path("voices_cache.json")


# "Microsoft Emma Online (Natural) - English (United States)"
_FRIENDLY_RE = re.compile(r"-\s*(?P<lang>[^()]+?)\s*(?:\((?P<country>[^()]*(?:\([^()]*\))?[^()]*)\))?\s*$")

# a few Edge "countries" are really regions/scripts; show a real place instead
_COUNTRY_FIXES = {
    "mainland": "China",
    "hong kong sar": "Hong Kong",
    "taiwan": "Taiwan",
    "simplified": "China",
    "traditional": "Taiwan",
    "brazil": "Brazil",
}


def split_friendly(friendly: str, locale: str = "") -> tuple[str, str]:
    """(language, country) parsed from an Edge FriendlyName, with fallbacks."""
    language = country = ""
    m = _FRIENDLY_RE.search(friendly or "")
    if m:
        language = (m.group("lang") or "").strip()
        country = (m.group("country") or "").strip()
    if not language:
        language = locale.split("-")[0] if locale else ""
    if not country and "-" in locale:
        country = locale.split("-", 1)[1]
    if "," in country and "-" in locale:  # e.g. "Mandarin, Simplified": use the region code
        country = locale.split("-", 1)[1]
    country = _COUNTRY_FIXES.get(country.lower(), country)
    return language, country


def _enrich(v: dict) -> dict:
    """Add the derived ``language`` / ``country`` / ``lang`` fields (also for old caches)."""
    language, country = split_friendly(v.get("friendly", ""), v.get("locale", ""))
    v.setdefault("language", language)
    v.setdefault("country", country)
    v["lang"] = v.get("locale", "").split("-")[0].lower()
    return v


def _slim(v: dict) -> dict:
    tag = v.get("VoiceTag") or {}
    return _enrich(
        {
            "name": v.get("ShortName", ""),
            "locale": v.get("Locale", ""),
            "gender": v.get("Gender", ""),
            "friendly": v.get("FriendlyName", ""),
            "personalities": ", ".join(tag.get("VoicePersonalities") or []),
        }
    )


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
                self.voices = [_enrich(v) for v in data]
                self.source = "cache"
                log.info("edge-tts voice catalog: %d voices from cache", len(self.voices))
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

    # ---- categories (gender / language / country) ----

    def genders(self) -> list[str]:
        return sorted({v["gender"] for v in self.voices if v["gender"]})

    def languages(self, country: str = "") -> list[str]:
        """Language names (``English``), optionally only those spoken in ``country``."""
        c = country.lower().strip()
        return sorted({v["language"] for v in self.voices if v["language"] and (not c or v["country"].lower() == c)})

    def countries(self, language: str = "") -> list[str]:
        """Country names, optionally only those with a voice in ``language``."""
        lang = language.lower().strip()
        return sorted({v["country"] for v in self.voices if v["country"] and (not lang or v["language"].lower() == lang)})

    def search(
        self,
        query: str = "",
        locale: str = "",
        gender: str = "",
        limit: int = 25,
        *,
        language: str = "",
        country: str = "",
    ) -> list[dict]:
        """Filter the catalog. ``language`` / ``country`` accept the display name
        (``English``, ``Sri Lanka``) or a code (``en``, ``si-LK``) and match
        case-insensitively."""
        q, loc, g = query.lower().strip(), locale.lower().strip(), gender.lower().strip()
        lang, ctry = language.lower().strip(), country.lower().strip()
        out = []
        for v in self.voices:
            if loc and not v["locale"].lower().startswith(loc):
                continue
            if g and v["gender"].lower() != g:
                continue
            if lang and lang not in (v["language"].lower(), v["lang"]):
                continue
            if ctry and ctry not in (v["country"].lower(), v["locale"].lower().split("-")[-1]):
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
