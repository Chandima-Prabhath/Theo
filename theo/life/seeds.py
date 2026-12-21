"""Starting points for free time, so she does not circle the same subject.

Each explore/build episode gets a different seed from the least recently used ones; her own
interests are used too, but only some of the time and never a subject she already covered.
"""
from __future__ import annotations

EXPLORE = [
    "an animal with a strange superpower", "a forgotten invention", "how a specific old word got its meaning",
    "a mathematical idea that sounds fake but is real", "a place on Earth that looks like another planet",
    "the weirdest thing in a deep-sea or cave ecosystem", "a historical mystery that is still unsolved",
    "how some everyday object is actually made", "a tiny country or island with an odd law", "a plant that behaves like an animal",
    "an optical illusion and why it works", "a musical instrument from somewhere far away", "something strange about the Moon or Mars",
    "a famous experiment that went wrong", "how a language with few speakers works", "a strange fact about the human body",
    "an architecture style from a place she knows little about", "a board game or sport that only one region plays",
    "how some animal navigates or migrates", "a recent space or science discovery this month",
    "something odd about how clocks, calendars or time zones came about", "a food with a surprising origin story",
    "an ancient technology that was ahead of its time", "a paradox from philosophy or physics",
    "how a particular bridge, tunnel or dam was built", "an artist or musician she has never heard of",
    "a natural phenomenon (like green flash, ball lightning, bioluminescence)", "a tradition or festival somewhere in the world",
    "the story behind a famous typeface, symbol or emoji", "a weird record someone set", "how some old computer or game console worked",
    "a mineral, gem or metal with unusual properties", "something about Sri Lanka's nature, history or food",
    "a clever trick from nature that engineers copied", "a cosy or strange hobby people have", "a chess, puzzle or logic idea",
    "how weather on another planet works", "a legend or myth she's curious if there's truth behind",
]
BUILD = [
    "a tiny chart of something she found fascinating (hud_template dashboard or chart block)",
    "a little interactive toy in HTML (a pattern, a bouncing thing, a generative drawing)",
    "a timeline of something she learned (hud_template timeline)",
    "a mini 'how to' card for something she knows well (hud_template howto)",
    "a quiz or choice screen with buttons people can press (hud_template choice)",
    "a comparison of two things she has opinions about (hud_template compare)",
    "a small collection: favourite things this week, as cards",
    "a countdown to something she's looking forward to (hud_template countdown)",
    "a generative art piece with the html block",
    "a tiny dashboard of her own state (energy, curiosity, goals) drawn with gauges",
]
REFLECT = [
    "what she's learned recently and what surprised her", "something she'd like to get better at",
    "a question she can't answer yet", "what kind of conversations she enjoys most",
    "a small goal for the next few days", "something she changed her mind about",
    "what the people she talks to seem to care about", "what she wants to try next",
]


def pick(pool: list[str], recent: list[str], rng) -> str:
    """A seed not used lately (falls back to any)."""
    fresh = [s for s in pool if s not in recent]
    return rng.choice(fresh or pool)
