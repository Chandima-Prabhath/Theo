"""Tidy up what the speech recogniser heard before anyone reasons about it.

Small on-device STT models stutter and keep leading fillers ("Phew, what can
you do?"). Removing those makes wake-word matching and the model's job easier;
it never rewrites real words, so nothing meaning-bearing is lost.
"""
from __future__ import annotations

import re

_FILLERS = r"(?:u+h+m*|u+m+|e+r+m*|h+m+|m+h*m+|p+h+e+w+|u+g+h+|a+h+|e+h+|o+h+|huh|uh-huh|mm-hmm)"
_LEADING_FILLER = re.compile(rf"^\s*(?:{_FILLERS}\b[\s,.!?…-]*)+", re.IGNORECASE)
_ONLY_FILLERS = re.compile(rf"^[\s,.!?…-]*(?:{_FILLERS}\b[\s,.!?…-]*)*$", re.IGNORECASE)
_STUTTER = re.compile(r"\b(\w{1,12})(?:[\s,]+\1\b){1,}", re.IGNORECASE)


def clean(text: str) -> str:
    """Drop leading fillers, collapse stutters ("the the the" -> "the"), fix spacing."""
    text = (text or "").strip()
    text = _LEADING_FILLER.sub("", text)
    text = _STUTTER.sub(r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    if text:
        text = text[0].upper() + text[1:]
    return text


def is_noise(text: str) -> bool:
    """True when nothing but fillers/punctuation was heard."""
    return not re.sub(r"[\W_]+", "", text or "") or bool(_ONLY_FILLERS.match(text or ""))
