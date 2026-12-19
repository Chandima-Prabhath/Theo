"""Bootstrap: configure logging, load config, run the bot."""
from __future__ import annotations

import logging
import sys

import discord

from theo.bot import TheoBot
from theo.config import Config


def main() -> None:
    cfg = Config.load()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    log = logging.getLogger("theo")

    for problem in cfg.validate():
        log.error(problem)
    if not cfg.discord_token:
        print("Set DISCORD_TOKEN in your .env first. See .env.example.", file=sys.stderr)
        sys.exit(2)

    log.info(
        "Theo %s starting | model=%s stt=moonshine/%s(%s) tts=%s",
        __import__("theo").__version__,
        cfg.nim_model,
        cfg.stt_model,
        cfg.stt_language,
        cfg.tts_default_voice,
    )
    bot = TheoBot(cfg)
    try:
        bot.run(cfg.discord_token, log_handler=None)
    except discord.LoginFailure:
        print("DISCORD_TOKEN was rejected by Discord. Check the token and intents.", file=sys.stderr)
        sys.exit(3)
    except KeyboardInterrupt:
        log.info("shutting down")
