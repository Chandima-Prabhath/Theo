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
    assert kinds == ["session", "state", "line", "panel"]
    snap = bus.snapshot(1)["hud"]
    assert snap["state"] == "thinking" and snap["transcript"][0]["text"] == "hello theo" and snap["panels"][0]["kind"] == "text"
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
    assert [p["title"] for p in bus.snapshot(1)["hud"]["panels"]] == ["Time"]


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
    assert "on the HUD" in out and bus.snapshot(1)["hud"]["panels"][0]["body"] == "milk\neggs"
    assert "secret" in run(reg.execute("show_on_hud", {"title": "x", "body": "my password is hunter2"}, ctx))
    assert len(bus.snapshot(1)["hud"]["panels"]) == 1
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
