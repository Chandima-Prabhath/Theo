"""A live HUD inside a Discord text channel: one embed that Theo keeps editing."""
from __future__ import annotations

import asyncio
import logging

import discord

from theo.hud.bus import HudBus

log = logging.getLogger("theo.hud")
COLORS = {"idle": 0x6F8B99, "listening": 0x5CE1FF, "thinking": 0xFFB454, "speaking": 0x7DFFB2}
ICONS = {"idle": "⚪", "listening": "🔵", "thinking": "🟠", "speaking": "🟢"}
EDIT_EVERY_S = 3.0  # Discord rate-limits message edits; one per few seconds is plenty


def render(snapshot: dict) -> discord.Embed:
    h = snapshot["hud"]
    state = h.get("state", "idle")
    e = discord.Embed(title=f"THEO  ·  {h.get('channel') or 'standby'}", color=COLORS.get(state, 0x5CE1FF),
                      description=f"{ICONS.get(state, '⚪')} **{state.upper()}**")
    if h.get("members"):
        e.add_field(name="In the call", value=", ".join(m["name"] for m in h["members"] if not m.get("bot"))[:1000] or "-", inline=False)
    lines = [f"**{l['who']}:** {l['text'][:140]}" for l in h.get("transcript", [])[-5:]]
    if lines:
        e.add_field(name="Transcript", value="\n".join(lines)[:1000], inline=False)
    for p in [w for w in snapshot.get("desk", []) if w["kind"] in ("text", "list", "code", "metric")][-2:]:
        e.add_field(name=p["title"], value=(p["body"][:900] or "-"), inline=False)
    if h.get("stats"):
        e.set_footer(text="  ·  ".join(f"{k} {v}" for k, v in h["stats"].items())[:200])
    return e


class TextHud:
    def __init__(self, bus: HudBus) -> None:
        self.bus = bus
        self._live: dict[int, asyncio.Task] = {}

    def running(self, guild_id: int) -> bool:
        t = self._live.get(guild_id)
        return t is not None and not t.done()

    async def start(self, guild_id: int, channel: discord.abc.Messageable) -> None:
        self.stop(guild_id)
        message = await channel.send(embed=render(self.bus.snapshot(guild_id)), allowed_mentions=discord.AllowedMentions.none())
        self._live[guild_id] = asyncio.create_task(self._run(guild_id, message), name=f"theo-texthud-{guild_id}")

    def stop(self, guild_id: int) -> bool:
        t = self._live.pop(guild_id, None)
        if t:
            t.cancel()
        return t is not None

    async def _run(self, guild_id: int, message: discord.Message) -> None:
        q = self.bus.subscribe(guild_id)
        try:
            while True:
                await q.get()
                await asyncio.sleep(EDIT_EVERY_S)  # let a burst of events collapse into one edit
                while not q.empty():
                    q.get_nowait()
                try:
                    await message.edit(embed=render(self.bus.snapshot(guild_id)))
                except discord.NotFound:
                    return  # someone deleted it
                except discord.HTTPException:
                    log.debug("text HUD edit failed", exc_info=True)
        finally:
            self.bus.unsubscribe(q)
