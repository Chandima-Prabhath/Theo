"""Drives VoiceSession._handle_utterance with fakes (no Discord, no models)."""
import asyncio
from types import SimpleNamespace as NS

import numpy as np

from theo.access import AccessManager, Level
from theo.config import Config
from theo.llm.client import NIMResponse, ToolCall
from theo.llm.tools import build_default_registry
from theo.memory.manager import MemoryManager
from theo.settings import SettingsStore
from theo.voice.session import VoiceSession


def person(uid, display, role_ids=()):
    guild = NS(id=1, owner_id=999)
    return NS(id=uid, display_name=display, name=display.lower(), bot=False, guild=guild,
              roles=[NS(id=r) for r in role_ids],
              guild_permissions=NS(administrator=False, manage_guild=False))


class FakeNIM:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = 0

    def chat(self, messages, tools=None, **kw):
        self.calls += 1
        self.last_system = messages[0]["content"]
        return self.responses.pop(0)


def build(tmp_path, nim, humans, said):
    cfg = Config.load()
    cfg.filler_after_s = 0
    store = SettingsStore(cfg, str(tmp_path / "s.json"))
    torn = []

    async def teardown(gid, reason=""):
        torn.append(reason)

    bot = NS(user=NS(id=100), access=AccessManager(cfg, store), settings=store,
             memory=MemoryManager(cfg, None, ":memory:"), cfg=cfg,
             voices=NS(search=lambda *a, **k: [], __len__=lambda s: 0), teardown_session=teardown)
    stt = NS(transcribe=lambda audio: (said.pop(0), "en"))
    s = VoiceSession(cfg, bot, NS(id=1), NS(members=humans, id=5), stt, None, nim, build_default_registry())
    spoken = []

    async def speak(text, language=None):
        spoken.append(text)

    s.speak = speak
    return s, spoken, torn


AUDIO = np.zeros(16000, dtype=np.float32)


def say(session, who):
    asyncio.run(session._handle_utterance(who, AUDIO))


def test_wake_word_answers_and_chatter_is_ignored(tmp_path):
    alex, sam = person(1, "Alex"), person(2, "Sam")
    nim = FakeNIM(NIMResponse(content="It is noon."))
    s, spoken, _ = build(tmp_path, nim, [alex, sam], ["Theo what time is it", "Alex are you coming tonight"])
    say(s, alex)
    assert spoken == ["It is noon."] and nim.calls == 1
    say(s, sam)  # Sam talks to Alex, no wake word, not unlocked
    assert nim.calls == 1 and spoken == ["It is noon."]


def test_room_chatter_reaches_the_model_but_only_when_addressed(tmp_path):
    alex, sam = person(1, "Alex"), person(2, "Sam")
    nim = FakeNIM(NIMResponse(content="Sure."))
    s, spoken, _ = build(tmp_path, nim, [alex, sam], ["we should order pizza", "Theo any topping ideas"])
    say(s, sam)
    assert nim.calls == 0
    say(s, alex)
    assert "Sam" in nim.last_system and "order pizza" in nim.last_system
    assert "Alex (member)" in nim.last_system


def test_ambiguous_followup_can_stay_silent_and_leaves_no_trace(tmp_path):
    alex, sam = person(1, "Alex"), person(2, "Sam")
    nim = FakeNIM(NIMResponse(content="Noon."), NIMResponse(content="<silent>"))
    s, spoken, _ = build(tmp_path, nim, [alex, sam], ["Theo what time is it", "haha yeah that was funny"])
    say(s, alex)
    s.tracker._clock = lambda: __import__("time").monotonic() + 60  # long after Theo's answer
    before = len(s.history.messages)
    say(s, alex)
    assert nim.calls == 2 and spoken == ["Noon."]  # nothing spoken the second time
    assert "NOT meant for you" in nim.last_system
    assert len(s.history.messages) == before


