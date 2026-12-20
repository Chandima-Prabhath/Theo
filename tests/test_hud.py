import asyncio
from types import SimpleNamespace as NS

from aiohttp.test_utils import TestClient, TestServer

from theo.access import Level
from theo.hud.bus import HudBus
from theo.hud.server import build_app
from theo.hud.texthud import render
from theo.llm.tools import ToolContext, build_default_registry
from tests.test_session_flow import AUDIO, FakeNIM, NIMResponse, build, person, say

TOKEN = "s3cret-token"


def run(coro):
    return asyncio.run(coro)


def test_bus_snapshot_and_events():
    bus = HudBus()
    q = bus.subscribe(1)
    bus.session_started(1, "General", [{"id": 1, "name": "Alex", "bot": False}])
    bus.state(1, "thinking")
    bus.state(1, "thinking")  # no duplicate event
    bus.line(1, "Alex", "hello theo")
    bus.panel(1, "Time", "It is noon", "weird-kind")
    bus.session_started(2, "Other", [])  # other guild: not delivered to a guild-1 subscriber
    kinds = []
    while not q.empty():
        kinds.append(q.get_nowait()["type"])
    assert kinds == ["session", "state", "line", "window"]  # desk events reach everyone
    snap = bus.snapshot(1)["hud"]
    assert snap["state"] == "thinking" and snap["transcript"][0]["text"] == "hello theo" 
    assert bus.snapshot(1)["desk"][0]["kind"] == "text"  # unknown kinds fall back to text
    assert bus.snapshot()["guild"] in (1, 2)


def test_slow_viewer_never_blocks_the_bot():
    bus = HudBus()
    bus.subscribe(1)
    for i in range(500):
        bus.line(1, "A", str(i))  # queue size is 200: the rest is dropped, no exception


def test_tool_results_are_filtered():
    bus = HudBus()
    bus.tool(1, "get_current_time", "It is noon")
    bus.tool(1, "recall", "Alex is in therapy")  # memory tools are never shown
    bus.tool(1, "roll_dice", "PERMISSION DENIED x")
    assert [p["title"] for p in bus.snapshot(1)["desk"]] == ["Time"]


def test_server_auth_origin_and_live_events():
    async def go():
        bus = HudBus()
        client = TestClient(TestServer(build_app(bus, TOKEN)))
        await client.start_server()
        try:
            page = await client.get("/")
            html = await page.text()
            assert page.status == 200 and "Theo HUD" in html and page.headers["Content-Security-Policy"]
            assert TOKEN not in html
            assert (await client.get("/api/state")).status == 401
            assert (await client.get("/api/state?token=wrong")).status == 401
            assert (await client.get(f"/api/state?token={TOKEN}")).status == 200
            assert (await client.get("/api/state", headers={"Authorization": f"Bearer {TOKEN}"})).status == 200
            assert (await client.get("/ws")).status == 401
            assert (await client.get(f"/ws?token={TOKEN}", headers={"Origin": "http://evil.example"})).status == 403
            bus.session_started(1, "General", [])
            ws = await client.ws_connect(f"/ws?token={TOKEN}")
            first = await ws.receive_json()
            assert first["type"] == "snapshot" and first["hud"]["channel"] == "General"
            bus.line(1, "Alex", "<img src=x onerror=alert(1)>")
            evt = await asyncio.wait_for(ws.receive_json(), 2)
            assert evt["type"] == "line" and evt["data"]["text"].startswith("<img")  # raw text; the page uses textContent
            await ws.close()
        finally:
            await client.close()

    run(go())


def test_page_renders_text_never_html():
    html = open("theo/hud/static/hud.html").read()
    assert "innerHTML" not in html and "insertAdjacentHTML" not in html and "eval(" not in html


def test_text_hud_embed():
    bus = HudBus()
    bus.session_started(1, "General", [{"id": 1, "name": "Alex", "bot": False}, {"id": 0, "name": "Theo", "bot": True}])
    bus.line(1, "Alex", "what time is it")
    bus.panel(1, "Time", "noon")
    e = render(bus.snapshot(1))
    names = [f.name for f in e.fields]
    assert "General" in e.title and names == ["In the call", "Transcript", "Time"]
    assert "Theo" not in e.fields[0].value


