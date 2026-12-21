from types import SimpleNamespace as NS

from theo.life import LifeStore
from theo.life.board import MAX_NOTES, Board, render


def make():
    return Board(LifeStore(":memory:"))


def test_post_dedupes_and_refreshes():
    b = make()
    a = b.post("interest", "I've gotten into tide pools", 0.3, now=1000)
    c = b.post("interest", "I've gotten into tide pools lately", 0.6, now=1100)
    assert a == c
    rows = b.store._all("SELECT * FROM notes")
    assert len(rows) == 1 and rows[0]["salience"] == 0.6


def test_notes_expire_and_sweep():
    b = make()
    b.post("thought", "a passing thought about clouds", 0.9, ttl=60, now=1000)
    b.post("goal", "learn about tides this week", 0.6, now=1000)
    assert len(b.top("", 5, now=1030)) == 2
    assert [n["kind"] for n in b.top("", 5, now=1500)] == ["goal"]
    assert b.sweep(now=1500) == 1


def test_relevance_beats_raw_salience():
    b = make()
    b.post("interest", "octopuses and how they camouflage", 0.35, now=1000)
    b.post("journal", "I read about volcano glass today", 0.5, now=1000)
    top = b.top("do octopuses really change colour", 1, now=1010)
    assert top and "octopuses" in top[0]["text"]


def test_used_notes_cool_down_and_return_later():
    b = make()
    nid = b.post("tell", "I found a neat fact about tides", 0.9, now=1000)
    assert b.top("", 1, now=1010)
    b.mark_used([nid], now=1010)
    assert not b.top("", 1, now=1020)  # just used: left alone
    assert b.top("", 1, now=1010 + 16 * 60)


def test_notes_about_someone_are_private():
    b = make()
    b.post("memory", "Sam is nervous about an exam", 0.9, about=7, now=1000)
    assert not b.top("", 3, about_ids=(5,), now=1001)
    assert b.top("", 3, about_ids=(7,), now=1001)
    assert all(n["text"] != "Sam is nervous about an exam" for n in b.snapshot(now=1001))


def test_board_stays_small():
    b = make()
    for i in range(MAX_NOTES + 20):
        b.post("finding", f"unique finding number {i} xq{i}zz about topic{i}", 0.5, now=1000 + i)
    assert len(b.store._all("SELECT id FROM notes")) <= MAX_NOTES


def test_render_block_is_labelled_background():
    b = make()
    b.post("goal", "learn about tides", 0.8, now=1000)
    text = render(b.top("", 2, now=1001))
    assert text.startswith("<on_my_mind>") and "background only" in text
    assert render([]) == ""


def test_inner_block_uses_board_and_does_not_dump_interests(tmp_path):
    from tests.test_life import make_bot
    bot = make_bot(tmp_path)
    life = bot.life
    for i in range(5):
        life.store.add_interest(f"apple music replay thing {i}")
    life.board.post("goal", "learn about tides", 0.8)
    text = life.inner_block("tell me about tides")
    assert "learn about tides" in text and "apple music" not in text
    assert "learn about tides" not in life.inner_block("tell me about tides")  # cooling down after use
