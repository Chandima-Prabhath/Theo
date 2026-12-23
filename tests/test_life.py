import asyncio
import random
from types import SimpleNamespace as NS

from theo.access import Level
from theo.config import Config
from theo.hud.bus import HudBus
from theo.life import LifeLoop, LifeStore
from theo.life.drives import Drives
from theo.llm import prompts
from theo.llm.client import NIMResponse, ToolCall
from theo.llm.history import ConversationHistory
from theo.llm.tools import ToolContext, build_default_registry


def run(coro):
    return asyncio.run(coro)


class FakeNim:
    """Scripted model: each call returns the next response."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.seen_tools = []

    def chat(self, messages, tools=None, **kw):
        self.seen_tools.append([t["function"]["name"] for t in (tools or [])])
        return self.responses.pop(0)

    def order(self):
        return ["nim"]


def make_bot(tmp_path, nim=None, **cfg_over):
    cfg = Config.load()
    cfg.life_db_path = str(tmp_path / "life.db")
    cfg.desk_path = str(tmp_path / "desk.json")
    cfg.life_idle_s = 0
    for k, v in cfg_over.items():
        setattr(cfg, k, v)
    bot = NS(cfg=cfg, nim=nim, registry=build_default_registry(), hud=HudBus(cfg.desk_path), sessions={}, user=None,
             web=None)
    bot.self_model = lambda: "- test setup"
    bot.life = LifeLoop(bot)
    return bot


# ---------------------------------------------------------------- store & drives

def test_store_roundtrip(tmp_path):
    s = LifeStore(str(tmp_path / "l.db"))
    s.journal("hello")
    s.add_interest("Octopuses")
    s.add_interest("octopuses")
    s.add_goal("learn about tides")
    s.add_tell("I found a cool thing")
    assert s.recent_journal()[0]["text"] == "hello"
    assert s.interests() == ["octopuses"]
    assert s.finish_goal("tides") == 1 and s.open_goals() == []
    t = s.pending_tells()
    s.mark_told([x["id"] for x in t])
    assert s.pending_tells() == []
    assert set(s.export()) == {"journal", "interests", "goals", "episodes"}


def test_drives_move_and_persist():
    d = Drives(energy=0.5, curiosity=0.2, social=0.2)
    d.tick(3600, alone=True)
    assert d.curiosity > 0.2 and d.social > 0.2
    d.after("explore")
    assert d.curiosity < 0.45
    again = Drives.load(d.dump())
    assert abs(again.energy - d.energy) < 0.01
    assert Drives.load("garbage").energy == 0.8


def test_drives_choice_respects_audience_and_energy():
    d = Drives(energy=0.1, curiosity=1.0, social=1.0)
    rng = random.Random(1)
    picks = {d.choose(False, True, rng) for _ in range(50)}
    assert "reach_out" not in picks  # nobody there
    assert d.weights(True, False)["reach_out"] == 0.0  # not allowed to speak
    assert d.weights(False, False)["explore"] < 0.1  # too tired


# ------------------------------------------------------------------------ agent

def test_episode_uses_restricted_tools_and_journals(tmp_path):
    nim = FakeNim(
        NIMResponse(tool_calls=[ToolCall("1", "add_interest", {"name": "tide pools"})]),
        NIMResponse(content="I wandered into tide pools and liked them."),
    )
    bot = make_bot(tmp_path, nim)
    run(bot.life.live("explore"))
    assert "send_dm" not in nim.seen_tools[0] and "leave_voice_channel" not in nim.seen_tools[0]
    assert "web_search" in nim.seen_tools[0]
    assert bot.life.store.interests() == ["tide pools"]
    assert "tide pools" in bot.life.store.recent_journal(1)[0]["text"]
    assert bot.life.store.episode_count() == 1
    assert bot.hud.feed and bot.life.in_episode is False
    assert "tide pools" in bot.life.inner_block()


def test_rest_costs_no_llm_call(tmp_path):
    bot = make_bot(tmp_path, FakeNim())
    run(bot.life.live("rest"))
    assert bot.life.store.episode_count() == 1


def test_failed_episode_is_recorded_not_raised(tmp_path):
    class Boom(FakeNim):
        def chat(self, *a, **k):
            raise RuntimeError("provider down")

    bot = make_bot(tmp_path, Boom())
    run(bot.life.live("explore"))
    assert bot.life.store.recent_journal() == []
    assert bot.life.store.episode_count() == 1


def test_step_respects_pause_idle_and_budget(tmp_path):
    bot = make_bot(tmp_path, FakeNim(), life_idle_s=999)
    assert run(bot.life.step()) is None  # not idle long enough
    bot = make_bot(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path, FakeNim())
    bot.life.paused = True
    assert run(bot.life.step()) is None
    bot.life.paused = False
    bot.life._ep_times = [__import__("time").monotonic()] * bot.cfg.life_episodes_per_hour
    assert run(bot.life.step()) is None  # hourly budget used up


def test_touch_cancels_running_episode(tmp_path):
    class Slow(FakeNim):
        def chat(self, *a, **k):
            import time
            time.sleep(0.3)
            return NIMResponse(content="never mind")

    bot = make_bot(tmp_path, Slow())

    async def go():
        task = asyncio.create_task(bot.life.live("explore"))
        await asyncio.sleep(0.05)
        bot.life.touch()
        await task

    run(go())
    rows = bot.life.store.export()["episodes"]
    assert rows and "interrupted" in rows[0]["reflection"]
    assert bot.life.store.recent_journal() == []


def test_say_aloud_only_in_free_time_and_with_audience(tmp_path):
    bot = make_bot(tmp_path, FakeNim())
    reg = bot.registry
    ctx = ToolContext(bot=bot, level=Level.TRUSTED)
    assert "free time" in run(reg.execute("say_aloud", {"text": "hi"}, ctx))
    bot.life.in_episode = True
    assert "Nobody is in the call" in run(reg.execute("say_aloud", {"text": "hi"}, ctx))
    said = []

    class S:
        voice = object()
        channel = NS(members=[NS(bot=False)])

        def is_free(self):
            return True

        async def say_unprompted(self, text):
            said.append(text)
            return True

    bot.sessions[1] = S()
    assert run(reg.execute("say_aloud", {"text": "hi there"}, ctx)) == "Said it out loud."
    assert said == ["hi there"]
    assert "a little while ago" in run(reg.execute("say_aloud", {"text": "again"}, ctx))  # cooldown


def test_greeting_inner_surfaces_notes_once(tmp_path):
    bot = make_bot(tmp_path, FakeNim())
    bot.life.store.add_tell("the moon is drifting away")
    assert "moon" in bot.life.greeting_inner()
    assert "moon" not in bot.life.greeting_inner()


def test_member_can_keep_a_journal_in_conversation(tmp_path):
    bot = make_bot(tmp_path, FakeNim())
    ctx = ToolContext(bot=bot, level=Level.MEMBER)
    run(bot.registry.execute("set_goal", {"text": "finish the harbour drawing"}, ctx))
    assert bot.life.store.open_goals() == ["finish the harbour drawing"]


# ---------------------------------------------------------------------- prompts

def test_prompts_carry_self_knowledge_and_no_old_refusal_hooks():
    p = prompts.text_prompt(speaker="A", username="a", level="owner", now="now", self_model="- model X",
                            inner="You feel calm.")
    assert "model X" in p and "You feel calm." in p
    assert "Want me to leave the call?" not in p
    assert "no internet" not in p.lower()


# ---------------------------------------------------------- not repeating herself

def test_interest_near_duplicates_merge_and_stay_short(tmp_path):
    s = LifeStore(str(tmp_path / "l.db"))
    first = s.add_interest("apple music replay 2026 all-time listening insights and more words")
    assert len(first.split()) <= 5
    s.add_interest("apple music replay 2026 features")
    s.add_interest("Apple Music Replay 2026 features and listening insights")
    s.add_interest("octopus camouflage")
    assert len(s.interests()) == 2


def test_clean_reflection_drops_stage_directions_and_questions():
    from theo.life.agent import clean_reflection
    raw = "--- *writes a quiet journal entry* I read about tardigrades surviving space. How are you doing today?"
    assert clean_reflection(raw) == "I read about tardigrades surviving space."


def test_same_search_or_page_is_refused_the_second_time(tmp_path):
    from theo.life.agent import ObservedRegistry

    class Inner:
        calls = 0

        async def execute(self, name, args, ctx):
            Inner.calls += 1
            return "ok"

    store = LifeStore(str(tmp_path / "l.db"))
    reg = ObservedRegistry(Inner(), None, store)
    assert run(reg.execute("web_search", {"query": "apple music replay 2026 features"}, None)) == "ok"
    msg = run(reg.execute("web_search", {"query": "apple music replay 2026 all-time"}, None))
    assert "already searched" in msg and Inner.calls == 1
    assert run(reg.execute("web_search", {"query": "how octopuses change colour"}, None)) == "ok"
    run(reg.execute("open_page", {"url": "https://a.test/x/"}, None))
    assert "already read" in run(reg.execute("open_page", {"url": "https://a.test/x"}, None))


def test_a_repeated_entry_is_not_kept(tmp_path):
    nim = FakeNim(NIMResponse(content="I put a quiet note on the desk and wrote in my journal about the evening."),
                  NIMResponse(content="I put a quiet note on the desk and wrote in my journal about the evening."))
    bot = make_bot(tmp_path, nim)
    run(bot.life.live("reflect"))
    run(bot.life.live("reflect"))
    assert len(bot.life.store.recent_journal(10)) == 1  # the second was a repeat
    eps = bot.life.store.export()["episodes"]
    assert "repeat" in eps[1]["reflection"] and eps[1]["ok"] == 0


def test_urge_choice_has_variety_and_tools_depend_on_the_urge(tmp_path):
    bot = make_bot(tmp_path, FakeNim())
    life = bot.life
    for _ in range(4):
        life.store.add_episode("explore", [], "x", 1, True, "calm")
    picks = [life.pick_urge(False, False) for _ in range(60)]
    assert picks.count("explore") < picks.count("reflect") + picks.count("build") + picks.count("leave_note") + picks.count("rest")
    assert "reach_out" not in picks  # alone: she leaves a note instead of speaking
    nim = FakeNim(NIMResponse(content="Thinking about patience."))
    bot2 = make_bot(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path, nim)
    run(bot2.life.live("reflect"))
    assert "web_search" not in nim.seen_tools[0] and "write_journal" in nim.seen_tools[0]


def test_rest_is_silent(tmp_path):
    bot = make_bot(tmp_path, FakeNim())
    run(bot.life.live("rest"))
    assert bot.life.store.recent_journal() == [] and not bot.hud.feed and bot.life._ep_times == []


def test_she_starts_a_conversation_when_the_call_goes_quiet(tmp_path):
    import time as _t
    spoken = []

    class Sess:
        def __init__(self, nim):
            self.nim = nim
            self.history = ConversationHistory(10)
            self.guild = NS(id=1)
            self.channel = NS(members=[NS(bot=False, display_name="Chamlema", id=5)])
            self._last_heard = _t.monotonic() - 100
            self._last_playback_end = _t.monotonic() - 100

        def is_free(self):
            return True

        async def say_unprompted(self, text, language=None):
            spoken.append(text)
            return True

    nim = FakeNim(NIMResponse(content="Hey, how's that memory network idea coming along?"),
                  NIMResponse(content="Hey, how's that memory network idea coming along?"))
    bot = make_bot(tmp_path, nim, life_chat_quiet_s=35.0, life_chat_gap_s=150.0)
    bot.memory = NS(context_for=lambda *a, **k: "")
    sess = Sess(nim)
    bot.sessions = {1: NS(voice=object(), **{})}
    bot.sessions[1] = sess
    sess.voice = object()
    life = bot.life
    assert run(life.maybe_start_chat()) is not None
    assert spoken and "memory network" in spoken[0]
    # too soon for another one, and an unanswered starter makes her wait longer
    assert run(life.maybe_start_chat()) is None
    assert life.chat_gap() == 300.0
    # someone answering resets the back-off
    sess._last_heard = _t.monotonic()
    life._last_start -= 1000
    sess._last_heard = _t.monotonic() - 40
    life._last_start = _t.monotonic() - 500
    run(life.maybe_start_chat())
    assert life._unanswered <= 2
    # a repeat of the same line is refused
    life._last_start = -1e9
    sess._last_heard = _t.monotonic() - 100
    assert run(life.maybe_start_chat()) is None


def test_starter_is_dropped_if_the_call_moves_on_while_it_is_written(tmp_path):
    import time as _t
    spoken = []

    class Sess:
        def __init__(self, nim):
            self.nim = nim
            self.history = ConversationHistory(10)
            self.guild = NS(id=1)
            self.channel = NS(members=[NS(bot=False, display_name="Chamlema", id=5)])
            self._last_heard = _t.monotonic() - 100
            self._last_playback_end = _t.monotonic() - 100
            self.voice = object()

        def is_free(self):
            return True

        async def say_unprompted(self, text, language=None):
            spoken.append(text)
            return True

    class SlowNim(FakeNim):
        def __init__(self, sess_box, *r):
            super().__init__(*r)
            self.box = sess_box

        def chat(self, messages, tools=None, **kw):
            self.box[0].history.add("user", "[Chamlema]: what's on your mind?")  # they spoke meanwhile
            return super().chat(messages, tools, **kw)

    box = []
    nim = SlowNim(box, NIMResponse(content="Tide pools are wild, honestly."))
    bot = make_bot(tmp_path, nim)
    bot.memory = NS(context_for=lambda *a, **k: "")
    sess = Sess(nim)
    box.append(sess)
    bot.sessions = {1: sess}
    assert run(bot.life.maybe_start_chat()) is None
    assert not spoken


def test_she_waits_longer_when_she_spoke_last(tmp_path):
    import time as _t
    spoken = []

    class Sess:
        def __init__(self):
            self.history = ConversationHistory(10)
            self.history.add("assistant", "Afternoon! How's it going?")
            self.guild = NS(id=1)
            self.channel = NS(members=[NS(bot=False, display_name="C", id=5)])
            self._last_heard = _t.monotonic() - 50  # 50s: enough normally, not after she just spoke
            self._last_playback_end = _t.monotonic() - 100
            self.voice = object()
            self.nim = FakeNim(NIMResponse(content="Tide pools are wild."))

        def is_free(self):
            return True

        async def say_unprompted(self, text, language=None):
            spoken.append(text)
            return True

    bot = make_bot(tmp_path, FakeNim())
    bot.memory = NS(context_for=lambda *a, **k: "")
    bot.sessions = {1: Sess()}
    assert run(bot.life.maybe_start_chat()) is None
    assert not spoken


def test_episode_out_of_budget_ends_with_a_handoff_not_a_cutoff(tmp_path):
    from theo.llm.client import ToolCall
    from theo.llm.pacer import LLMPacer

    pacer = LLMPacer(sleep=lambda s: None)

    class PacedNim(FakeNim):
        def __init__(self, *r):
            super().__init__(*r)
            self.pacer = pacer
            self.sizes = []

        def chat(self, messages, tools=None, **kw):
            est = 1500 if tools else 100
            t = pacer.acquire(est)
            out = super().chat(messages, tools, **kw)
            pacer.done(t, {"total_tokens": 8000 if tools else 60}, 0.2)
            self.sizes.append(bool(tools))
            return out

    nim = PacedNim(
        NIMResponse(content="", tool_calls=[ToolCall("c1", "write_journal", {"text": "halfway through a thought"})]),
        NIMResponse(content="I got halfway through the tide notes. Next time I will finish the second part."))
    bot = make_bot(tmp_path, nim, episode_tpm=9000)
    run(bot.life.live("reflect"))
    eps = bot.life.store._all("SELECT reflection FROM episodes ORDER BY id DESC LIMIT 1")
    assert nim.sizes == [True, False]  # one real step, then the no-tools hand-off
    assert "paused: token budget" in eps[0]["reflection"] and "Next time" in eps[0]["reflection"]


def test_every_episode_ends_with_a_snapshot_of_her_computer(tmp_path):
    from theo.computer.workspace import Workspace

    nim = FakeNim(NIMResponse(content="Thought about patience for a while."))
    bot = make_bot(tmp_path, nim)
    bot.workspace = Workspace(tmp_path / "pc")
    bot.workspace.write("notes/idea.md", "patience")
    run(bot.life.live("reflect"))
    top = bot.workspace.log(1)[0]
    assert top["subject"].startswith("reflect:") and top["meta"]["urge"] == "reflect" and "patience" in top["meta"]["reflection"]
    assert bot.workspace.status()["unsaved"] == 0
