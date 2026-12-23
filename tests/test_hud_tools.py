import asyncio
from types import SimpleNamespace as NS

from theo.access import Level
from theo.hud import blocks as B
from theo.hud.bus import HudBus
from theo.llm.tools import ToolContext, build_default_registry


def run(c):
    return asyncio.run(c)


def setup(tmp_path):
    bot = NS(hud=HudBus(str(tmp_path / "desk.json")))
    return bot, build_default_registry(), ToolContext(bot=bot, level=Level.MEMBER)


def test_sanitize_fixes_and_reports():
    clean, notes = B.sanitize([
        {"type": "stat", "label": "x", "value": 3, "tone": "weird"},
        {"type": "nope"}, {"type": "image", "url": "javascript:alert(1)"}, {"type": "chart"}, "just text",
        {"type": "cards", "items": [{"title": "t", "url": "javascript:x", "image": "data:x"}]},
        {"type": "columns", "children": [{"type": "columns", "children": [{"type": "columns", "children": [{"type": "columns", "children": [{"type": "text", "text": "deep"}]}]}]}]},
    ])
    kinds = [b["type"] for b in clean]
    assert kinds == ["stat", "text", "cards", "columns"]
    assert clean[0]["tone"] == "neutral" and clean[2]["items"][0]["url"] == "" and clean[2]["items"][0]["image"] == ""
    assert any("unknown block type" in n for n in notes) and any("https url" in n for n in notes) and any("no data" in n for n in notes)
    assert any("nested too deeply" in n for n in notes)


def test_sanitize_caps_sizes():
    clean, _ = B.sanitize([{"type": "text", "text": "x" * 99999}] * 200)
    assert len(clean) <= B.MAX_BLOCKS and len(clean[0]["text"]) <= 4000


def test_every_template_builds_from_its_documented_data():
    data = {
        "briefing": {"summary": "s", "stats": [{"label": "a", "value": "1"}], "points": ["p"], "links": [{"title": "t", "url": "https://x.test"}]},
        "dashboard": {"stats": [{"label": "a", "value": "1"}], "chart": {"kind": "bar", "labels": ["a"], "series": [{"name": "s", "values": [1]}]},
                      "gauges": [{"label": "g", "value": 5}], "table": {"columns": ["a"], "rows": [["1"]]}},
        "compare": {"items": [{"name": "A", "pros": ["x"], "cons": ["y"], "score": 8}, {"name": "B"}], "verdict": "A"},
        "checklist": {"items": ["a", {"text": "b", "done": True}]}, "howto": {"steps": [{"title": "one"}], "warning": "careful"},
        "timeline": {"events": [{"time": "1", "title": "t"}]}, "news": {"items": [{"title": "t", "url": "https://x.test", "source": "S"}]},
        "profile": {"facts": [["a", "b"]], "about": "x", "tags": ["t"]}, "choice": {"question": "q?", "options": ["a", "b"]},
        "kanban": {"columns": {"todo": ["a"], "done": ["b"]}}, "countdown": {"to": "2030-01-01", "label": "l"},
        "scoreboard": {"rows": [{"name": "a", "score": 3}]},
        "weather": {"place": "Colombo", "temp": 31, "condition": "rain", "forecast": [{"day": "Tue", "temp": 30, "condition": "storm"}]},
        "focus": {"tasks": ["a", "b"]}, "research": {"question": "q", "summary": "s", "findings": ["f"], "sources": [{"title": "t", "url": "https://a.test"}], "next": ["more"]},
        "status": {"items": [{"label": "tts", "state": "ok", "tone": "good"}], "log": ["booted"], "ticker": ["a"]}, "terminal": {"lines": ["x"]},
        "meeting": {"attendees": ["Sam"], "agenda": ["a"], "actions": ["b"]}, "trip": {"days": [{"day": "Mon", "items": [{"title": "t"}]}]},
        "poll": {"question": "q", "options": ["a", "b"]}, "world": {"zones": [{"label": "Tokyo", "tz": "Asia/Tokyo"}]},
        "stickies": {"notes": ["a", {"text": "b", "color": "blue"}]}, "radar": {"axes": [{"label": x, "value": 50} for x in "abc"]},
        "nowplaying": {"title": "t", "artist": "a", "progress": 30, "queue": ["n"]},
    }
    assert set(data) == set(B.TEMPLATES)
    for name, d in data.items():
        blocks, notes = B.build_template(name, d)
        assert blocks, (name, notes)
    assert B.build_template("nope", {})[1]


