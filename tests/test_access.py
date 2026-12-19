from types import SimpleNamespace as NS

import pytest

from theo.access import AccessManager, Level
from theo.config import Config
from theo.settings import SettingsStore


def make(tmp_path, owner_ids=()):
    cfg = Config.load()
    cfg.owner_ids = tuple(owner_ids)
    store = SettingsStore(cfg, str(tmp_path / "settings.json"))
    return cfg, store, AccessManager(cfg, store)


def member(uid, role_ids=(), admin=False, manage_guild=False, guild_id=1, owner_id=999):
    guild = NS(id=guild_id, owner_id=owner_id)
    return NS(
        id=uid, guild=guild, roles=[NS(id=r) for r in role_ids],
        guild_permissions=NS(administrator=admin, manage_guild=manage_guild),
    )


def test_defaults(tmp_path):
    _, _, am = make(tmp_path)
    assert am.level_of(member(1)) == Level.MEMBER
    assert am.level_of(member(2, admin=True)) == Level.ADMIN
    assert am.level_of(member(3, manage_guild=True)) == Level.ADMIN
    assert am.level_of(member(999)) == Level.OWNER  # guild owner


def test_env_owner(tmp_path):
    _, _, am = make(tmp_path, owner_ids=[42])
    assert am.level_of(member(42)) == Level.OWNER


def test_role_mapping_and_persistence(tmp_path):
    cfg, store, am = make(tmp_path)
    am.set_role(1, 10, Level.TRUSTED)
    assert am.level_of(member(5, role_ids=[10])) == Level.TRUSTED
    assert am.level_of(member(5, role_ids=[11])) == Level.MEMBER
    # survives a restart
    cfg2 = Config.load()
    SettingsStore(cfg2, str(tmp_path / "settings.json")).load()
    assert AccessManager(cfg2, store).level_of(member(5, role_ids=[10])) == Level.TRUSTED


def test_highest_role_wins_blocked_beats_all_but_owner(tmp_path):
    _, _, am = make(tmp_path)
    am.set_role(1, 10, Level.TRUSTED)
    am.set_role(1, 11, Level.BLOCKED)
    assert am.level_of(member(5, role_ids=[10, 11])) == Level.BLOCKED
    assert am.level_of(member(999, role_ids=[11])) == Level.OWNER


def test_default_level_and_clear(tmp_path):
    _, _, am = make(tmp_path)
    am.set_default(1, Level.GUEST)
    assert am.level_of(member(5)) == Level.GUEST
    am.set_role(1, 10, Level.TRUSTED)
    assert am.clear_role(1, 10) is True
    assert am.clear_role(1, 10) is False
    assert am.level_of(member(5, role_ids=[10])) == Level.GUEST


def test_guilds_are_independent(tmp_path):
    _, _, am = make(tmp_path)
    am.set_role(1, 10, Level.TRUSTED)
    assert am.level_of(member(5, role_ids=[10], guild_id=2)) == Level.MEMBER


def test_blanket_settings_reset_keeps_access(tmp_path):
    cfg, store, am = make(tmp_path)
    am.set_role(1, 10, Level.TRUSTED)
    store.set(tts_rate="+10%")
    store.reset()
    assert cfg.tts_rate == "+0%"
    assert am.role_levels(1) == {10: Level.TRUSTED}


def test_level_parse():
    assert Level.parse("Trusted") is Level.TRUSTED
    with pytest.raises(ValueError):
        Level.parse("nope")
