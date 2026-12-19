"""Admin slash commands: change Theo's voice, STT model, wake mode and LLM live.

All of these default to members with the "Manage Server" permission (server
admins can change that under Server Settings -> Integrations). Changes apply
immediately and are saved to settings.json, so they survive a restart.

    /tts voice|voices|speed|pitch|volume|test|reset
    /stt model        /wake mode        /llm model temperature
    /settings [reset]
"""
from __future__ import annotations

import asyncio
import io
import logging
from typing import TYPE_CHECKING, Literal, Optional

import discord
from discord import app_commands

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
            default_permissions=discord.Permissions(manage_guild=True),
        )
        self.bot = bot

    # ---- voice ------------------------------------------------------------

    @app_commands.command(name="voice", description="Pick Theo's voice (type to search the Edge voice list)")
    @app_commands.describe(voice="Voice name, e.g. en-US-AvaMultilingualNeural; start typing to search")
    async def voice(self, interaction: discord.Interaction, voice: str) -> None:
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
            return [app_commands.Choice(name=_label(v), value=v["name"]) for v in catalog.search(current, limit=25)]
        names = sorted(set(LANGUAGE_VOICES.values()))
        return [app_commands.Choice(name=n, value=n) for n in names if current.lower() in n.lower()][:25]

    # ---- list -------------------------------------------------------------

    @app_commands.command(name="voices", description="List available Edge voices")
    @app_commands.describe(
        locale="Language/locale prefix, e.g. en, en-GB, si-LK, de",
        gender="Female or Male",
        search="Text to look for in the name or personality",
    )
    async def voices(
        self,
        interaction: discord.Interaction,
        locale: str = "",
        gender: Optional[Literal["Female", "Male"]] = None,
        search: str = "",
    ) -> None:
        catalog = self.bot.voices
        if not len(catalog):
            await interaction.response.send_message(
                "The voice list has not been fetched yet (no internet?). Try again in a minute, "
                "or use `/tts voice` with a name you know.", ephemeral=True)
            return
        found = catalog.search(search, locale, gender or "", limit=200)
        lines = [f"`{v['name']}` {v['gender'][:1]}" + (f" — {v['personalities']}" if v["personalities"] else "")
                 for v in found[:25]]
        head = f"**{len(found)}** voice(s)" + (f" (showing 25; narrow with locale/search)" if len(found) > 25 else "")
        head += f" · source: {catalog.source}"
        await interaction.response.send_message(_clip(head + "\n" + "\n".join(lines)), ephemeral=True)

    @voices.autocomplete("locale")
    async def _locale_ac(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        cur = current.lower()
        return [app_commands.Choice(name=l, value=l) for l in self.bot.voices.locales() if cur in l.lower()][:25]

    # ---- tuning -----------------------------------------------------------

    @app_commands.command(name="speed", description="Speaking speed (0 = normal)")
    @app_commands.describe(percent="-50 (slower) to +100 (faster)")
    async def speed(self, interaction: discord.Interaction, percent: app_commands.Range[int, -50, 100]) -> None:
        self.bot.settings.set(tts_rate=f"{percent:+d}%")
        await interaction.response.send_message(f"Speed set to `{percent:+d}%`. Try `/tts test`.", ephemeral=True)

    @app_commands.command(name="pitch", description="Voice pitch (0 = normal)")
    @app_commands.describe(hz="-50 (deeper) to +50 (higher)")
    async def pitch(self, interaction: discord.Interaction, hz: app_commands.Range[int, -50, 50]) -> None:
        self.bot.settings.set(tts_pitch=f"{hz:+d}Hz")
        await interaction.response.send_message(f"Pitch set to `{hz:+d}Hz`. Try `/tts test`.", ephemeral=True)

    @app_commands.command(name="volume", description="Loudness of Theo's voice (0 = normal)")
    @app_commands.describe(percent="-50 to +50")
    async def volume(self, interaction: discord.Interaction, percent: app_commands.Range[int, -50, 50]) -> None:
        self.bot.settings.set(tts_volume=f"{percent:+d}%")
        await interaction.response.send_message(f"Volume set to `{percent:+d}%`.", ephemeral=True)

    @app_commands.command(name="test", description="Hear the current voice settings (sent as an audio file)")
    @app_commands.describe(text="What to say", voice="Try a voice without saving it")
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
    async def reset(self, interaction: discord.Interaction) -> None:
        cleared = self.bot.settings.reset(*TTS_KEYS)
        await interaction.response.send_message(
            "Voice settings reset." if cleared else "Nothing to reset.", ephemeral=True)


def settings_text(bot: "TheoBot") -> str:
    c = bot.cfg
    lines = [
        f"**voice** `{bot.tts.voice_for(c.stt_language)}`"
        + (" (chosen)" if c.tts_voice_override else " (default)"),
        f"**tts tuning** speed `{c.tts_rate}` · pitch `{c.tts_pitch}` · volume `{c.tts_volume}`",
        f"**stt** `moonshine {c.stt_model}` ({c.stt_language})",
        f"**wake** `{c.wake_mode}` · word(s): {', '.join(c.wake_words)} · window {c.unlock_seconds}s",
        f"**llm** `{c.nim_model}` · temperature `{c.nim_temperature}`",
        f"**saved overrides** {', '.join(bot.settings.overrides) or 'none'}",
        f"**voice catalog** {len(bot.voices)} voices ({bot.voices.source})",
    ]
    return "\n".join(lines)


def register_commands(bot: "TheoBot") -> None:
    tree = bot.tree
    tree.add_command(TTSGroup(bot))

    @tree.command(name="stt", description="Switch the speech-recognition model (bigger = more accurate, slower)")
    @app_commands.describe(model="tiny is fastest, medium is most accurate")
    @app_commands.default_permissions(manage_guild=True)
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
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def wake_cmd(interaction: discord.Interaction, mode: Literal["auto", "always", "off"]) -> None:
        bot.settings.set(wake_mode=mode)
        await interaction.response.send_message(f"Wake mode: `{mode}`.", ephemeral=True)

    @tree.command(name="llm", description="Change the language model or its temperature")
    @app_commands.describe(model="NIM model id, e.g. meta/llama-3.1-70b-instruct", temperature="0 precise … 2 creative")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def llm_cmd(
        interaction: discord.Interaction,
        model: Optional[str] = None,
        temperature: Optional[app_commands.Range[float, 0.0, 2.0]] = None,
    ) -> None:
        if model is None and temperature is None:
            await interaction.response.send_message(
                f"Current: `{bot.cfg.nim_model}` at temperature `{bot.cfg.nim_temperature}`.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        changes: dict = {}
        if model:
            previous = bot.cfg.nim_model
            bot.cfg.nim_model = model.strip()
            try:  # prove the model answers before keeping it
                await asyncio.to_thread(
                    bot.nim.chat, [{"role": "user", "content": "Reply with: ok"}], None,
                    stream=False, max_tokens=16)
            except Exception as exc:  # noqa: BLE001
                bot.cfg.nim_model = previous
                await interaction.followup.send(f"`{model}` did not work: `{exc}`. Kept `{previous}`.")
                return
            changes["nim_model"] = bot.cfg.nim_model
        if temperature is not None:
            changes["nim_temperature"] = float(temperature)
        bot.settings.set(**changes)
        await interaction.followup.send("Updated: " + ", ".join(f"{k}=`{v}`" for k, v in changes.items()))

    @tree.command(name="settings", description="Show Theo's current settings")
    @app_commands.describe(reset="Forget all saved overrides and go back to .env defaults")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def settings_cmd(interaction: discord.Interaction, reset: bool = False) -> None:
        if reset:
            cleared = bot.settings.reset()
            note = f"Cleared: {', '.join(cleared)}.\n" if cleared else "No saved overrides.\n"
            await interaction.response.send_message(note + settings_text(bot), ephemeral=True)
            return
        await interaction.response.send_message(settings_text(bot), ephemeral=True)