def test_single_human_never_needs_wake_word(tmp_path):
    alex = person(1, "Alex")
    nim = FakeNIM(NIMResponse(content="Hi!"))
    s, spoken, _ = build(tmp_path, nim, [alex], ["hello there"])
    say(s, alex)
    assert spoken == ["Hi!"]
    assert "NOT meant for you" not in nim.last_system


def test_blocked_user_is_ignored_before_stt(tmp_path):
    bad = person(3, "Mallory", role_ids=[77])
    alex = person(1, "Alex")
    nim = FakeNIM(NIMResponse(content="x"))
    said = ["Theo hello"]
    s, spoken, _ = build(tmp_path, nim, [alex, bad], said)
    s.bot.access.set_role(1, 77, Level.BLOCKED)
    say(s, bad)
    assert nim.calls == 0 and said == ["Theo hello"]  # transcriber was never even called


def test_guest_is_denied_leave_but_trusted_leaves_after_speaking(tmp_path):
    leave = ToolCall(id="1", name="leave_voice_channel", arguments={})
    for role_levels, expect_leave in (((), False), ((10,), True)):
        trusted = person(1, "Alex", role_ids=role_levels)
        nim = FakeNIM(NIMResponse(tool_calls=[leave]), NIMResponse(content="Bye!"))
        s, spoken, torn = build(tmp_path, nim, [trusted], ["please leave the call"])
        s.bot.access.set_role(1, 10, Level.TRUSTED)
        s.bot.access.set_default(1, Level.GUEST)
        say(s, trusted)

        assert spoken == ["Bye!"]
        assert s.leave_requested is False  # consumed by after_turn
        denied = any(
            m["role"] == "tool" and "PERMISSION DENIED" in m["content"] for m in s.history.messages
        )
        assert denied is (not expect_leave)


def test_spoken_exchange_is_remembered_and_shapes_the_next_prompt(tmp_path):
    alex = person(1, "Alex")
    nim = FakeNIM(NIMResponse(content="Nice one."), NIMResponse(content="Still guitar, right?"))
    s, spoken, _ = build(tmp_path, nim, [alex], ["I just started learning guitar", "what do I play again"])
    say(s, alex)
    assert s.bot.memory.store.rapport(s.bot.memory.person(alex))["interactions"] == 1
    s.bot.memory.store.add_fact(s.bot.memory.person(alex), "Alex plays guitar", importance=0.8)
    say(s, alex)
    assert "WHAT YOU REMEMBER" in nim.last_system and "plays guitar" in nim.last_system
    assert "talked 1 time before this chat" in nim.last_system


def test_private_memory_is_not_in_the_prompt_when_others_are_present(tmp_path):
    alex, sam = person(1, "Alex"), person(2, "Sam")
    nim = FakeNIM(NIMResponse(content="ok"), NIMResponse(content="ok"))
    s, _, _ = build(tmp_path, nim, [alex, sam], ["Theo hi there", "hi theo"])
    s.bot.memory.store.add_fact(s.bot.memory.person(alex), "Alex is in therapy", importance=0.9, visibility="private")
    say(s, alex)
    assert "therapy" not in nim.last_system  # Sam is in the call
    s.channel.members = [alex]
    s.unlock.unlock(alex.id)
    say(s, alex)
    assert "therapy" in nim.last_system  # alone now


def test_typed_hud_line_skips_stt_needs_no_wake_word_and_keeps_the_users_level(tmp_path):
    alex, sam = person(1, "Alex"), person(2, "Sam")
    nim = FakeNIM(NIMResponse(content="Typed reply."))
    s, spoken, _ = build(tmp_path, nim, [alex, sam], [])  # STT would raise if it were called
    seen = []
    s.bot.life = NS(touch=lambda: seen.append("touch"), inner_block=lambda: "", greeting_inner=lambda: "")
    s.bot.cfg.owner_ids = (1,)  # Alex is the owner; the HUD session is logged in as Alex, so that level applies
    asyncio.run(s._handle_utterance(alex, "what time is it"))
    assert spoken == ["Typed reply."] and nim.calls == 1
    assert "owner" in nim.last_system.lower()
    assert seen == ["touch"]
