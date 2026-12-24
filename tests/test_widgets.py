import asyncio
from types import SimpleNamespace

from theo.computer import widgets as W
from theo.computer.workspace import Workspace
from theo.hud.bus import HudBus
from theo.llm.tools import ToolRegistry


def setup(tmp_path):
    ws = Workspace(tmp_path / "w")
    hud = HudBus()
    hud.workspace = ws
    reg = ToolRegistry()
    W.register(reg)
    ctx = SimpleNamespace(bot=SimpleNamespace(workspace=ws, hud=hud), level=5, guild=None, user=None)
    return ws, hud, reg, ctx


def test_builtin_widgets_are_seeded_and_listed(tmp_path):
    ws, hud, reg, ctx = setup(tmp_path)
    out = asyncio.run(reg.execute("widget_list", {}, ctx))
    for n in ("clock", "countdown", "stopwatch", "timer"):
        assert n in out
    assert ws.read("widgets/clock/widget.html")


def test_showing_twice_updates_one_window_and_injects_params(tmp_path):
    ws, hud, reg, ctx = setup(tmp_path)
    asyncio.run(reg.execute("widget_show", {"name": "clock", "params": "{zones: [{label: 'Colombo', tz: 'Asia/Colombo'}]}"}, ctx))
    asyncio.run(reg.execute("widget_show", {"name": "worldclock", "params": {"zones": [{"label": "Tokyo", "tz": "Asia/Tokyo"}]}}, ctx))
    wins = [w for w in hud.desk.windows.values() if w["kind"] == "html"]
    assert len(wins) == 1 and "Tokyo" in wins[0]["body"] and "window.THEO" in wins[0]["body"]


def test_save_own_widget_persists_and_shows(tmp_path):
    ws, hud, reg, ctx = setup(tmp_path)
    r = asyncio.run(reg.execute("widget_save", {"name": "hello", "html": "<b>hi</b>", "description": "greets"}, ctx))
    assert "on the screen" in r and "hi" in ws.read("widgets/hello/widget.html")
    assert "hello: greets" in asyncio.run(reg.execute("widget_list", {}, ctx))
    asyncio.run(reg.execute("widget_save", {"name": "../../etc/x", "html": "x"}, ctx))  # a name can never leave widgets/
    assert ws.read("widgets/etc_x/widget.html") == "x"


def test_hud_template_clock_becomes_the_widget(tmp_path):
    from theo.llm import hud_tools
    ws, hud, reg, ctx = setup(tmp_path)
    hud_tools.register(reg)
    asyncio.run(reg.execute("hud_template", {"name": "clock", "title": "Time", "data": "{zones: [{label: 'X', tz: 'UTC'}]}"}, ctx))
    assert len([w for w in hud.desk.windows.values()]) == 1
