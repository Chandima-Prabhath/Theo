import asyncio
from types import SimpleNamespace as NS

from theo.access import Level
from theo.config import Config
from theo.llm.tools import ToolContext, build_default_registry
from theo.settings import SettingsStore
from theo.voice.voices import VoiceCatalog, _slim
from tests.test_voices import RAW


class FakeSession:
    def __init__(self):
        self.left = self.reset = False

    def request_leave(self):
        self.left = True

    def request_reset(self):
        self.reset = True


def setup(tmp_path, level):
    cfg = Config.load()
    store = SettingsStore(cfg, str(tmp_path / "s.json"))
    cat = VoiceCatalog(tmp_path / "none.json")
    cat.voices = [_slim(v) for v in RAW]
    bot = NS(settings=store, voices=cat, cfg=cfg)
    session = FakeSession()
    ctx = ToolContext(speaker=NS(display_name="Alex", name="alex", roles=[]), bot=bot, session=session, level=level)
    return cfg, ctx, session


def call(name, args, ctx):
    return asyncio.run(build_default_registry().execute(name, args, ctx))


def test_guest_cannot_change_voice(tmp_path):
    cfg, ctx, _ = setup(tmp_path, Level.GUEST)
    out = call("change_voice", {"voice": "en-AU-WilliamNeural"}, ctx)
    assert out.startswith("PERMISSION DENIED") and "trusted" in out
    assert cfg.tts_voice_override == ""


def test_trusted_changes_voice_by_name_and_by_description(tmp_path):
    cfg, ctx, _ = setup(tmp_path, Level.TRUSTED)
    assert "en-AU-WilliamNeural" in call("change_voice", {"voice": "en-au-williamneural"}, ctx)
    assert cfg.tts_voice_override == "en-AU-WilliamNeural"
    out = call("change_voice", {"gender": "Female", "country": "Sri Lanka"}, ctx)
    assert "si-LK-ThiliniNeural" in out and cfg.tts_voice_override == "si-LK-ThiliniNeural"
    assert "No voice matches" in call("change_voice", {"language": "Klingon"}, ctx)
    assert "No voice called" in call("change_voice", {"voice": "nope"}, ctx)
    assert "at least" in call("change_voice", {}, ctx)


def test_voice_style_is_clamped(tmp_path):
    cfg, ctx, _ = setup(tmp_path, Level.TRUSTED)
    call("set_voice_style", {"speed_percent": 500, "pitch_hz": -3}, ctx)
    assert cfg.tts_rate == "+100%" and cfg.tts_pitch == "-3Hz"
    call("set_voice_style", {"reset": True}, ctx)
    assert cfg.tts_rate == "+0%"


def test_leave_and_reset_flags(tmp_path):
    _, ctx, session = setup(tmp_path, Level.TRUSTED)
    call("leave_voice_channel", {}, ctx)
    call("reset_conversation", {}, ctx)
    assert session.left and session.reset


def test_wake_mode_needs_admin(tmp_path):
    cfg, ctx, _ = setup(tmp_path, Level.TRUSTED)
    assert call("set_wake_mode", {"mode": "always"}, ctx).startswith("PERMISSION DENIED")
    ctx.level = Level.ADMIN
    call("set_wake_mode", {"mode": "always"}, ctx)
    assert cfg.wake_mode == "always"


def test_harmless_tools_work_for_guests(tmp_path):
    _, ctx, _ = setup(tmp_path, Level.GUEST)
    assert "Rolled" in call("roll_dice", {"notation": "2d6"}, ctx)
    assert "access level 'guest'" in call("who_am_i", {}, ctx)
    assert "matching voices" in call("list_voices", {"language": "English"}, ctx)


def test_schema_mentions_required_level():
    names = {s["function"]["name"]: s["function"]["description"] for s in build_default_registry().schemas()}
    assert "Requires access level 'trusted'" in names["change_voice"]
    assert "Requires" not in names["roll_dice"]
