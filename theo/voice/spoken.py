"""Turn written text into something a voice can say.

The model is told to talk like a person, but chat habits leak through (markdown, lists,
links, emoji, stage directions, symbols). ``speakable`` is the safety net: whatever the
model wrote, the TTS engine only ever sees plain spoken English.
"""
from __future__ import annotations

import re

_FENCE = re.compile(r"```.*?(?:```|$)", re.S)
_INLINE_CODE = re.compile(r"`([^`]*)`")
_LINK = re.compile(r"\[([^\]]+)\]\((?:[^)]+)\)")
_URL = re.compile(r"https?://([^\s/)>\]]+)[^\s)>\]]*")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.M)
_QUOTE = re.compile(r"^\s*>\s?", re.M)
_BULLET = re.compile(r"^\s*(?:[-*•–]|\d{1,2}[.)])\s+", re.M)
_ACTION = re.compile(r"(?<![\w*])\*(?!\s)([^*\n]{1,120}?)(?<!\s)\*(?![\w*])")  # *waves*, *thinks*
_EMOJI = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF\U0000FE0F\U0000200D\U00002B50\U00002B06]+"
)
_NUM_COMMA = re.compile(r"(?<=\d),(?=\d{3}\b)")
_MONEY = re.compile(r"\$\s?(\d+(?:\.\d+)?)(?:\s?([kKmMbB])\b)?")
_PCT = re.compile(r"(\d+(?:\.\d+)?)\s?%")
_RANGE = re.compile(r"(?<=\d)\s?[–-]\s?(?=\d)")
_UNITS = {"k": "thousand", "m": "million", "b": "billion"}

_WORDS = [
    (re.compile(r"\be\.g\.", re.I), "for example"),
    (re.compile(r"\bi\.e\.", re.I), "that is"),
    (re.compile(r"\betc\.?", re.I), "and so on"),
    (re.compile(r"\bvs\.?(?=\s)", re.I), "versus"),
    (re.compile(r"\bw/o\b", re.I), "without"),
    (re.compile(r"\bw/(?=\s)", re.I), "with "),
    (re.compile(r"\bapprox\.", re.I), "about"),
    (re.compile(r"\s&\s"), " and "),
    (re.compile(r"\s\+\s"), " plus "),
    (re.compile(r"\s=\s"), " equals "),
    (re.compile(r"(?<=\w)/(?=\w)"), " slash "),
    (re.compile(r"(?<=\d)\s?°C"), " degrees"),
    (re.compile(r"(?<=\d)\s?°F"), " degrees fahrenheit"),
    (re.compile(r"\bTL;?DR\b", re.I), "short version"),
]


def _money(m: re.Match) -> str:
    unit = _UNITS.get((m.group(2) or "").lower(), "")
    return f"{m.group(1)} {unit} dollars".replace("  ", " ")


def speakable(text: str) -> str:
    """Plain spoken text: no markdown, links, code, emoji or symbols; list items become sentences."""
    t = text or ""
    t = _FENCE.sub(" ", t)
    t = _INLINE_CODE.sub(r"\1", t)
    t = _LINK.sub(r"\1", t)
    t = _URL.sub(lambda m: m.group(1).removeprefix("www."), t)
    t = _HEADING.sub("", t)
    t = _QUOTE.sub("", t)
    t = _BULLET.sub("", t)
    t = _ACTION.sub("", t)  # stage directions such as *writes in journal* are not speech
    t = re.sub(r"[*_~]{1,3}([^*_~\n]+)[*_~]{1,3}", r"\1", t)
    t = t.replace("*", "").replace("~", "").replace("|", ", ")
    t = _EMOJI.sub("", t)
    t = _NUM_COMMA.sub("", t)
    t = _MONEY.sub(_money, t)
    t = _PCT.sub(r"\1 percent", t)
    t = _RANGE.sub(" to ", t)
    for rx, rep in _WORDS:
        t = rx.sub(rep, t)
    t = t.replace("—", ", ").replace("–", ", ").replace(" - ", ", ").replace("…", "...").replace(":,", ":").replace(",,", ",")
    # each remaining line is its own sentence; "a line without an ending" gets a full stop
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    lines = [ln if re.search(r"[.!?:;,]$", ln) else ln + "." for ln in lines]
    t = " ".join(lines)
    t = re.sub(r":\s*(?=[A-Z])", ". ", t)
    t = re.sub(r"\s+([,.!?;])", r"\1", t)
    t = re.sub(r"([,.!?;])(?:\s*[,.;])+", r"\1", t) if not "..." in t else t
    return re.sub(r"\s+", " ", t).strip()


