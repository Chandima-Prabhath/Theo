"""Bootstrap: configure logging, load config, run the bot."""
from __future__ import annotations

import ctypes.util
import logging
import shutil
import sys
import time

import discord

from theo.bot import TheoBot
from theo.config import Config


class _Throttle(logging.Filter):
    """Let one record through per interval, counting the rest."""

    def __init__(self, every: float = 30.0) -> None:
        super().__init__()
        self.every, self._last, self._dropped = every, 0.0, 0

    def filter(self, record: logging.LogRecord) -> bool:
        now = time.monotonic()
        if now - self._last >= self.every:
            if self._dropped:
                record.msg = f"{record.msg} (+{self._dropped} similar suppressed)"
                self._dropped = 0
            self._last = now
            return True
        self._dropped += 1
        return False


def preflight() -> list[str]:
    """Voice-specific environment problems, with the fix for each."""
    problems = []
    if discord.version_info < (2, 7):
        problems.append(
            f"discord.py {discord.__version__} is too old: Discord now requires DAVE "
            "voice encryption. Run: pip install -U 'discord.py[voice]>=2.7'"
        )
    try:
        import davey  # noqa: F401
    except ImportError:
        problems.append("`davey` is missing (needed for encrypted voice): pip install davey")
    else:
        from importlib.metadata import version

        dv = version("davey")
        major_minor = tuple(int(x) for x in dv.split(".")[:2])
        if major_minor >= (0, 2) and discord.version_info < (2, 8):
            problems.append(
                f"davey {dv} is incompatible with discord.py {discord.__version__} "
                "(Theo would hear nothing: NoDecryptorForUser). "
                "Run: pip install 'davey>=0.1.6,<0.2'"
            )
    if shutil.which("ffmpeg") is None:
        problems.append(
            "ffmpeg not found, so Theo cannot speak. Fedora: "
            "sudo dnf install ffmpeg-free (or ffmpeg via RPM Fusion)"
        )
    if not ctypes.util.find_library("opus"):
        problems.append("libopus not found. Fedora: sudo dnf install opus")
    return problems


def main() -> None:
    cfg = Config.load()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    # voice-recv logs every gateway payload's unknown keys (e.g. 'seq') at INFO
    logging.getLogger("discord.ext.voice_recv.gateway").setLevel(logging.WARNING)
    reader_log = logging.getLogger("discord.ext.voice_recv.reader")
    reader_log.setLevel(logging.WARNING)  # rtcp spam
    reader_log.addFilter(_Throttle())  # repeated transport CryptoErrors
    log = logging.getLogger("theo")

    for problem in (*cfg.validate(), *preflight()):
        log.error(problem)
    if not cfg.discord_token:
        print("Set DISCORD_TOKEN in your .env first. See .env.example.", file=sys.stderr)
        sys.exit(2)

    log.info(
        "Theo %s starting | model=%s stt=moonshine/%s(%s)",
        __import__("theo").__version__,
        cfg.nim_model,
        cfg.stt_model,
        cfg.stt_language,
    )
    bot = TheoBot(cfg)
    log.info("tts engines: %s", bot.tts.status_line())  # after saved settings were applied
    try:
        bot.run(cfg.discord_token, log_handler=None)
    except discord.LoginFailure:
        print("DISCORD_TOKEN was rejected by Discord. Check the token and intents.", file=sys.stderr)
        sys.exit(3)
    except KeyboardInterrupt:
        log.info("shutting down")
