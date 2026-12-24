import asyncio
from types import SimpleNamespace as NS

from aiohttp.test_utils import TestClient, TestServer

from theo.access import Level
from theo.hud.bus import HudBus
from theo.hud.server import build_app
from theo.hud.texthud import render
from theo.llm.tools import ToolContext, build_default_registry
from tests.test_session_flow import AUDIO, FakeNIM, NIMResponse, build, person, say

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
    bus.tool(1, "list_voices", "Ava, Zoey")
    bus.tool(1, "get_current_time", "It is noon")  # she answers this out loud; no duplicate window
    bus.tool(1, "recall", "Alex is in therapy")  # memory tools are never shown
    bus.tool(1, "list_channels", "PERMISSION DENIED x")
    assert [p["title"] for p in bus.snapshot(1)["desk"]] == ["Voices"]


def principal(uid=1, name="Alex", level=Level.MEMBER, guild=1):
    from theo.hud.auth import Principal
    return Principal(uid, name, int(level), level.label, guild, level >= Level.ADMIN)


async def login(client, auth, who):
    """Mint a passport, open the interstitial, press Enter: returns the response of POST /login."""
    secret = auth.mint(who)
    page = await client.get(f"/login?p={secret}")
    assert page.status == 200 and who.name in await page.text()  # looking does not spend it
    return secret, await client.post("/login", data={"p": secret}, allow_redirects=False)


def test_passport_login_is_one_time_and_bound_to_the_user():
    from theo.hud.auth import HudAuth

    async def go():
        bus, auth = HudBus(), HudAuth()
        client = TestClient(TestServer(build_app(bus, auth)))
        await client.start_server()
        try:
            # a stranger: nothing works without a session
            assert (await client.get("/")).status == 401
            assert (await client.get("/api/state")).status == 401
            assert (await client.get("/ws")).status == 401
            assert (await client.get("/login?p=guess")).status == 401
            assert (await client.post("/login", data={"p": "guess"})).status == 401
            assert (await client.get("/static/hud.html")).status == 404  # only the public css/js are served

            secret, resp = await login(client, auth, principal())
            assert resp.status == 303 and "theo_hud" in resp.cookies
            assert resp.cookies["theo_hud"]["httponly"] and resp.cookies["theo_hud"]["samesite"].lower() == "strict"
            page = await client.get("/")
            html = await page.text()
            assert page.status == 200 and "Theo" in html and secret not in html
            state = await (await client.get("/api/state")).json()
            assert state["me"]["name"] == "Alex" and state["me"]["admin"] is False and "debug" not in state

            # the same link, used again from a different browser, is dead
            other = TestClient(TestServer(build_app(bus, auth)))
            await other.start_server()
            try:
                assert (await other.get(f"/login?p={secret}")).status == 401
                assert (await other.post("/login", data={"p": secret})).status == 401
                assert (await other.get("/")).status == 401
            finally:
                await other.close()
            # cross-origin form posts and websockets are refused
            assert (await client.post("/login", data={"p": "x"}, headers={"Origin": "http://evil.example"})).status == 403
            assert (await client.get("/ws", headers={"Origin": "http://evil.example"})).status == 403
        finally:
            await client.close()

    run(go())


def test_passport_expires_replaces_older_ones_and_sessions_can_be_revoked():
    from theo.hud.auth import HudAuth

    auth = HudAuth(ttl=0.05)
    a = auth.mint(principal())
    import time
    time.sleep(0.08)
    assert auth.peek(a) is None and auth.redeem(a) is None  # expired
    auth = HudAuth()
    first, second = auth.mint(principal()), auth.mint(principal())
    assert auth.redeem(first) is None  # a newer link cancels the older one
    sid, who = auth.redeem(second)
    assert who.name == "Alex" and auth.session(sid) is not None and auth.redeem(second) is None
    assert auth.revoke(who.user_id) == 1 and auth.session(sid) is None
    assert auth.too_many_attempts("1.2.3.4", limit=2) is False and auth.too_many_attempts("1.2.3.4", limit=2) is False
    assert auth.too_many_attempts("1.2.3.4", limit=2) is True


def test_live_socket_is_scoped_to_the_user_and_debug_is_admin_only():
    from theo.hud.auth import HudAuth

    async def go():
        bus, auth = HudBus(), HudAuth()
        client = TestClient(TestServer(build_app(bus, auth)))
        await client.start_server()
        try:
            await login(client, auth, principal(1, "Alex", Level.MEMBER, guild=1))
            bus.session_started(1, "General", [])
            bus.session_started(2, "Other server", [])
            ws = await client.ws_connect("/ws")
            first = await ws.receive_json()
            assert first["type"] == "snapshot" and first["hud"]["channel"] == "General" and first["me"]["label"]
            bus.line(2, "Eve", "secret chatter in another server")
            bus.debug("llm", "prompt", messages=3)
            bus.line(1, "Alex", "<img src=x onerror=alert(1)>")
            evt = await asyncio.wait_for(ws.receive_json(), 2)
            assert evt["type"] == "line" and evt["data"]["text"].startswith("<img")  # raw text; the page uses textContent
            await ws.close()
        finally:
            await client.close()

        client = TestClient(TestServer(build_app(bus, auth)))
        await client.start_server()
        try:
            await login(client, auth, principal(9, "Root", Level.ADMIN, guild=1))
            state = await (await client.get("/api/state")).json()
            assert state["me"]["admin"] is True and any(d["kind"] == "llm" for d in state["debug"])
            ws = await client.ws_connect("/ws")
            await ws.receive_json()
            bus.debug("tool", "roll_dice")
            evt = await asyncio.wait_for(ws.receive_json(), 2)
            assert evt["type"] == "debug" and evt["data"]["title"] == "roll_dice"
            await ws.close()
        finally:
            await client.close()

    run(go())


