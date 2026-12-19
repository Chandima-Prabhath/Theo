"""End-to-end check of the parts that do not need Discord.

    python scripts/selftest.py

1. LLM   - one streamed NIM chat call
2. TTS   - synthesize a sentence with edge-tts (saved to selftest.mp3)
3. STT   - decode that mp3 with ffmpeg, run it through the same conditioning +
           Moonshine path the bot uses, and print what it heard

If step 3 prints roughly the sentence you synthesized, recognition itself is
fine and any remaining inaccuracy is the live audio path (mic, noise, level).
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from theo.config import Config  # noqa: E402
from theo.llm.client import NIMClient  # noqa: E402
from theo.voice.stt import MoonshineSTT  # noqa: E402
from theo.voice.tts import EdgeTTS  # noqa: E402

SENTENCE = "Hey Theo, what time is it right now?"


def main() -> int:
    cfg = Config.load()
    ok = True

    print("== LLM ==")
    try:
        t0 = time.monotonic()
        r = NIMClient(cfg).chat(
            [{"role": "user", "content": "Reply with exactly: voice check ok"}], stream=True
        )
        print(f"  {r.text!r}  ({time.monotonic() - t0:.1f}s, model={cfg.nim_model})")
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"  FAILED: {exc!r}")

    print("== TTS ==")
    mp3 = b""
    try:
        t0 = time.monotonic()
        mp3 = asyncio.run(EdgeTTS(cfg).synthesize(SENTENCE, "en"))
        Path("selftest.mp3").write_bytes(mp3)
        print(f"  {len(mp3) // 1024} KB in {time.monotonic() - t0:.1f}s -> selftest.mp3")
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"  FAILED: {exc!r}")

    print(f"== STT ({cfg.stt_model}) ==")
    if mp3:
        try:
            pcm = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", "selftest.mp3", "-ar", "16000", "-ac", "1",
                 "-f", "s16le", "-"],
                check=True, capture_output=True,
            ).stdout
            audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
            stt = MoonshineSTT(cfg)
            t0 = time.monotonic()
            text, _ = stt.transcribe(audio)
            print(f"  said : {SENTENCE!r}\n  heard: {text!r}  ({time.monotonic() - t0:.1f}s)")
        except Exception as exc:  # noqa: BLE001
            ok = False
            print(f"  FAILED: {exc!r}")
    print("RESULT:", "all good" if ok else "problems above")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