def test_patch_changes_one_block_even_when_nested():
    blocks, _ = B.sanitize([{"type": "columns", "children": [{"type": "gauge", "id": "g1", "label": "x", "value": 10}, {"type": "text", "text": "hi"}]}])
    assert B.patch(blocks, "g1", {"value": 90, "type": "text"}) is True  # type cannot be changed
    assert blocks[0]["children"][0]["value"] == 90 and blocks[0]["children"][0]["type"] == "gauge"
    assert B.patch(blocks, "zzz", {"value": 1}) is False


def test_compose_template_patch_tools(tmp_path):
    bot, reg, ctx = setup(tmp_path)
    out = run(reg.execute("hud_compose", {"title": "Board", "key": "b", "blocks": [{"type": "gauge", "id": "g", "label": "x", "value": 1}, {"type": "bogus"}]}, ctx))
    assert "on the screen" in out and "unknown block type" in out
    win = bot.hud.desk.find("b")
    assert win["kind"] == "board" and win["data"]["blocks"][0]["id"] == "g"
    assert run(reg.execute("hud_patch", {"key": "b", "id": "g", "props": {"value": 77}}, ctx)) == "Updated."
    assert bot.hud.desk.find("b")["data"]["blocks"][0]["value"] == 77 and len(bot.hud.desk.windows) == 1  # updated in place
    assert "no block" in run(reg.execute("hud_patch", {"key": "b", "id": "nope", "props": {}}, ctx))
    assert "on the screen" in run(reg.execute("hud_template", {"name": "checklist", "title": "Todo", "data": '{"items": ["a"]}'}, ctx))  # JSON as a string works
    assert "Could not build" in run(reg.execute("hud_template", {"name": "nope", "title": "x", "data": {}}, ctx))
    assert "Nothing to show" in run(reg.execute("hud_compose", {"title": "t", "blocks": [{"type": "bogus"}]}, ctx))


def test_layout_theme_scene_notify_tools_emit_events_and_persist(tmp_path):
    bot, reg, ctx = setup(tmp_path)
    q = bot.hud.subscribe(1)
    run(reg.execute("hud_template", {"name": "checklist", "title": "Todo", "data": {"items": ["a"]}}, ctx))
    run(reg.execute("hud_layout", {"mode": "tile"}, ctx))
    run(reg.execute("hud_notify", {"text": "hey", "tone": "good"}, ctx))
    assert "Done" in run(reg.execute("hud_theme", {"accent": "pink", "scene": "grid"}, ctx))
    assert "Pick" in run(reg.execute("hud_theme", {"accent": "not-a-colour"}, ctx))
    assert run(reg.execute("hud_focus", {"key": "checklist"}, ctx)) == "Highlighted."
    run(reg.execute("hud_view", {"tab": "mind"}, ctx))
    kinds = []
    while not q.empty():
        kinds.append(q.get_nowait()["type"])
    assert {"window", "layout", "toast", "ui", "focus", "view"} <= set(kinds)
    assert bot.hud.desk.ui["accent"] == "#ff7ac6"
    # scenes: save, change, load back; persisted with the desk
    assert "Saved" in run(reg.execute("hud_scene", {"action": "save", "name": "Study"}, ctx))
    bot.hud.close_windows("all")
    assert not bot.hud.desk.windows
    assert "Loaded" in run(reg.execute("hud_scene", {"action": "load", "name": "study"}, ctx)) and len(bot.hud.desk.windows) == 1
    assert "No scene" in run(reg.execute("hud_scene", {"action": "load", "name": "zzz"}, ctx))
    again = HudBus(str(tmp_path / "desk.json"))
    assert "study" in again.desk.scenes and again.desk.ui["scene"] == "grid"
    assert "Todo" in run(reg.execute("hud_list", {}, ctx))


