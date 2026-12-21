import asyncio
import time

import pytest

from theo.voice.chunking import split_for_speech
from theo.voice.phonon import AudioStream, PhononTTS
from theo.voice.router import TTSRouter
from theo.voice.spoken import speakable
from tests.fakeservers import WAV, PhononHandler, make
from tests.test_providers import cfg_for, phonon  # noqa: F401  (fixture)


# ------------------------------------------------------------------ speakable

@pytest.mark.parametrize("raw,expected", [
    ("**Bold** and *waves* hello 😀", "Bold and hello"),
    ("Check [the docs](https://example.com/x) now", "Check the docs now"),
    ("See https://www.example.com/a/b?c=1 for more", "See example.com for more"),
    ("# Title\n- one\n- two\n3. three", "Title. one. two. three."),
    ("It costs $5 or $1.5M, up 20% vs. last year", "It costs 5 dollars or 1.5 million dollars, up 20 percent versus last year"),
    ("You have 1,200 points from 3-5 games", "You have 1200 points from 3 to 5 games"),
    ("Use `ls -la` here", "Use ls -la here"),
    ("code:\n```py\nprint(1)\n```\ndone", "code: done"),
    ("It works — mostly", "It works, mostly"),
    ("Tom & Jerry, e.g. cats", "Tom and Jerry, for example cats"),
])
def test_speakable(raw, expected):
    assert speakable(raw).rstrip(".") == expected.rstrip(".")


def test_stage_directions_are_not_spoken():
    assert speakable("*writes a quiet journal entry* I feel calm.") == "I feel calm."


# ------------------------------------------------------------------- chunking

def test_chunks_are_short_and_complete():
    text = " ".join(f"This is sentence number {i} and it has a few words in it." for i in range(12))
    chunks = split_for_speech(text)
    assert all(len(c) <= 220 for c in chunks)
    assert " ".join(chunks) == text
    assert len(chunks[0]) <= 120  # first sound comes quickly


def test_one_endless_sentence_is_cut_at_clauses():
    text = ", ".join(f"and then another thing happened number {i}" for i in range(20)) + "."
    chunks = split_for_speech(text)
    assert len(chunks) > 1 and all(len(c) <= 220 for c in chunks)


# ------------------------------------------------------------------- streaming

def test_audio_stream_reads_in_order_and_ends():
    s = AudioStream()
    s.push(b"abcdef")
    s.push(b"gh")
    s.finish()
    assert s.read(4) == b"abcd" and s.read(4) == b"ef" and s.read(4) == b"gh" and s.read(4) == b""


def test_phonon_stream_collects_audio(phonon):
    p = PhononTTS(cfg_for(phonon_base_url=phonon.url))
    st = p.stream("hello there")
    assert st.wait_first(5) and st.collect() == WAV and st.error is None


def test_phonon_stream_failure_is_reported(phonon):
    phonon.httpd.fail = True
    st = PhononTTS(cfg_for(phonon_base_url=phonon.url)).stream("hello")
    assert st.wait_first(5) is False and st.error is not None


def test_router_clip_streams_phonon_and_retries_once(phonon):
    r = TTSRouter(cfg_for(phonon_base_url=phonon.url, tts_order="phonon,edge", tts_voice_override=""))
    clip = asyncio.run(r.start_clip("hello", "en", "phonon"))
    assert isinstance(clip, AudioStream) and clip.collect() == WAV and r.last_engine == "phonon"
    phonon.httpd.fail = True
    n = len(phonon.requests)
    with pytest.raises(RuntimeError):
        asyncio.run(r.start_clip("hello", "en", "phonon"))
    assert len(phonon.requests) == n + 2  # one try plus one retry
    assert "phonon" not in r._down_until  # a single failed chunk does not switch Phonon off
    with pytest.raises(RuntimeError):
        asyncio.run(r.start_clip("hello", "en", "phonon"))
    assert "phonon" in r._down_until  # two in a row does


def test_plan_is_fixed_for_a_reply(phonon):
    r = TTSRouter(cfg_for(phonon_base_url=phonon.url, tts_order="phonon,edge", tts_voice_override=""))
    assert r.plan_reply("en") == ["phonon", "edge"]


def test_phonon_requests_are_serialised():
    """Phonon answers 429 when two requests overlap, so a second clip waits for the first."""
    import asyncio
    from types import SimpleNamespace
    from theo.voice.phonon import AudioStream
    from theo.voice.router import TTSRouter

    r = TTSRouter.__new__(TTSRouter)
    r._phonon_gate = asyncio.Lock()
    r._down_until = {}
    r._phonon_fails = 0
    r.cfg = SimpleNamespace(phonon_timeout_s=1, llm_cooldown_s=5)
    r._phonon_choice = lambda: "v"
    active, peak, streams = [0], [0], []

    def fake_stream(text, voice):
        st = AudioStream()
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        streams.append(st)
        st.push(b"RIFFxxxx")
        return st

    r.phonon = SimpleNamespace(stream=fake_stream)

    async def main():
        a = await r.start_clip("one", None, "phonon")
        t = asyncio.ensure_future(r.start_clip("two", None, "phonon"))
        await asyncio.sleep(0.1)
        assert not t.done()  # gated while the first clip is still arriving
        active[0] -= 1
        streams[0].finish()
        b = await asyncio.wait_for(t, 3)
        streams[1].finish()
        return a, b

    asyncio.run(main())
    assert peak[0] == 1


def test_voice_shape_drops_chatter_and_caps_length():
    from theo.voice.spoken import voice_shape
    r = ("What would you like to know? I'm happy to chat about whatever's on your mind. I could tell you a bit "
         "about what I'm into lately. Or if you have something specific in mind, I'm all ears.")
    out = voice_shape(r, "I'm doing fine")
    assert "all ears" not in out and "happy to" not in out
    long = " ".join(f"This is sentence number {i} about nothing much." for i in range(10))
    assert len(voice_shape(long, "hi").split()) <= 60
    assert len(voice_shape(long, "explain it to me").split()) > len(voice_shape(long, "hi").split())
    assert voice_shape("Sure thing! It's done.", "") == "It's done."
    assert voice_shape("Nope.", "") == "Nope."


def test_voice_shape_finishes_thoughts_and_drops_repeated_openers():
    from theo.voice.spoken import opener_of, voice_shape
    assert voice_shape("Point taken. If nobody talked to me, I'd just be...") == "Point taken."
    assert voice_shape("Honestly? It's a cool idea. Really.", "", ("honestly",)).startswith("It's a cool")
    assert voice_shape("Honestly? It's a cool idea. Really.", "", ()).startswith("Honestly")
    assert opener_of("Honestly? yes") == "honestly"
