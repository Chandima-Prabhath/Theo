"""Who may do what: Discord roles -> Theo access levels.

Levels, lowest to highest:

    blocked  Theo ignores this person completely
    guest    can talk to Theo and use harmless tools (time, dice, who is here)
    member   same as guest plus read-only info (default for everybody)
    trusted  can change Theo's voice, make him leave, clear memory, use /say
    admin    can change models/wake mode and manage role mappings
    owner    everything

Level of a person = the highest of:
  * the level of any of their Discord roles that an admin mapped with ``/access role``
  * ``admin`` for Discord Administrator / Manage Server, ``owner`` for the server
    owner and for ids listed in ``THEO_OWNER_IDS``
  * the server's default level (``member`` unless changed with ``/access default``)

A mapping to ``blocked`` wins over everything except owner.
"""
from __future__ import annotations

import enum
import logging
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands

if TYPE_CHECKING:
    from theo.config import Config
    from theo.settings import SettingsStore


class Level(enum.IntEnum):
    BLOCKED = 0
    GUEST = 1
    MEMBER = 2
    TRUSTED = 3
    ADMIN = 4
    OWNER = 5

    @property
    def label(self) -> str:
        return self.name.lower()

    @classmethod
    def parse(cls, value: Any, default: "Level | None" = None) -> "Level":
        if isinstance(value, Level):
            return value
        try:
            return cls[str(value).strip().upper()]
        except KeyError:
            if default is not None:
                return default
            raise ValueError(f"unknown access level {value!r}") from None


log = logging.getLogger("theo.access")

# roles Theo creates for itself; everyone without one is "member" (the default)
ROLE_SPECS: dict[Level, tuple[str, int]] = {
    Level.BLOCKED: ("Theo Blocked", 0x992D22),
    Level.GUEST: ("Theo Guest", 0x95A5A6),
    Level.TRUSTED: ("Theo Trusted", 0x2ECC71),
    Level.ADMIN: ("Theo Admin", 0xE67E22),
}

LEVEL_NAMES = tuple(l.label for l in Level)

DEFAULT_LEVEL = Level.MEMBER


