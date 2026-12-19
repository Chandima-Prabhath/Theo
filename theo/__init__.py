"""Theo - a CPU-only voice-call AI assistant for Discord.

Pipeline: Discord voice (discord-ext-voice-recv) -> webrtcvad segmentation
-> moonshine STT (CPU, keyterm-biased wake word) -> NVIDIA-hosted LLM with
tool calls -> edge-tts speech.
"""

__version__ = "0.1.0"
