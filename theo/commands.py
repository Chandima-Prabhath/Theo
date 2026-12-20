"""Admin slash commands: change Theo's voice, STT model, wake mode and LLM live.

Who may run what is decided by Theo's own access levels (see theo/access.py):
voice styling needs ``trusted``; models, wake mode and role mapping need
``admin`` (Discord Administrator / Manage Server count as admin). Changes apply
immediately and are saved to settings.json, so they survive a restart.

    /tts browse|voice|voices|engine|speed|pitch|volume|test|reset
    /stt model        /wake mode        /llm provider model primary temperature
    /settings [reset]
    /access role|clear|default|list|whoami|setup
    /memory view|forget|export|wipe|stats
    /hud link|start|stop|clear
"""
from __future__ import annotations

import asyncio
import io
import logging
from typing import TYPE_CHECKING, Literal, Optional

import discord
from discord import app_commands

from theo.access import Level, require
from theo.voice.stt import VALID_ARCHS
from theo.voice.tts import LANGUAGE_VOICES

if TYPE_CHECKING:
    from theo.bot import TheoBot

log = logging.getLogger("theo.commands")

TTS_KEYS = ("tts_voice_override", "tts_rate", "tts_pitch", "tts_volume")


def _clip(text: str, n: int = 1900) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def _label(v: dict) -> str:
    extra = f" · {v['personalities']}" if v.get("personalities") else ""
    return f"{v['name']} · {v['gender']}{extra}"[:100]


def _mp3_file(mp3: bytes, name: str = "preview.mp3") -> discord.File:
    return discord.File(io.BytesIO(mp3), filename=name)