def test_commands_run_as_the_logged_in_user_with_their_level():
    from theo.hud.server import handle_command

    async def go():
        bus = HudBus()
        said, acts = [], []

        async def on_say(t, who): said.append((t, who.name))

        async def on_admin(a, who): acts.append((a, who.name))

        bus.on_say, bus.on_admin = on_say, on_admin
        viewer = principal(0, "viewer", Level.GUEST)
        member, admin = principal(1, "Alex", Level.MEMBER), principal(9, "Root", Level.ADMIN)
        w = bus.window("text", "T", "x")
        await handle_command(bus, {"type": "say", "text": "hi"}, viewer)  # view-only
        await handle_command(bus, {"type": "close", "id": w["id"]}, viewer)
        await handle_command(bus, {"type": "admin", "action": "clear_desk"}, member)  # not an admin
        await handle_command(bus, {"type": "admin", "action": "rm -rf"}, admin)  # not an allowed action
        await handle_command(bus, {"type": "say", "text": "hello"}, member)
        await handle_command(bus, {"type": "admin", "action": "life_pause"}, admin)
        await asyncio.sleep(0.01)
        assert said == [("hello", "Alex")] and acts == [("life_pause", "Root")] and w["id"] in bus.desk.windows

    run(go())


def test_page_renders_text_never_html():
    import glob
    for path in glob.glob("theo/hud/static/*.html") + glob.glob("theo/hud/static/*.js"):
        src = open(path).read()
        assert "innerHTML" not in src and "insertAdjacentHTML" not in src and "eval(" not in src, path
        assert "outerHTML" not in src and "document.write" not in src, path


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
    assert len(bus.desk.windows) == 16 and keep["id"] in bus.desk.windows  # pinned survives eviction
    again = HudBus(path)  # restart
    assert len(again.desk.windows) == 16 and again.window("text", "new", "x")["id"] > max(bus.desk.windows)
    assert again.close_windows("keep me") == 1 and again.close_windows("all") == 15 and not again.desk.windows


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

        async def on_say(t, who): said.append(t)

        async def on_open(u, who): opened.append(u)

        bus.on_say, bus.on_open = on_say, on_open
        me = principal()
        w = bus.window("text", "T", "x")
        await handle_command(bus, {"type": "pin", "id": w["id"], "pinned": True}, me)
        assert bus.desk.windows[w["id"]]["pinned"] is True
        await handle_command(bus, {"type": "say", "text": "hi"}, me)
        await handle_command(bus, {"type": "open", "url": "https://a.test"}, me)
        await handle_command(bus, {"type": "close", "id": "7; drop"}, me)  # junk is ignored
        await handle_command(bus, {"type": "close", "id": w["id"]}, me)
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


def test_spoken_clips_need_a_login_and_reach_only_that_server():
    from theo.hud.auth import HudAuth

    async def go():
        bus, auth = HudBus(), HudAuth()
        client = TestClient(TestServer(build_app(bus, auth)))
        await client.start_server()
        try:
            bus.session_started(1, "General", [])
            bus.session_started(2, "Other", [])
            cid = bus.clips.put(b"ID3fake", "audio/mpeg")
            assert (await client.get("/audio/" + cid)).status == 401  # not logged in
            await login(client, auth, principal(1, "Alex", Level.MEMBER, guild=1))
            ws = await client.ws_connect("/ws")
            await ws.receive_json()
            bus.speak(2, "not for this viewer", b"zzz")
            bus.speak(1, "Hello there.", b"ID3fake", "audio/mpeg")
            evt = await asyncio.wait_for(ws.receive_json(), 2)
            assert evt["type"] == "speak" and evt["data"]["text"] == "Hello there."
            got = await client.get(evt["data"]["url"])
            assert got.status == 200 and await got.read() == b"ID3fake" and got.headers["Content-Type"].startswith("audio/mpeg")
            assert (await client.get("/audio/nope")).status == 404
            bus.speak(1, "No engine answered.")  # still animates, with no url
            evt = await asyncio.wait_for(ws.receive_json(), 2)
            assert evt["data"]["url"] == ""
            await ws.close()
        finally:
            await client.close()

    run(go())


def test_clip_store_expires_and_caps():
    from theo.hud import clips

    store = clips.ClipStore()
    ids = [store.put(b"x", "audio/mpeg") for _ in range(clips.MAX_CLIPS + 5)]
    assert store.get(ids[0]) is None and store.get(ids[-1]) is not None
    store._clips[ids[-1]] = (-1e9, b"x", "audio/mpeg")  # long ago
    assert store.get(ids[-1]) is None


def test_spoken_excerpt_is_clean_and_whole_sentences():
    from theo.bot import TheoBot

    long = "**Sure.** " + "This is a sentence about tides. " * 30
    out = TheoBot.spoken_excerpt(long)
    assert "**" not in out and len(out) <= 430 and out.endswith(".")
    assert TheoBot.spoken_excerpt("See [the docs](https://x.io/a).") == "See the docs."
