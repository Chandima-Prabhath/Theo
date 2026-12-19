"""Smoke test for moonshine-voice STT on synthetic speech (edge-tts).

Usage: python moonshine_smoke.py [TINY_STREAMING|BASE_STREAMING|SMALL_STREAMING|TINY|BASE]
"""
import asyncio
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np

DATA = Path(__file__).resolve().parent / "_testdata"
DATA.mkdir(parents=True, exist_ok=True)

TESTS = [
    ("The quick brown fox jumps over the lazy dog near the river bank.", "plain"),
    ("Theo, can you tell me what time it is right now please?", "wakeword"),
]


async def synth(text: str, name: str) -> np.ndarray:
    import edge_tts

    mp3 = DATA / f"{name}.mp3"
    await edge_tts.Communicate(text, "en-US-EmmaMultilingualNeural").save(str(mp3))
    wavp = DATA / f"{name}.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(mp3), "-ar", "16000", "-ac", "1", str(wavp)],
        check=True,
        capture_output=True,
    )
    with wave.open(str(wavp), "rb") as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return pcm.astype(np.float32) / 32768.0


def main() -> None:
    arch_name = sys.argv[1] if len(sys.argv) > 1 else "TINY_STREAMING"

    from moonshine_voice import Transcriber, get_model_for_language
    from moonshine_voice.moonshine_api import ModelArch

    arch = getattr(ModelArch, arch_name)
    t0 = time.time()
    model_path, model_arch = get_model_for_language("en", arch)
    dl_s = time.time() - t0
    print(f"model ready ({model_arch.name}) in {dl_s:.1f}s -> {model_path}")

    tr = Transcriber(model_path, model_arch)
    try:
        # wake-word biasing test
        tr.set_keyterms(["Theo"])
        for text, name in TESTS:
            audio = asyncio.run(synth(text, name))
            t0 = time.time()
            transcript = tr.transcribe_without_streaming(audio.tolist(), 16000)
            took = time.time() - t0
            got = " ".join(line.text.strip() for line in transcript.lines).strip()
            print(f"[{name}] audio={audio.size / 16000:.2f}s stt={took:.2f}s")
            print(f"  said : {text}")
            print(f"  heard: {got}")
    finally:
        tr.close()


if __name__ == "__main__":
    main()