class AccessManager:
    """Resolves levels and stores the per-guild role mapping in settings.json.

    Stored shape (``cfg.access_config``)::

        {"<guild_id>": {"default": "member", "roles": {"<role_id>": "trusted"}}}
    """

    def __init__(self, cfg: "Config", settings: "SettingsStore") -> None:
        self.cfg = cfg
        self.settings = settings

    # ------------------------------------------------------------ resolution

    def _guild_cfg(self, guild_id: int | None) -> dict:
        if guild_id is None:
            return {}
        return (self.cfg.access_config or {}).get(str(guild_id), {})

    def default_level(self, guild_id: int | None) -> Level:
        return Level.parse(self._guild_cfg(guild_id).get("default"), DEFAULT_LEVEL)

    def role_levels(self, guild_id: int | None) -> dict[int, Level]:
        out: dict[int, Level] = {}
        for rid, name in (self._guild_cfg(guild_id).get("roles") or {}).items():
            try:
                out[int(rid)] = Level.parse(name)
            except (ValueError, TypeError):
                continue
        return out

    def level_of(self, member: Any, guild: discord.Guild | None = None) -> Level:
        """Access level of a ``discord.Member`` (or a bare ``User`` -> default level)."""
        guild = guild or getattr(member, "guild", None)
        gid = guild.id if guild else None
        uid = getattr(member, "id", None)
        if uid is not None and uid in self.cfg.owner_ids:
            return Level.OWNER
        if guild is not None and uid is not None and getattr(guild, "owner_id", None) == uid:
            return Level.OWNER
        perms = getattr(member, "guild_permissions", None)
        implicit = Level.GUEST
        if perms is not None:
            if perms.administrator or perms.manage_guild:
                implicit = Level.ADMIN
        mapping = self.role_levels(gid)
        role_ids = [r.id for r in getattr(member, "roles", [])]
        mapped = [mapping[r] for r in role_ids if r in mapping]
        if Level.BLOCKED in mapped:
            return Level.BLOCKED
        base = self.default_level(gid)
        return max([base, implicit, *mapped])

    def can(self, member: Any, needed: Level, guild: discord.Guild | None = None) -> bool:
        return self.level_of(member, guild) >= needed

    # --------------------------------------------------------------- editing

    def _write_guild(self, guild_id: int, data: dict) -> None:
        full = dict(self.cfg.access_config or {})
        full[str(guild_id)] = data
        self.settings.set(access_config=full)

    def set_role(self, guild_id: int, role_id: int, level: Level) -> None:
        data = self._copy_guild(guild_id)
        data["roles"][str(role_id)] = level.label
        self._write_guild(guild_id, data)

    def clear_role(self, guild_id: int, role_id: int) -> bool:
        data = self._copy_guild(guild_id)
        removed = data["roles"].pop(str(role_id), None) is not None
        if removed:
            self._write_guild(guild_id, data)
        return removed

    def set_default(self, guild_id: int, level: Level) -> None:
        data = self._copy_guild(guild_id)
        data["default"] = level.label
        self._write_guild(guild_id, data)

    def _copy_guild(self, guild_id: int) -> dict:
        cur = self._guild_cfg(guild_id)
        return {"default": cur.get("default", DEFAULT_LEVEL.label), "roles": dict(cur.get("roles") or {})}

    # ------------------------------------------------------------ auto setup

    async def ensure_roles(self, guild: discord.Guild) -> list[str]:
        """Create the ``Theo ...`` roles that are missing and map them to their levels.

        Idempotent: a role already mapped to a level is kept, otherwise a role with
        the expected name is adopted, otherwise one is created. Returns what happened.
        """
        notes: list[str] = []
        mapping = self.role_levels(guild.id)
        for level, (name, color) in ROLE_SPECS.items():
            role = next((guild.get_role(rid) for rid, lv in mapping.items() if lv == level and guild.get_role(rid)), None)
            if role is None:
                role = discord.utils.get(guild.roles, name=name)
            created = False
            if role is None:
                try:
                    role = await guild.create_role(
                        name=name,
                        colour=discord.Colour(color),
                        permissions=discord.Permissions.none(),
                        mentionable=False,
                        reason="Theo access role (assign it to people to change what they can do)",
                    )
                    created = True
                except discord.HTTPException as exc:  # Forbidden: no Manage Roles
                    notes.append(f"could not create '{name}': {exc}")
                    continue
            if mapping.get(role.id) != level:
                self.set_role(guild.id, role.id, level)
            if created:
                notes.append(f"created @{name} -> {level.label}")
        return notes

    # ----------------------------------------------------------------- text

    def describe(self, guild: discord.Guild) -> str:
        lines = [f"Default level for everyone: **{self.default_level(guild.id).label}**"]
        mapping = self.role_levels(guild.id)
        if mapping:
            for rid, level in sorted(mapping.items(), key=lambda kv: -kv[1]):
                role = guild.get_role(rid)
                lines.append(f"- {role.mention if role else f'(deleted role {rid})'} -> **{level.label}**")
        else:
            lines.append("No roles mapped yet. Use `/access role`.")
        lines.append("Server owner and `THEO_OWNER_IDS` are **owner**; Administrator / Manage Server are at least **admin**.")
        return "\n".join(lines)


# ---------------------------------------------------------------- slash commands


class AccessDenied(app_commands.CheckFailure):
    def __init__(self, needed: Level, actual: Level) -> None:
        self.needed, self.actual = needed, actual
        super().__init__(
            f"That needs access level **{needed.label}** and yours is **{actual.label}**. "
            "Ask a server admin to give your role access with `/access role`."
        )


def require(level: Level):
    """``@require(Level.TRUSTED)`` on a slash command: refuse anyone below ``level``."""

    async def predicate(interaction: discord.Interaction) -> bool:
        manager: AccessManager = interaction.client.access
        actual = manager.level_of(interaction.user, interaction.guild)
        if actual >= level:
            return True
        raise AccessDenied(level, actual)

    return app_commands.check(predicate)
