import asyncio
import os
import random
import time
from types import SimpleNamespace as NS

import pytest

from theo.computer.workspace import Workspace
from theo.life import agent as agent_mod
from theo.life.agent import ObservedRegistry
from theo.life.drives import Drives
from theo.llm.client import NIMResponse, ToolCall
from theo.llm.pacer import LLMPacer
from tests.test_life import FakeNim, make_bot, run


def with_project(tmp_path, nim=None, age_s=60, **cfg):
    bot = make_bot(tmp_path, nim or FakeNim(), **cfg)
    bot.workspace = Workspace(tmp_path / "pc")
    bot.workspace.write("projects/audio-visualizer/app.html", "<canvas></canvas>")
    p = bot.workspace.root / "projects/audio-visualizer/app.html"
    os.utime(p, (time.time() - age_s, time.time() - age_s))
    return bot


def test_continue_only_exists_when_there_is_a_project():
    d = Drives(0.9, 0.5, 0.2)
    assert d.weights(False, False)["continue"] == 0.0
    assert d.weights(False, False, project=True)["continue"] > d.weights(False, False)["explore"] * 0.3
    d.after("continue")
    assert d.energy < 0.9


def test_picks_continue_when_a_project_is_open_and_never_without(tmp_path):
    bot = with_project(tmp_path)
    picks = {bot.life.pick_urge(False, False) for _ in range(80)}
    assert "continue" in picks
    bare = make_bot(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path)
    assert "continue" not in {bare.life.pick_urge(False, False) for _ in range(80)}


def test_continue_is_barely_damped_by_repeating_but_other_urges_still_are(tmp_path):
    def share(life, urge, n=600):
        life.rng = random.Random(7)
        return sum(life.pick_urge(False, False) == urge for _ in range(n))

    life = with_project(tmp_path).life
    base_c = share(life, "continue")
    for _ in range(4):
        life.store.add_episode("continue", [], "x", 1, True, "calm")
    assert share(life, "continue") > base_c * 0.7  # still very likely: a project runs for days

    one = make_bot(tmp_path / "y" if (tmp_path / "y").mkdir() is None else tmp_path).life
    base_e = share(one, "explore")
    for _ in range(4):
        one.store.add_episode("explore", [], "x", 1, True, "calm")
    assert share(one, "explore") < base_e * 0.6  # variety still wins for ordinary urges


def test_seed_points_at_the_most_recent_project_file(tmp_path):
    bot = with_project(tmp_path, age_s=3 * 86400)
    bot.workspace.write("projects/tides/notes.md", "fresh")
    seed = bot.life._seed("continue")
    assert "projects/tides/notes.md" in seed and "one real step" in seed.lower() or "ONE real step" in seed


def test_falls_back_to_build_with_no_project(tmp_path):
    nim = FakeNim(NIMResponse(content="Made a small thing."))
    bot = make_bot(tmp_path, nim)
    bot.workspace = Workspace(tmp_path / "pc")
    run(bot.life.live("continue"))
    assert bot.life.store.recent_urges(1) == ["build"]


def test_continue_reflections_are_not_dropped_as_repeats_but_others_are(tmp_path):
    same = "Added the beat detector to the visualizer and it now pulses with the bass."
    bot = with_project(tmp_path, FakeNim(NIMResponse(content=same)))
    bot.life.store.journal(same, kind="continue")
    run(bot.life.live("continue"))
    assert [j["text"] for j in bot.life.store.recent_journal(5)].count(same) == 2  # kept: it is progress

    bot2 = make_bot(tmp_path / "o" if (tmp_path / "o").mkdir() is None else tmp_path, FakeNim(NIMResponse(content=same)))
    bot2.life.store.journal(same, kind="reflect")
    run(bot2.life.live("reflect"))
    assert [j["text"] for j in bot2.life.store.recent_journal(5)].count(same) == 1  # still dropped


def test_project_lookups_are_not_blocked_as_repeats(tmp_path):
    bot = with_project(tmp_path)
    store = bot.life.store
    store.saw("query", "web audio api analyser node frequency data")
    reg = ObservedRegistry(NS(), None, store)
    q = {"query": "web audio api analyser node frequency data"}
    assert reg._repeat("web_search", q) is not None  # ordinary dedupe still works
    reg.project = "projects/audio-visualizer/app.html"
    assert reg._repeat("web_search", {"query": "audio visualizer analyser node frequency data"}) is None
    assert reg._repeat("web_search", {"query": "web audio api analyser node frequency data"}) is None  # contains 'audio'
    reg.project = "projects/tides/notes.md"
    assert reg._repeat("web_search", q) is not None  # unrelated project: normal rules


def test_tpm_boost_applies_only_mid_edit_caps_at_two_and_decays(tmp_path):
    pacer = LLMPacer(sleep=lambda s: None)
    seen = []

    class Nim(FakeNim):
        def __init__(self, *r):
            super().__init__(*r)
            self.pacer = pacer

        def chat(self, messages, tools=None, **kw):
            seen.append(pacer.snapshot()["tpm_limit"])
            return super().chat(messages, tools, **kw)

    def go(bot, urge):
        run(bot.life.live(urge))

    nim = Nim(*[NIMResponse(content=f"Step {i} of the visualizer is done and it feels better.") for i in range(8)])
    bot = with_project(tmp_path, nim, age_s=60)
    go(bot, "continue")
    assert seen[-1] == 12100 and bot.life._boosted_run == 1
    go(bot, "continue")
    assert seen[-1] == 11550 and bot.life._boosted_run == 2  # halved
    go(bot, "continue")
    assert seen[-1] == 11000 and bot.life._boosted_run == 2  # capped: no third boost
    assert pacer.snapshot()["tpm_limit"] == 11000  # restored between episodes
    go(bot, "reflect")
    assert bot.life._boosted_run == 0  # a different kind of day resets it
    go(bot, "continue")
    assert seen[-1] == 12100

    stale = with_project(tmp_path / "s" if (tmp_path / "s").mkdir() is None else tmp_path, Nim(NIMResponse(content="Looked it over and left it.")), age_s=3 * 86400)
    go(stale, "continue")
    assert seen[-1] == 11000, "not mid-edit: no extra headroom"


def test_continue_out_of_budget_hands_off_and_resumes_next_time(tmp_path):
    pacer = LLMPacer(sleep=lambda s: None)

    class Nim(FakeNim):
        def __init__(self, *r):
            super().__init__(*r)
            self.pacer = pacer

        def chat(self, messages, tools=None, **kw):
            t = pacer.acquire(1500 if tools else 100)
            out = super().chat(messages, tools, **kw)
            pacer.done(t, {"total_tokens": 9500 if tools else 50}, 0.3)
            return out

    nim = Nim(NIMResponse(content="", tool_calls=[ToolCall("1", "fs_read", {"path": "projects/audio-visualizer/app.html"})]),
              NIMResponse(content="Read the canvas setup. Next I will wire up the analyser node."))
    bot = with_project(tmp_path, nim)
    bot.registry = __import__("theo.llm.tools", fromlist=["x"]).build_default_registry()
    run(bot.life.live("continue"))
    ep = bot.life.store._all("SELECT reflection FROM episodes ORDER BY id DESC LIMIT 1")[0]["reflection"]
    assert "paused: token budget" in ep and "analyser node" in ep
    assert bot.life.project_file()["path"].endswith("app.html")  # still there for the next cycle