# ---------------------------------------------------------------------------
# Spoken-reply shaping: models drift into customer-service chatter, so the reply is
# trimmed in code as well as in the prompt.

_SENT = re.compile(r"(?<=[.!?])[\"')\]]*\s+")
_OPENER = re.compile(
    r"^\s*(?:certainly|sure thing|sure|of course|absolutely|great question|good question|no problem)[,!.]\s+", re.I)
_FILLER_SENT = re.compile(
    r"\b(?:i'?m all ears|i'?m (?:always )?happy to|happy to help|here to help|feel free|let me know|"
    r"how can i (?:help|assist)|what would you like|is there anything|anything else|anything specific|"
    r"if you(?:'ve| have)? got (?:something|anything)|if you(?:'d| would) like me to|"
    r"i can tell you (?:a bit|more) about)\b", re.I)
_EXPLAIN = re.compile(
    r"\b(explain|tell me (?:about|a|more)|story|why|how (?:do|does|did|can|to)|describe|walk me|"
    r"what(?:'s| is) (?:the|a)|summar|list|steps?|history|difference)\b", re.I)


_TIC = re.compile(r"^\s*(honestly|look|heh|ha|well|right|so|fair enough|oh)\b[,.?!:;\-\u2014 ]+", re.I)


def opener_of(text: str) -> str:
    """First word or two of a reply, lower-cased, used to notice repeated habits."""
    m = re.match(r"\s*([A-Za-z']+(?:\s+[A-Za-z']+)?)", text or "")
    return m.group(1).lower() if m else ""


def voice_shape(reply: str, user_text: str = "", recent_openers: tuple = ()) -> str:
    """Trim a reply to something a person would say: no stock openers or offers, short."""
    text = (reply or "").strip()
    if not text:
        return text
    text = _OPENER.sub("", text, count=1)
    m = _TIC.match(text)
    if m and any(o.split()[0] == m.group(1).lower().split()[0] for o in recent_openers if o) and len(text) > m.end() + 8:
        text = text[m.end():]  # same pet opener as a recent reply: drop it
    sentences = [x.strip() for x in _SENT.split(text) if x.strip()]
    # a thought that trails off ("I'd just be...") or was cut off is dropped when there is more; else tidied
    def _dangling(x: str) -> bool:
        return x.endswith(("...", "\u2026")) or not re.search(r"[.!?][\"')\]]*$", x)
    while len(sentences) > 1 and _dangling(sentences[-1]):
        sentences.pop()
    if len(sentences) <= 1:
        one = sentences[0] if sentences else text
        if _dangling(one):
            q = one.rstrip().endswith("?")
            one = one.rstrip(" .\u2026")
            one = one[:1].upper() + one[1:] + ("?" if q else ".")
        return one
    kept = [x for x in sentences if not _FILLER_SENT.search(x)] or sentences[:1]
    longer = bool(_EXPLAIN.search(user_text or ""))
    max_sent, max_words = (6, 110) if longer else (3, 55)
    out, words = [], 0
    for x in kept:
        w = len(x.split())
        if out and (len(out) >= max_sent or words + w > max_words):
            break
        out.append(x)
        words += w
    shaped = " ".join(out)
    return shaped[:1].upper() + shaped[1:] if shaped else text
