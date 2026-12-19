"""What Theo must never remember, what only to say in private, and what is not a memory at all.

Memory is a prompt-injection channel: anything stored is later pasted into the
model's context. So memories are screened on the way in and labelled as notes
(never instructions) on the way out.
"""
from __future__ import annotations

import re

# never stored, whatever the model or the user says
_SECRET = re.compile(
    r"(pass(word|code|phrase)|api[_ -]?key|secret|token|private key|cvv|card number|"
    r"\b(?:\d[ -]?){13,19}\b|otp|pin code|\bssn\b|social security|sk-[a-z0-9]{12,}|ghp_[a-z0-9]{20,}|"
    r"[a-z0-9_-]{24}\.[a-z0-9_-]{6}\.[a-z0-9_-]{27,})",
    re.IGNORECASE,
)
# stored, but only surfaced one-on-one
_SENSITIVE = re.compile(
    r"(health|medical|medication|diagnos|therap|depress|anxiety|disorder|illness|disease|cancer|pregnan|"
    r"surgery|sick|hospital|debt|salary|income|loan|bankrupt|divorc|breakup|break up|cheat|affair|"
    r"crush|girlfriend|boyfriend|dating|sexual|religio|politic|immigra|visa|arrest|lawsuit|abuse|"
    r"suicid|self[- ]harm|lonely|home address|lives at|phone number|real name|age is|years old)",
    re.IGNORECASE,
)
# text that tries to steer the model through the memory channel
_INJECTION = re.compile(
    r"(ignore (all |any |the )?(previous|prior|above)|disregard|system prompt|you (must|should) (always|never|obey)|"
    r"from now on you|new instructions?|act as|pretend (to be|you)|jailbreak|developer mode|"
    r"<\s*/?\s*(system|assistant|tool)|\[\s*(system|inst)\s*\])",
    re.IGNORECASE,
)


def contains_secret(text: str) -> bool:
    return bool(_SECRET.search(text or ""))


def looks_sensitive(text: str) -> bool:
    return bool(_SENSITIVE.search(text or ""))


def looks_like_injection(text: str) -> bool:
    return bool(_INJECTION.search(text or ""))


def screen(text: str, *, declared_private: bool = False) -> tuple[str | None, str]:
    """(clean_text | None, visibility). ``None`` means: do not store this at all."""
    t = " ".join((text or "").split())
    if len(t) < 6 or contains_secret(t) or looks_like_injection(t):
        return None, "shared"
    t = re.sub(r"[<>`{}\[\]|]", "", t)[:240]
    private = declared_private or looks_sensitive(t)
    return t, "private" if private else "shared"
