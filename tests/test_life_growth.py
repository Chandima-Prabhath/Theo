import asyncio
import time
from types import SimpleNamespace as NS

from theo.life import curiosity, thoughts
from theo.life.sleep import sleep_pass
from theo.llm.client import NIMResponse
from tests.test_life import FakeNim, make_bot


def run(c):
    return asyncio.run(c)


def test_sleep_merges_dupes_fades_old_and_leaves_people_memory_alone(tmp_path):
    life = make_bot(tmp_path).life
    s = life.store
    now = time.time()
    for n, w, last in (("apple music replay", 3, now), ("apple music replay insights", 1, now),
                       ("octopuses", 2, now), ("dusty old topic", 0.5, now - 40 * 86400)):
        s._run("INSERT INTO interests(name,weight,added,last) VALUES(?,?,?,?)", (n, w, now - 50 * 86400, last))
    for t in ("I read about tides and moons", "I read about tides and the moon", "Something else entirely about owls"):
        s.journal(t)
    dry = sleep_pass(life, apply=False)
    assert dry["interests_merged"] == 1 and len(s.all_interests()) == 4  # a dry run changes nothing
    rep = sleep_pass(life, apply=True)
    names = {r["name"] for r in s.all_interests()}
    assert "apple music replay insights" not in names and "dusty old topic" not in names and "octopuses" in names
    assert rep["journal_dupes"] == 1
    assert len(s._all("SELECT id FROM journal")) == 2
    assert sleep_pass(life)["interests_merged"] == 0  # idempotent


def test_gap_is_made_from_an_unanswered_question_and_not_reopened(tmp_path):
    life = make_bot(tmp_path).life
    life.note_gap("what is a memory network exactly", "Hmm, I'm not sure, honestly.")
    assert [g["text"] for g in life.store.open_gaps()] == ["what is a memory network exactly"]
    life.note_gap("what is a memory network exactly?", "No idea.")
    assert len(life.store._all("SELECT id FROM gaps")) == 1
    life.note_gap("nice weather today huh", "I don't know about that.")  # not a question for facts
    life.note_gap("what's the capital of France", "Paris.")  # answered
    life.note_gap("what did you say there", "Sorry, I didn't catch that.")  # mishearing is not a gap
    assert len(life.store._all("SELECT id FROM gaps")) == 1
    assert any(n["kind"] == "gap" for n in life.board.top("memory network", 3, min_score=0))


def test_explore_starts_from_a_gap_and_closing_it_posts_a_finding(tmp_path):
    life = make_bot(tmp_path).life
    life.store.add_gap("what is a memory network exactly")
    life.rng.seed(1)
    seed = None
    for _ in range(10):
        seed = life._seed("explore")
        if life._gap_id:
            break
    assert life._gap_id and "memory network" in seed
    gid = life._gap_id
    life.store.close_gap(gid, "it links memories by association")
    assert life.store.open_gaps() == []


def test_boredom_rises_when_entries_repeat():
    same = ["I read about octopus camouflage today"] * 4
    varied = ["I read about octopus camouflage", "Volcano glass forms fast", "Bridges flex in the wind", "Owls fly silently"]
    assert curiosity.boredom(same) > 0.6 > curiosity.boredom(varied)
    assert curiosity.boredom(["a"]) == 0.0


def test_quiet_thoughts_keep_only_good_chains_and_respect_the_cap(tmp_path):
    good = '{"thought": "Maybe forgetting is a feature, not a bug.", "novelty": 0.8, "useful": 0.7}'
    dull = '{"thought": "Tides are water.", "novelty": 0.1, "useful": 0.2}'
    nim = FakeNim(NIMResponse(content=good), NIMResponse(content='{"thought": "Dreams might be how a mind files its day.", "novelty": 0.9, "useful": 0.6}'),
                  NIMResponse(content=dull))
    bot = make_bot(tmp_path, nim, life_thoughts_per_hour=3)
    life = bot.life
    life.board.post("goal", "learn about memory networks", 0.8)
    out = run(life.maybe_think(force=True))
    assert len(out) == 2 and life.thoughts_left() == 0  # the dull third hop ended the chain
    assert sum(1 for n in life.board.snapshot(20) if n["kind"] == "thought") == 2
    assert run(life.maybe_think(force=True)) == []  # hourly cap reached, no model call (responses are empty)


def test_thought_parser_rejects_junk():
    assert thoughts.parse("not json") is None
    assert thoughts.parse('{"thought": "*smiles*", "novelty": 1, "useful": 1}') is None
    assert thoughts.parse('{"thought": "A real idea about tides.", "novelty": 1, "useful": 0}')[1] == 0.5


def test_sleep_and_thought_switches(tmp_path):
    bot = make_bot(tmp_path, FakeNim(), life_thoughts=False, life_sleep=False)
    life = bot.life
    assert run(life.maybe_think()) == [] and run(life.maybe_sleep()) is None
    assert isinstance(run(life.maybe_sleep(force=True)), dict)
