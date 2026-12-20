import asyncio

import pytest

from theo.config import Config
from theo.llm.client import NIMClient, NIMError, OllamaClient
from theo.llm.failover import FailoverLLM
from theo.voice.chunking import split_for_speech
from theo.voice.phonon import PhononTTS, _parse_voices
from theo.voice.router import TTSRouter, sniff_ext
from theo.voice.transcript import clean, is_noise
from tests.fakeservers import WAV, OllamaHandler, PhononHandler, make

MSGS = [{"role": "user", "content": "time?"}]


@pytest.fixture
def ollama():
    srv = make(OllamaHandler)
    srv.httpd.mode = "ok"
    yield srv
    srv.close()


@pytest.fixture
def phonon():
    srv = make(PhononHandler)
    srv.httpd.fail = False
    yield srv
    srv.close()


def cfg_for(**kw):
    cfg = Config.load()
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


# ------------------------------------------------------------------ LLM

def test_ollama_answers_and_strips_think(ollama):
    c = OllamaClient(cfg_for(ollama_base_url=ollama.url))
    r = c.chat(MSGS)
    assert r.text == "It is noon."
    assert ollama.requests[0]["model"] == c.cfg.ollama_model
    assert "reasoning_effort" not in ollama.requests[0]
    assert "Authorization" not in c._session.headers


def test_ollama_tool_call_with_object_arguments(ollama):
    ollama.httpd.mode = "tools"
    c = OllamaClient(cfg_for(ollama_base_url=ollama.url))
    r = c.chat(MSGS, [{"type": "function", "function": {"name": "get_current_time"}}])
    assert r.tool_calls[0].name == "get_current_time"
    assert r.tool_calls[0].arguments == {"tz": "x"} and r.tool_calls[0].id
    assert ollama.requests[0]["stream"] is False  # tools are requested non-streamed


def test_ollama_model_without_tools_falls_back_to_plain_chat(ollama):
    ollama.httpd.mode = "notools"
    c = OllamaClient(cfg_for(ollama_base_url=ollama.url))
    tools = [{"type": "function", "function": {"name": "x"}}]
    assert c.chat(MSGS, tools).text == "It is noon."
    c.chat(MSGS, tools)  # remembered: no second failed attempt
    assert sum(1 for r in ollama.requests if r.get("tools")) == 1


def test_ollama_probe(ollama):
    assert "ready" in OllamaClient(cfg_for(ollama_base_url=ollama.url, ollama_model="qwen2.5:3b")).probe()
    assert "ollama pull" in OllamaClient(cfg_for(ollama_base_url=ollama.url, ollama_model="phi3")).probe()
    assert "not reachable" in OllamaClient(cfg_for(ollama_base_url="http://127.0.0.1:1")).probe()


class Boom(NIMClient):
    name = "nim"
    model = "boom"
    calls = 0

    def __init__(self):
        pass

    def chat(self, *a, **k):
        Boom.calls += 1
        raise NIMError("HTTP 503")


def test_failover_uses_ollama_when_nim_is_down_then_skips_nim(ollama):
    cfg = cfg_for(ollama_base_url=ollama.url, llm_order="nim,ollama", llm_cooldown_s=60)
    llm = FailoverLLM(cfg, {"nim": Boom(), "ollama": OllamaClient(cfg)})
    Boom.calls = 0
    assert llm.chat(MSGS).text == "It is noon." and llm.active == "ollama"
    assert Boom.calls == 1
    llm.chat(MSGS)
    assert Boom.calls == 1  # cooling down: not even tried first
    assert "cooling down" in llm.status_lines()[0]


def test_failover_raises_when_everything_fails():
    cfg = cfg_for(ollama_base_url="http://127.0.0.1:1", llm_order="nim,ollama")
    llm = FailoverLLM(cfg, {"nim": Boom(), "ollama": OllamaClient(cfg)})
    with pytest.raises(NIMError, match="all LLM providers failed"):
        llm.chat(MSGS, attempts=1)


def test_provider_order_parsing():
    assert cfg_for(llm_order="ollama, nim ,junk,nim").providers == ["ollama", "nim"]
    assert cfg_for(llm_order="ollama").providers == ["ollama"]


