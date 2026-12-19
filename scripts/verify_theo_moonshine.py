"""Full integration check: config -> MoonshineSTT -> transcribe -> close.

Run from anywhere; paths are resolved relative to this file's repo root.
Requires the package dependencies installed (moonshine-voice, edge-tts) and
ffmpeg on PATH (only used if the test clip must be synthesized first time).
"""
import subprocess
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np

# 1. whole-package import check (bot.py pulls in session, llm, voice)
import theo
from theo.bot import TheoBot  # noqa: F401
from theo.main import main  # noqa: F401
print(f"theo {theo.__version__}: all modules import OK")

# 2. config defaults + validation
from theo.config import Config

cfg = Config.load()
print(f"stt_language={cfg.stt_language!r} stt_model={cfg.stt_model!r}")
assert cfg.stt_language == "en" and cfg.stt_model == "tiny-streaming"
stt_problems = [p for p in cfg.validate() if "STT_LANGUAGE" in p]
assert stt_problems == [], stt_problems  # token complaints are expected without .env

# 3. wrapper round trip on the wake-word clip (keyterms from wake words)
from theo.voice.stt import MoonshineSTT

WAV = ROOT / "scripts" / "_testdata" / "wakeword.wav"
if not WAV.exists():  # first run: synthesize the clip with edge-tts + ffmpeg
    import asyncio

    WAV.parent.mkdir(parents=True, exist_ok=True)
    mp3 = WAV.with_suffix(".mp3")
    print(f"[setup] synthesizing test clip -> {mp3}")

    async def _synth() -> None:
        import edge_tts

        await edge_tts.Communicate(
            "Theo, can you tell me what time it is right now please?",
            "en-US-EmmaMultilingualNeural",
        ).save(str(mp3))

    asyncio.run(_synth())
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp3),
         "-ar", "16000", "-ac", "1", str(WAV)],
        check=True,
    )

stt = MoonshineSTT(cfg)
with wave.open(str(WAV), "rb") as w:
    audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(
        np.float32
    ) / 32768.0
t0 = time.time()
text, lang = stt.transcribe(audio)
print(f"wrapper transcribe ({time.time() - t0:.2f}s): {text!r} lang={lang!r}")
assert text.lower().startswith("theo"), text
stt.close()
stt.close()  # idempotency check
print("ALL CHECKS PASSED")