class TTSGroup(app_commands.Group):
    def __init__(self, bot: "TheoBot") -> None:
        super().__init__(
            name="tts",
            description="Change how Theo sounds",
            guild_only=True,
        )
        self.bot = bot

    # ---- voice ------------------------------------------------------------

    @app_commands.command(name="voice", description="Pick Theo's voice (type to search the Edge voice list)")
    @app_commands.describe(
        voice="Voice name, e.g. en-US-AvaMultilingualNeural; start typing to search",
        gender="Narrow the suggestions to Female or Male voices",
        language="Narrow the suggestions to a language, e.g. English",
        country="Narrow the suggestions to a country, e.g. Sri Lanka",
    )
    @require(Level.TRUSTED)
    async def voice(
        self,
        interaction: discord.Interaction,
        voice: str,
        gender: Optional[Literal["Female", "Male"]] = None,
        language: Optional[str] = None,
        country: Optional[str] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        catalog = self.bot.voices
        name = voice.strip()
        known = catalog.get(name)
        if len(catalog) and known is None:
            close = catalog.search(name, limit=5)
            hint = ("\nDid you mean: " + ", ".join(f"`{v['name']}`" for v in close)) if close else ""
            await interaction.followup.send(f"`{name}` is not an available Edge voice.{hint}\nTry `/tts voices`.")
            return
        name = known["name"] if known else name
        try:  # prove it works (and give a preview) before saving
            mp3 = await self.bot.tts.synthesize("Hi, this is how I sound now.", voice=name)
        except Exception as exc:  # noqa: BLE001
            await interaction.followup.send(f"Could not synthesize with `{name}`: `{exc}`. Voice unchanged.")
            return
        self.bot.settings.set(tts_voice_override=name)
        await interaction.followup.send(f"Voice set to `{name}`.", file=_mp3_file(mp3))

    @voice.autocomplete("voice")
    async def _voice_ac(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        catalog = self.bot.voices
        if len(catalog):
            ns = interaction.namespace
            found = catalog.search(
                current,
                gender=getattr(ns, "gender", None) or "",
                language=getattr(ns, "language", None) or "",
                country=getattr(ns, "country", None) or "",
                limit=25,
            )
            return [app_commands.Choice(name=_label(v), value=v["name"]) for v in found]
        names = sorted(set(LANGUAGE_VOICES.values()))
        return [app_commands.Choice(name=n, value=n) for n in names if current.lower() in n.lower()][:25]

    # ---- list -------------------------------------------------------------

    @app_commands.command(name="voices", description="List available Edge voices")
    @app_commands.describe(
        gender="Female or Male",
        language="e.g. English, Sinhala, German",
        country="e.g. United States, Sri Lanka",
        locale="Locale prefix, e.g. en-GB, si-LK (alternative to language/country)",
        search="Text to look for in the name or personality",
    )
    @require(Level.MEMBER)
    async def voices(
        self,
        interaction: discord.Interaction,
        gender: Optional[Literal["Female", "Male"]] = None,
        language: Optional[str] = None,
        country: Optional[str] = None,
        locale: str = "",
        search: str = "",
    ) -> None:
        catalog = self.bot.voices
        if not len(catalog):
            await interaction.response.send_message(
                "The voice list has not been fetched yet (no internet?). Try again in a minute, "
                "or use `/tts voice` with a name you know.", ephemeral=True)
            return
        found = catalog.search(
            search, locale, gender or "", limit=500, language=language or "", country=country or ""
        )
        lines = [f"`{v['name']}` {v['gender'][:1]} · {v['country']}" + (f" — {v['personalities']}" if v["personalities"] else "")
                 for v in found[:25]]
        head = f"**{len(found)}** voice(s)" + (" (showing 25; narrow with language/country/gender)" if len(found) > 25 else "")
        head += f" · source: {catalog.source}"
        await interaction.response.send_message(_clip(head + "\n" + "\n".join(lines)), ephemeral=True)

    @voices.autocomplete("language")
    async def _language_ac(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return self._language_choices(interaction, current)

    @voices.autocomplete("country")
    async def _country_ac(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return self._country_choices(interaction, current)

    @voice.autocomplete("language")
    async def _voice_language_ac(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return self._language_choices(interaction, current)

    @voice.autocomplete("country")
    async def _voice_country_ac(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return self._country_choices(interaction, current)

    def _language_choices(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        # cascade: once a country is chosen only its languages are offered
        country = getattr(interaction.namespace, "country", None) or ""
        cur = current.lower()
        return [app_commands.Choice(name=l, value=l) for l in self.bot.voices.languages(country) if cur in l.lower()][:25]

    def _country_choices(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        language = getattr(interaction.namespace, "language", None) or ""
        cur = current.lower()
        return [app_commands.Choice(name=c, value=c) for c in self.bot.voices.countries(language) if cur in c.lower()][:25]

    # ---- browse -----------------------------------------------------------

    @app_commands.command(name="browse", description="Browse voices by gender, language and country, then preview and pick one")
    @app_commands.describe(
        gender="Female or Male",
        language="e.g. English, Tamil, Japanese",
        country="e.g. Australia, India, Sri Lanka",
    )
    @require(Level.TRUSTED)
    async def browse(
        self,
        interaction: discord.Interaction,
        gender: Optional[Literal["Female", "Male"]] = None,
        language: Optional[str] = None,
        country: Optional[str] = None,
    ) -> None:
        catalog = self.bot.voices
        if not len(catalog):
            await interaction.response.send_message("The voice list has not been fetched yet. Try again in a minute.", ephemeral=True)
            return
        found = catalog.search(gender=gender or "", language=language or "", country=country or "", limit=500)
        if not found:
            await interaction.response.send_message(
                "No voice matches that. Use the suggestions for language and country; "
                "they only offer values that exist.", ephemeral=True)
            return
        desc = ", ".join(x for x in (gender, language, country) if x) or "all voices"
        view = VoicePickerView(self.bot, found[:25])
        extra = f" (showing the first 25 of {len(found)}, narrow it down for more)" if len(found) > 25 else ""
        await interaction.response.send_message(
            f"**{len(found)}** voice(s) for **{desc}**{extra}. Pick one, then **Preview** or **Use this voice**.",
            view=view, ephemeral=True)

    @browse.autocomplete("language")
    async def _browse_language_ac(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return self._language_choices(interaction, current)

    @browse.autocomplete("country")
    async def _browse_country_ac(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return self._country_choices(interaction, current)

    @app_commands.command(name="engine", description="Choose which speech engine Theo tries first")
    @app_commands.describe(order="phonon first (fast, self-hosted) or edge first (cloud)")
    @require(Level.ADMIN)
    async def engine(self, interaction: discord.Interaction, order: Literal["phonon,edge", "edge,phonon", "edge"]) -> None:
        if "phonon" in order and not self.bot.tts.phonon.enabled:
            await interaction.response.send_message(
                "Phonon is not configured. Set `PHONON_BASE_URL` in `.env` and restart.", ephemeral=True)
            return
        self.bot.settings.set(tts_order=order)
        await interaction.response.send_message(f"Speech engines: `{order}`.", ephemeral=True)

    # ---- tuning -----------------------------------------------------------

    @app_commands.command(name="speed", description="Speaking speed (0 = normal)")
    @app_commands.describe(percent="-50 (slower) to +100 (faster)")
    @require(Level.TRUSTED)
    async def speed(self, interaction: discord.Interaction, percent: app_commands.Range[int, -50, 100]) -> None:
        self.bot.settings.set(tts_rate=f"{percent:+d}%")
        await interaction.response.send_message(f"Speed set to `{percent:+d}%`. Try `/tts test`.", ephemeral=True)

    @app_commands.command(name="pitch", description="Voice pitch (0 = normal)")
    @app_commands.describe(hz="-50 (deeper) to +50 (higher)")
    @require(Level.TRUSTED)
    async def pitch(self, interaction: discord.Interaction, hz: app_commands.Range[int, -50, 50]) -> None:
        self.bot.settings.set(tts_pitch=f"{hz:+d}Hz")
        await interaction.response.send_message(f"Pitch set to `{hz:+d}Hz`. Try `/tts test`.", ephemeral=True)

    @app_commands.command(name="volume", description="Loudness of Theo's voice (0 = normal)")
    @app_commands.describe(percent="-50 to +50")
    @require(Level.TRUSTED)
    async def volume(self, interaction: discord.Interaction, percent: app_commands.Range[int, -50, 50]) -> None:
        self.bot.settings.set(tts_volume=f"{percent:+d}%")
        await interaction.response.send_message(f"Volume set to `{percent:+d}%`.", ephemeral=True)

    @app_commands.command(name="test", description="Hear the current voice settings (sent as an audio file)")
    @app_commands.describe(text="What to say", voice="Try a voice without saving it")
    @require(Level.TRUSTED)
    async def test(
        self,
        interaction: discord.Interaction,
        text: str = "Hello, this is a test of my voice.",
        voice: Optional[str] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            mp3 = await self.bot.tts.synthesize(text[:300], voice=voice.strip() if voice else None)
        except Exception as exc:  # noqa: BLE001
            await interaction.followup.send(f"TTS failed: `{exc}`")
            return
        who = voice or self.bot.tts.voice_for(self.bot.cfg.stt_language)
        await interaction.followup.send(f"`{who}`", file=_mp3_file(mp3))

    @test.autocomplete("voice")
    async def _test_voice_ac(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return await self._voice_ac(interaction, current)

    @app_commands.command(name="reset", description="Back to the default voice, speed, pitch and volume")
    @require(Level.TRUSTED)
    async def reset(self, interaction: discord.Interaction) -> None:
        cleared = self.bot.settings.reset(*TTS_KEYS)
        await interaction.response.send_message(
            "Voice settings reset." if cleared else "Nothing to reset.", ephemeral=True)


class VoicePickerView(discord.ui.View):
    """A select of up to 25 voices with Preview / Use buttons (ephemeral, per invoker)."""

    def __init__(self, bot: "TheoBot", voices: list[dict]) -> None:
        super().__init__(timeout=300)
        self.bot = bot
        self.selected: str | None = None
        self._by_name = {v["name"]: v for v in voices}
        select = discord.ui.Select(
            placeholder="Choose a voice…",
            options=[
                discord.SelectOption(
                    label=v["name"][:100],
                    value=v["name"],
                    description=f"{v['gender']} · {v['language']} ({v['country']})"[:100],
                )
                for v in voices
            ],
        )
        select.callback = self._on_select
        self.add_item(select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        level = self.bot.access.level_of(interaction.user, interaction.guild)
        if level < Level.TRUSTED:
            await interaction.response.send_message("You no longer have access to change my voice.", ephemeral=True)
            return False
        return True

    async def _on_select(self, interaction: discord.Interaction) -> None:
        self.selected = interaction.data["values"][0]
        v = self._by_name[self.selected]
        await interaction.response.send_message(
            f"Selected `{v['name']}` ({v['gender']}, {v['language']}, {v['country']}).", ephemeral=True)

    async def _synth(self, interaction: discord.Interaction, text: str) -> bytes | None:
        if not self.selected:
            await interaction.response.send_message("Pick a voice from the list first.", ephemeral=True)
            return None
        await interaction.response.defer(ephemeral=True)
        try:
            return await self.bot.tts.synthesize(text, voice=self.selected)
        except Exception as exc:  # noqa: BLE001
            await interaction.followup.send(f"Could not synthesize with `{self.selected}`: `{exc}`")
            return None

    @discord.ui.button(label="Preview", style=discord.ButtonStyle.secondary)
    async def preview(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        mp3 = await self._synth(interaction, "Hi, this is how I would sound.")
        if mp3:
            await interaction.followup.send(f"`{self.selected}`", file=_mp3_file(mp3), ephemeral=True)

    @discord.ui.button(label="Use this voice", style=discord.ButtonStyle.success)
    async def use(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        mp3 = await self._synth(interaction, "Hi, this is how I sound now.")
        if mp3:
            self.bot.settings.set(tts_voice_override=self.selected)
            await interaction.followup.send(f"Voice set to `{self.selected}`.", file=_mp3_file(mp3), ephemeral=True)


def settings_text(bot: "TheoBot") -> str:
    c = bot.cfg
    lines = [
        f"**voice** `{bot.tts.voice_for(c.stt_language)}`"
        + (" (chosen)" if c.tts_voice_override else " (default)"),
        f"**tts engines** {bot.tts.status_line()}",
        f"**tts tuning** speed `{c.tts_rate}` · pitch `{c.tts_pitch}` · volume `{c.tts_volume}`",
        f"**stt** `moonshine {c.stt_model}` ({c.stt_language})",
        f"**wake** `{c.wake_mode}` · word(s): {', '.join(c.wake_words)} · window {c.unlock_seconds}s",
        f"**llm** {' → '.join(f'`{n}`' for n in c.providers)} · nim `{c.nim_model}` · ollama `{c.ollama_model}` · temperature `{c.nim_temperature}`",
        f"**saved overrides** {', '.join(bot.settings.overrides) or 'none'}",
        f"**voice catalog** {len(bot.voices)} voices ({bot.voices.source}) · "
        f"{len(bot.voices.languages())} languages · {len(bot.voices.countries())} countries",
        f"**access roles** {sum(len(g.get('roles', {})) for g in c.access_config.values())} mapped "
        "(see /access list)",
    ]
    return "\n".join(lines)


class AccessGroup(app_commands.Group):
    """Map Discord roles to what Theo lets them do."""

    def __init__(self, bot: "TheoBot") -> None:
        super().__init__(name="access", description="Decide who may do what with Theo", guild_only=True)
        self.bot = bot

    @app_commands.command(name="role", description="Give a Discord role an access level")
    @app_commands.describe(role="The Discord role", level="blocked < guest < member < trusted < admin")
    @require(Level.ADMIN)
    async def role(
        self,
        interaction: discord.Interaction,
        role: discord.Role,
        level: Literal["blocked", "guest", "member", "trusted", "admin"],
    ) -> None:
        lvl = Level.parse(level)
        caller = self.bot.access.level_of(interaction.user, interaction.guild)
        if lvl >= caller and caller < Level.OWNER:
            await interaction.response.send_message(
                f"You can only hand out levels below your own (**{caller.label}**).", ephemeral=True)
            return
        self.bot.access.set_role(interaction.guild_id, role.id, lvl)
        await interaction.response.send_message(
            f"{role.mention} is now **{lvl.label}**.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="clear", description="Remove a role's access level")
    @app_commands.describe(role="The Discord role")
    @require(Level.ADMIN)
    async def clear(self, interaction: discord.Interaction, role: discord.Role) -> None:
        removed = self.bot.access.clear_role(interaction.guild_id, role.id)
        await interaction.response.send_message(
            f"{role.mention} is back to the default." if removed else f"{role.mention} had no level.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="default", description="Level for people whose roles are not mapped")
    @app_commands.describe(level="guest can only chat and use harmless tools; member is the default")
    @require(Level.ADMIN)
    async def default(self, interaction: discord.Interaction, level: Literal["guest", "member", "trusted"]) -> None:
        self.bot.access.set_default(interaction.guild_id, Level.parse(level))
        await interaction.response.send_message(f"Everyone else is now **{level}**.", ephemeral=True)

    @app_commands.command(name="list", description="Show the role -> level mapping")
    @require(Level.MEMBER)
    async def list(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            self.bot.access.describe(interaction.guild), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="setup", description="Create Theo's access roles here if they are missing")
    @require(Level.ADMIN)
    async def setup(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        notes = await self.bot.access.ensure_roles(interaction.guild)
        await interaction.followup.send(
            ("\n".join(notes) or "Everything was already set up.") + "\n\n" + self.bot.access.describe(interaction.guild),
            allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="whoami", description="Show your own access level")
    async def whoami(self, interaction: discord.Interaction) -> None:
        lvl = self.bot.access.level_of(interaction.user, interaction.guild)
        await interaction.response.send_message(f"You are **{lvl.label}**.", ephemeral=True)


class WipeConfirm(discord.ui.View):
    """Two-step confirmation before everything about a person is erased."""

    def __init__(self, bot: "TheoBot", owner_id: int, target) -> None:
        super().__init__(timeout=60)
        self.bot, self.owner_id, self.target = bot, owner_id, target

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    @discord.ui.button(label="Yes, erase it all", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        n = await asyncio.to_thread(self.bot.memory.wipe, self.target, f"user:{interaction.user.id}")
        self.stop()
        await interaction.response.edit_message(content=f"Done. Erased {n} memories and everything else I kept about {self.target.display_name}.", view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content="Okay, nothing was erased.", view=None)


class MemoryGroup(app_commands.Group):
    """See and control what Theo remembers. Everyone can manage their own memories."""

    def __init__(self, bot: "TheoBot") -> None:
        super().__init__(name="memory", description="What Theo remembers about you", guild_only=True)
        self.bot = bot

    @app_commands.command(name="view", description="See what Theo remembers about you (only you can see this)")
    async def view(self, interaction: discord.Interaction) -> None:
        lines = self.bot.memory.view(interaction.user)
        r = self.bot.memory.store.rapport(self.bot.memory.person(interaction.user))
        head = f"Talked {r['interactions']} times" + (f" · nickname **{r['nickname']}**" if r["nickname"] else "") + "\n" if r else ""
        body = "\n".join(lines) or "Nothing yet."
        await interaction.response.send_message(_clip(head + body + "\n\n`/memory forget id:<number>` removes one."), ephemeral=True)

    @app_commands.command(name="forget", description="Make Theo forget one memory (use the # from /memory view)")
    @app_commands.describe(id="The number shown in /memory view", permanently="Erase it completely instead of keeping it as history")
    async def forget(self, interaction: discord.Interaction, id: int, permanently: bool = True) -> None:
        mem = self.bot.memory
        fact = mem.store.get_fact(id)
        if fact is None or fact.subject != mem.person(interaction.user):
            await interaction.response.send_message("No memory with that number is about you.", ephemeral=True)
            return
        mem.store.forget_fact(id, hard=permanently, actor=f"user:{interaction.user.id}")
        await interaction.response.send_message("Forgotten." if permanently else "Okay, I won't use it any more.", ephemeral=True)

    @app_commands.command(name="export", description="Download everything Theo remembers about you")
    async def export(self, interaction: discord.Interaction) -> None:
        data = self.bot.memory.export(interaction.user).encode()
        await interaction.response.send_message("Here is everything I have about you.", ephemeral=True,
                                                file=discord.File(io.BytesIO(data), filename="theo-memory.json"))

    @app_commands.command(name="wipe", description="Erase everything Theo remembers about you")
    @app_commands.describe(user="(admins only) erase someone else's memories")
    async def wipe(self, interaction: discord.Interaction, user: Optional[discord.Member] = None) -> None:
        target = interaction.user
        if user is not None and user.id != interaction.user.id:
            if not self.bot.access.can(interaction.user, Level.ADMIN, interaction.guild):
                await interaction.response.send_message("Only admins can erase someone else's memories.", ephemeral=True)
                return
            target = user
        await interaction.response.send_message(
            f"This permanently erases everything I remember about **{target.display_name}**. Sure?",
            view=WipeConfirm(self.bot, interaction.user.id, target), ephemeral=True)

    @app_commands.command(name="stats", description="Memory size and recent changes")
    @require(Level.ADMIN)
    async def stats(self, interaction: discord.Interaction) -> None:
        st = self.bot.memory.store.stats()
        log_lines = [f"`{r['action']}` {r['target']} by {r['actor']}" for r in self.bot.memory.store.audit_log(8)]
        await interaction.response.send_message(
            "**memory** " + " · ".join(f"{k} {v}" for k, v in st.items()) + "\n" + "\n".join(log_lines), ephemeral=True)


class HudGroup(app_commands.Group):
    """The HUD: Theo's live screen."""

    def __init__(self, bot: "TheoBot") -> None:
        super().__init__(name="hud", description="Theo's live HUD screen", guild_only=True)
        self.bot = bot

    @app_commands.command(name="link", description="Get the private link to the HUD web page")
    @require(Level.ADMIN)
    async def link(self, interaction: discord.Interaction) -> None:
        if self.bot.hud_server is None:
            await interaction.response.send_message(
                "The HUD is off. Set `HUD_ENABLED=true` in `.env` and restart me.", ephemeral=True)
            return
        await interaction.response.send_message(
            f"**HUD link** (private: anyone with it can watch the live conversation)\n{self.bot.hud_link(interaction.guild_id)}\n"
            "Open it in a browser, or share that window in a Discord call / use it as an OBS browser source.", ephemeral=True)

    @app_commands.command(name="start", description="Post a live HUD message in this channel")
    @require(Level.ADMIN)
    async def start(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message("HUD started here.", ephemeral=True)
        await self.bot.text_hud.start(interaction.guild_id, interaction.channel)

    @app_commands.command(name="stop", description="Stop the live HUD message")
    @require(Level.ADMIN)
    async def stop(self, interaction: discord.Interaction) -> None:
        stopped = self.bot.text_hud.stop(interaction.guild_id)
        await interaction.response.send_message("Stopped." if stopped else "No live HUD message is running.", ephemeral=True)

    @app_commands.command(name="clear", description="Remove the panels from the HUD")
    @require(Level.TRUSTED)
    async def clear(self, interaction: discord.Interaction) -> None:
        self.bot.hud.clear_panels(interaction.guild_id)
        await interaction.response.send_message("Cleared.", ephemeral=True)


def register_commands(bot: "TheoBot") -> None:
    tree = bot.tree
    tree.add_command(TTSGroup(bot))
    tree.add_command(AccessGroup(bot))
    tree.add_command(MemoryGroup(bot))
    tree.add_command(HudGroup(bot))

    @tree.command(name="stt", description="Switch the speech-recognition model (bigger = more accurate, slower)")
    @app_commands.describe(model="tiny is fastest, medium is most accurate")
    @require(Level.ADMIN)
    @app_commands.guild_only()
    async def stt_cmd(
        interaction: discord.Interaction,
        model: Literal["tiny-streaming", "small-streaming", "medium-streaming"],
    ) -> None:
        assert model in VALID_ARCHS
        await interaction.response.defer(ephemeral=True)
        try:  # may download the weights: blocking work belongs in a thread
            await asyncio.to_thread(bot.stt.switch_model, model)
        except Exception as exc:  # noqa: BLE001
            await interaction.followup.send(f"Could not load `{model}`: `{exc}`. Kept `{bot.cfg.stt_model}`.")
            return
        bot.settings.set(stt_model=model)
        await interaction.followup.send(f"Speech recognition is now `{model}`.")

    @tree.command(name="wake", description="Choose when Theo needs the wake word")
    @app_commands.describe(mode="auto: only with 2+ people in the channel · always · off: reply to everything")
    @require(Level.ADMIN)
    @app_commands.guild_only()
    async def wake_cmd(interaction: discord.Interaction, mode: Literal["auto", "always", "off"]) -> None:
        bot.settings.set(wake_mode=mode)
        await interaction.response.send_message(f"Wake mode: `{mode}`.", ephemeral=True)

    @tree.command(name="llm", description="Change the language model, provider order or temperature")
    @app_commands.describe(
        provider="Which provider the model belongs to (default: nim)",
        model="Model id, e.g. meta/llama-3.1-70b-instruct (nim) or qwen2.5:3b (ollama)",
        temperature="0 precise … 2 creative",
        primary="Provider to try first; the other one becomes the fallback",
    )
    @require(Level.ADMIN)
    @app_commands.guild_only()
    async def llm_cmd(
        interaction: discord.Interaction,
        provider: Literal["nim", "ollama"] = "nim",
        model: Optional[str] = None,
        temperature: Optional[app_commands.Range[float, 0.0, 2.0]] = None,
        primary: Optional[Literal["nim", "ollama"]] = None,
    ) -> None:
        if model is None and temperature is None and primary is None:
            await interaction.response.send_message(
                "\n".join(bot.nim.status_lines()) + f"\ntemperature `{bot.cfg.nim_temperature}`", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        changes: dict = {}
        if model:
            attr = "nim_model" if provider == "nim" else "ollama_model"
            previous = getattr(bot.cfg, attr)
            setattr(bot.cfg, attr, model.strip())
            try:  # prove the model answers (this provider only, no fallback) before keeping it
                await asyncio.to_thread(
                    bot.nim.providers[provider].chat, [{"role": "user", "content": "Reply with: ok"}], None,
                    stream=False, max_tokens=16, attempts=1)
            except Exception as exc:  # noqa: BLE001
                setattr(bot.cfg, attr, previous)
                await interaction.followup.send(f"`{model}` did not work on {provider}: `{exc}`. Kept `{previous}`.")
                return
            changes[attr] = getattr(bot.cfg, attr)
        if temperature is not None:
            changes["nim_temperature"] = float(temperature)
        if primary:
            others = [n for n in bot.cfg.providers if n != primary]
            changes["llm_order"] = ",".join([primary, *others] if others else [primary, "nim" if primary == "ollama" else "ollama"])
            bot.nim.mark_ok(primary)
        bot.settings.set(**changes)
        await interaction.followup.send("Updated: " + ", ".join(f"{k}=`{v}`" for k, v in changes.items()))

    @tree.command(name="settings", description="Show Theo's current settings")
    @app_commands.describe(reset="Forget saved overrides (not the access roles) and go back to .env defaults")
    @require(Level.ADMIN)
    @app_commands.guild_only()
    async def settings_cmd(interaction: discord.Interaction, reset: bool = False) -> None:
        if reset:
            cleared = bot.settings.reset()
            note = f"Cleared: {', '.join(cleared)}.\n" if cleared else "No saved overrides.\n"
            await interaction.response.send_message(note + settings_text(bot), ephemeral=True)
            return
        await interaction.response.send_message(settings_text(bot), ephemeral=True)