def test_ollama_only_needs_no_nvidia_key():
    cfg = cfg_for(llm_order="ollama", nvidia_api_key="", discord_token="x")
    assert not any("NVIDIA" in p for p in cfg.validate())
    assert any("NVIDIA" in p for p in cfg_for(llm_order="nim", nvidia_api_key="", discord_token="x").validate())


# ------------------------------------------------------------------ TTS

def test_phonon_synthesizes_wav(phonon):
    p = PhononTTS(cfg_for(phonon_base_url=phonon.url))
    assert "ready" in p.probe() and "Zoey" in p.probe()
    assert p.synthesize_sync("Hello") == WAV
    body = phonon.requests[0]
    assert body["input"] == "Hello" and body["voice"] == "Zoey" and body["response_format"] == "wav"
    assert p.supports("en") and p.supports(None) and not p.supports("si")


def test_phonon_disabled_without_url():
    p = PhononTTS(cfg_for(phonon_base_url=""))
    assert not p.enabled and not p.supports("en") and "disabled" in p.probe()


def test_parse_voices_shapes():
    assert _parse_voices(["a", "b"]) == ["a", "b"]
    assert _parse_voices({"data": [{"id": "Zoey"}, {"name": "Ann"}]}) == ["Zoey", "Ann"]
    assert _parse_voices({}) == []


def test_router_prefers_phonon_for_english_edge_for_others(phonon):
    r = TTSRouter(cfg_for(phonon_base_url=phonon.url, tts_order="phonon,edge", tts_voice_override=""))
    calls = []

    async def fake_edge(text, language=None, *, voice=None):
        calls.append(("edge", language, voice))
        return b"ID3mp3"

    r.edge.synthesize = fake_edge
    assert asyncio.run(r.synthesize("hi", "en")) == WAV and r.last_engine == "phonon"
    assert asyncio.run(r.synthesize("ආයුබෝවන්", "si")) == b"ID3mp3" and r.last_engine == "edge"


def test_router_falls_back_to_edge_and_cools_phonon_down(phonon):
    phonon.httpd.fail = True
    r = TTSRouter(cfg_for(phonon_base_url=phonon.url, tts_order="phonon,edge", tts_voice_override=""))

    async def fake_edge(text, language=None, *, voice=None):
        return b"ID3mp3"

    r.edge.synthesize = fake_edge
    assert asyncio.run(r.synthesize("hi", "en")) == b"ID3mp3" and r.last_engine == "edge"
    n = len(phonon.requests)
    asyncio.run(r.synthesize("hi again", "en"))
    assert len(phonon.requests) == n  # cooled down; went straight to Edge


def test_explicit_edge_voice_is_honoured(phonon):
    r = TTSRouter(cfg_for(phonon_base_url=phonon.url, tts_order="phonon,edge", tts_voice_override="en-GB-RyanNeural"))
    seen = []

    async def fake_edge(text, language=None, *, voice=None):
        seen.append(voice)
        return b"ID3mp3"

    r.edge.synthesize = fake_edge
    asyncio.run(r.synthesize("hi", "en"))
    assert not phonon.requests and r.last_engine == "edge"
    r.cfg.tts_voice_override = "phonon:Zoey"
    assert asyncio.run(r.synthesize("hi", "en")) == WAV


def test_sniff_ext():
    assert sniff_ext(WAV) == ".wav" and sniff_ext(b"ID3") == ".mp3"


def test_split_for_speech():
    assert split_for_speech("") == [] and split_for_speech("Short one.") == ["Short one."]
    text = ("It is half past one in the afternoon right now. Saturday the nineteenth. "
            "Anything else you would like to know about the day? I can also roll some dice.")
    chunks = split_for_speech(text)
    assert 2 <= len(chunks) <= 4 and " ".join(chunks) == text
    assert split_for_speech("Version 3.5 is out now. Great.")[0].startswith("Version 3.5")


# ---------------------------------------------------------- transcripts

@pytest.mark.parametrize("raw,expected", [
    ("Phew, what can you do?", "What can you do?"),
    ("the the the weather", "The weather"),
    ("Uh, um, hello there", "Hello there"),
    ("No, thank you.", "No, thank you."),
])
def test_clean(raw, expected):
    assert clean(raw) == expected


def test_noise():
    assert is_noise("Hmm.") and is_noise("  ...  ") and not is_noise("Hmm, okay then")