def test_debug_events_buffer_and_reach_admins_only():
    bus = HudBus()
    user, admin = bus.subscribe(1), bus.subscribe(1, admin=True)
    bus.debug("tool", "roll_dice", args="{}", result="4")
    assert user.empty() and admin.get_nowait()["data"]["title"] == "roll_dice"
    assert "debug" not in bus.snapshot(1) and bus.snapshot(1, admin=True)["debug"][0]["kind"] == "tool"
    for i in range(500):
        bus.debug("log", str(i))
    assert len(bus.debug_log) == 400


def test_llm_and_tool_calls_leave_debug_events(tmp_path):
    from tests.test_life import FakeNim, make_bot
    from theo.llm.client import NIMResponse, ToolCall
    from theo.llm.history import ConversationHistory
    from theo.llm.loop import run_llm_turn
    bot = make_bot(tmp_path, FakeNim(NIMResponse(tool_calls=[ToolCall("1", "roll_dice", {"sides": 6})]), NIMResponse(content="Rolled it.")))
    h = ConversationHistory(20)
    h.set_system("SYS")
    h.add("user", "roll")
    ctx = ToolContext(bot=bot, level=Level.MEMBER)
    assert run(run_llm_turn(bot.cfg, bot.nim, bot.registry, h, ctx, empty_reply="", tangled_reply="")) == "Rolled it."
    kinds = [d["kind"] for d in bot.hud.debug_log]
    assert kinds.count("llm") == 2 and "tool" in kinds
    llm = next(d for d in bot.hud.debug_log if d["kind"] == "llm")
    assert llm["system"] == "SYS" and llm["n_messages"] >= 2


def test_new_widget_blocks_are_sanitised():
    from theo.hud import blocks as B
    clean, notes = B.sanitize([
        {"type": "timer", "mode": "bogus", "seconds": 999999}, {"type": "weather", "condition": "lava", "unit": "x", "temp": 20},
        {"type": "radar", "axes": [{"label": "a", "value": 500}, {"label": "b", "value": -5}]},   # too few axes: dropped
        {"type": "radar", "axes": [{"label": x, "value": 150} for x in "abc"]}, {"type": "heatmap", "rows": []},
        {"type": "gallery", "items": [{"url": "javascript:alert(1)"}]}, {"type": "sticky", "text": "x", "color": "red"},
        {"type": "poll", "question": "q", "options": ["a", {"label": "b", "votes": -3}]}, {"type": "nowplaying", "title": "t", "image": "ftp://x"}])
    kinds = [b["type"] for b in clean]
    assert kinds == ["timer", "weather", "radar", "sticky", "poll", "nowplaying"], kinds
    assert clean[0]["mode"] == "countdown" and clean[0]["seconds"] == 86400
    assert clean[1]["condition"] == "cloudy" and clean[1]["unit"] == "C"
    assert all(a["value"] == 100 for a in clean[2]["axes"]) and clean[3]["color"] == "yellow"
    assert clean[4]["options"][1]["votes"] == 0 and clean[5]["image"] == ""
    assert len(notes) >= 3


def test_window_frame_is_kept_and_validated():
    from theo.hud.bus import HudBus
    bus = HudBus()
    w = bus.window("text", "a", "x", key="k", frame="neon")
    assert w["frame"] == "neon"
    assert bus.window("text", "a", "y", key="k")["frame"] == "neon"       # kept when not mentioned
    assert bus.window("text", "a", "y", key="k", frame="evil<script>")["frame"] == "neon"  # junk ignored
