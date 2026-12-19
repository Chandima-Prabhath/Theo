from types import SimpleNamespace as NS

from theo.llm.history import ConversationHistory
from theo.llm.loop import is_silent
from theo.voice.awareness import Addressing, RoomTracker, addressed_other, classify


def person(uid, display, name=None):
    return NS(id=uid, display_name=display, name=name or display.lower())


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


alex, sam = person(1, "Alex"), person(2, "Sam", "sam_gamer")


def run(text, speaker=alex, others=(sam,), wake=False, unlocked=False, needs=True, tracker=None):
    return classify(text, speaker, list(others), wake_hit=wake, unlocked=unlocked, needs_wake=needs,
                    tracker=tracker or RoomTracker())


def test_open_when_no_wake_needed():
    assert run("what time is it", needs=False) is Addressing.OPEN


def test_wake_word_is_direct_even_if_name_is_used():
    assert run("Theo, tell Sam hi", wake=True) is Addressing.DIRECT


def test_vocative_to_someone_else_is_ignored():
    assert run("Sam, did you see that?", unlocked=True) is Addressing.OTHER
    assert run("hey sam what's up", unlocked=True) is Addressing.OTHER
    assert run("hey sam_gamer you there", unlocked=True) is Addressing.OTHER


def test_name_later_in_sentence_is_not_a_vocative():
    assert addressed_other("tell Sam I said hello", [sam]) is None
    assert run("tell Sam the time please", unlocked=True) is Addressing.AMBIGUOUS


def test_not_unlocked_and_no_wake_is_ignored():
    assert run("what time is it") is Addressing.IGNORE


def test_follow_up_vs_ambiguous():
    clock = Clock()
    tr = RoomTracker(90, 15, clock)
    tr.record(alex, "theo what's the weather", to_theo=True)
    tr.mark_answered(alex.id)
    clock.t += 5
    assert run("and tomorrow?", unlocked=True, tracker=tr) is Addressing.FOLLOW_UP
    clock.t += 30  # too long since the answer
    assert run("and tomorrow?", unlocked=True, tracker=tr) is Addressing.AMBIGUOUS


def test_someone_cutting_in_breaks_follow_up():
    clock = Clock()
    tr = RoomTracker(90, 15, clock)
    tr.mark_answered(alex.id)
    clock.t += 2
    tr.record(sam, "lol nice", to_theo=False)
    clock.t += 2
    assert run("yeah", unlocked=True, tracker=tr) is Addressing.AMBIGUOUS


def test_room_context_window_and_privacy_switch():
    clock = Clock()
    tr = RoomTracker(60, 15, clock)
    tr.record(sam, "secret plan", to_theo=False)
    clock.t += 30
    tr.record(alex, "hello theo", to_theo=True)
    ctx = tr.format_context(exclude_last_of=alex.id)
    assert "Sam" in ctx and "hello theo" not in ctx
    clock.t += 45  # sam's line is now older than the window
    assert tr.recent() == [tr._lines[-1]]
    off = RoomTracker(0, 15, clock)
    assert off.record(sam, "x", to_theo=False) is None and off.recent() == []


def test_silent_sentinel():
    for ok in ("<silent>", " <SILENT> ", "silent", "[silent]", "<silent>."):
        assert is_silent(ok)
    for no in ("", None, "I am silent about that", "Sure thing", "silent night is a song"):
        assert not is_silent(no)


def test_history_rollback_removes_silent_turn():
    h = ConversationHistory(40)
    h.set_system("sys")
    h.add("user", "hi")
    h.add("assistant", "hello")
    cp = h.checkpoint()
    h.add("user", "[Alex]: lol that's what I said to Sam")
    h.add_raw({"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]})
    h.add_raw({"role": "tool", "tool_call_id": "1", "content": "x"})
    h.add("assistant", "<silent>")
    h.rollback(cp)
    roles = [m["role"] for m in h.messages]
    assert roles == ["system", "user", "assistant"]
    h.add("user", "again")  # still usable afterwards
    assert h.checkpoint() == cp + 1