def test_show_on_hud_tool_and_secret_refusal():
    bus = HudBus()
    ctx = ToolContext(guild=NS(id=1), bot=NS(hud=bus), level=Level.MEMBER, speaker=NS(display_name="A", name="a", roles=[]))
    reg = build_default_registry()
    out = run(reg.execute("show_on_hud", {"title": "Shopping", "body": "milk\neggs", "kind": "list", "clear_first": True}, ctx))
    assert "on the screen" in out and bus.snapshot(1)["desk"][0]["body"] == "milk\neggs"
    assert "secret" in run(reg.execute("show_on_hud", {"title": "x", "body": "my password is hunter2"}, ctx))
    assert len(bus.snapshot(1)["desk"]) == 1
    assert "not running" in run(reg.execute("show_on_hud", {"title": "x", "body": "y"}, ToolContext(guild=NS(id=1), bot=NS(), level=Level.MEMBER)))


def test_session_publishes_only_what_was_addressed_to_theo(tmp_path):
    alex, sam = person(1, "Alex"), person(2, "Sam")
    nim = FakeNIM(NIMResponse(content="It is noon."))
    s, spoken, _ = build(tmp_path, nim, [alex, sam], ["Theo what time is it", "Alex lets get pizza tonight"])
    bus = HudBus()
    s.bot.hud = bus
    say(s, alex)
    say(s, sam)  # chatter between people: must never reach the screen
    lines = [(l["who"], l["text"]) for l in bus._g(s.guild.id).transcript]
    assert lines == [("Alex", "Theo what time is it"), ("Theo", "It is noon.")]
    assert bus._g(s.guild.id).state == "listening" and bus._g(s.guild.id).stats["reply"].endswith("s")


# ------------------------------------------------------------------ the desk

def test_desk_updates_in_place_evicts_and_persists(tmp_path):
    path = str(tmp_path / "desk.json")
    bus = HudBus(path)
    a = bus.window("text", "Notes", "one", key="n")
    b = bus.window("text", "Notes", "two", key="n")
    assert a["id"] == b["id"] and len(bus.desk.windows) == 1 and bus.desk.windows[a["id"]]["body"] == "two"
    keep = bus.window("list", "Keep me", "x", pinned=True)
    for i in range(30):
        bus.window("text", f"w{i}", "x")
    assert len(bus.desk.windows) == 14 and keep["id"] in bus.desk.windows  # pinned survives eviction
    again = HudBus(path)  # restart
    assert len(again.desk.windows) == 14 and again.window("text", "new", "x")["id"] > max(bus.desk.windows)
    assert again.close_windows("keep me") == 1 and again.close_windows("all") == 13 and not again.desk.windows


def test_chart_parsing_and_kind_limits():
    from theo.hud.bus import parse_chart

    assert parse_chart("Mon: 3\nTue = 5.5 kg\nnot data\nRate: 12%") == [
        {"label": "Mon", "value": 3.0, "unit": ""}, {"label": "Tue", "value": 5.5, "unit": "kg"}, {"label": "Rate", "value": 12.0, "unit": "%"}]
    bus = HudBus()
    assert bus.window("chart", "C", "nothing to plot here")["kind"] == "text"
    assert len(bus.window("html", "H", "x" * 90000)["body"]) == 40000
    page = bus.window("page", "P", data={"url": "https://x.test", "blocks": []})
    assert page["body"] == "" and page["data"]["url"] == "https://x.test"


def test_desk_commands_from_the_page():
    from theo.hud.server import handle_command

    async def go():
        bus = HudBus()
        said, opened = [], []

        async def on_say(t): said.append(t)

        async def on_open(u): opened.append(u)

        bus.on_say, bus.on_open = on_say, on_open
        w = bus.window("text", "T", "x")
        await handle_command(bus, {"type": "pin", "id": w["id"], "pinned": True})
        assert bus.desk.windows[w["id"]]["pinned"] is True
        await handle_command(bus, {"type": "say", "text": "hi"})
        await handle_command(bus, {"type": "open", "url": "https://a.test"})
        await handle_command(bus, {"type": "close", "id": "7; drop"})  # junk is ignored
        await handle_command(bus, {"type": "close", "id": w["id"]})
        await asyncio.sleep(0.01)
        assert said == ["hi"] and opened == ["https://a.test"] and not bus.desk.windows

    run(go())


def test_mind_and_life_events_reach_every_viewer():
    bus = HudBus()
    q = bus.subscribe(7)  # a viewer of some server
    bus.activity("reading about tides")
    bus.life_event("read", "Read a page about tides")
    got = [q.get_nowait() for _ in range(2)]
    assert [e["type"] for e in got] == ["mind", "life"]
    snap = bus.snapshot()
    assert snap["mind"]["activity"] == "reading about tides" and snap["mind"]["feed"][0]["kind"] == "read"
