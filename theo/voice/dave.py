"""DAVE (end-to-end encrypted voice) receive support.

Discord requires DAVE E2EE on voice calls. discord.py >= 2.7 negotiates DAVE
and encrypts what we *send*, but ``discord-ext-voice-recv`` only strips the
transport encryption from received packets. What is left is still a DAVE frame,
which the Opus decoder turns into garbage or errors, so Theo would be deaf.

``install_dave_decrypt`` wraps the reader's RTP decryptor so each received
frame is additionally decrypted with the connection's DAVE session
(``davey``), keyed by the sender's user id.
"""
from __future__ import annotations

import logging
import time

log = logging.getLogger("theo.voice.dave")

OPUS_SILENCE = b"\xf8\xff\xfe"
DAVE_MAGIC = b"\xfa\xfa"  # trailing marker of a DAVE-encrypted frame


def make_dave_decrypt(inner, vc, media_audio):
    """Build the wrapped ``decrypt_rtp``. Split out so it can be unit-tested."""
    stats = {"ok": 0, "fail": 0, "last_log": 0.0}

    def decrypt_rtp(packet) -> bytes:
        data = inner(packet)
        if data == OPUS_SILENCE:
            return data

        conn = getattr(vc, "_connection", None)
        session = getattr(conn, "dave_session", None)
        if session is None or not getattr(conn, "dave_protocol_version", 0):
            return data  # not in an E2EE call (yet): frames are plain Opus

        user_id = vc._ssrc_to_id.get(packet.ssrc)
        if user_id is None:
            return OPUS_SILENCE  # speaker not identified yet; drop this frame

        try:
            out = bytes(session.decrypt(user_id, media_audio, bytes(data)))
            stats["ok"] += 1
            return out
        except Exception as exc:  # noqa: BLE001
            stats["fail"] += 1
            now = time.monotonic()
            if now - stats["last_log"] > 5:  # rate-limit: ~50 frames/s per speaker
                stats["last_log"] = now
                try:
                    info = (
                        f"ready={session.ready} status={session.status} "
                        f"epoch={session.epoch} members={session.get_user_ids()} "
                        f"proto={conn.dave_protocol_version} "
                        f"pending={conn.dave_pending_transitions}"
                    )
                except Exception as diag_exc:  # noqa: BLE001
                    info = f"(diagnostics unavailable: {diag_exc})"
                log.warning(
                    "DAVE decrypt failed for user %s (ok=%d fail=%d): %s | %s",
                    user_id, stats["ok"], stats["fail"], exc, info,
                )
            # No DAVE trailer => the frame is plain Opus (sender not yet E2EE, or a
            # transition window): "UnencryptedWhenPassthroughDisabled". Pass it on.
            if not data.endswith(DAVE_MAGIC):
                return data
            # Genuine DAVE frame we cannot decrypt (e.g. keys not installed yet):
            # never feed ciphertext to the Opus decoder.
            return OPUS_SILENCE

    return decrypt_rtp


def install_dave_decrypt(vc) -> bool:
    """Patch ``vc``'s active reader. Call right after ``vc.listen(sink)``."""
    reader = getattr(vc, "_reader", None)
    if not reader:
        log.warning("no active reader; cannot install DAVE decrypt")
        return False
    decryptor = reader.decryptor
    if getattr(decryptor, "_theo_dave", False):
        return True
    try:
        import davey
    except ImportError:
        log.error("`davey` is not installed: run `pip install davey` or Theo cannot hear anyone")
        return False
    decryptor.decrypt_rtp = make_dave_decrypt(decryptor.decrypt_rtp, vc, davey.MediaType.audio)
    decryptor._theo_dave = True
    log.info("DAVE receive decryption installed")
    return True


def harden_decoder() -> None:
    """Make voice-recv survive a bad packet.

    An OpusError inside the PacketRouter thread is fatal there: the thread dies
    and the sink is cleaned up, so Theo silently stops listening. Substitute
    20 ms of silence instead.
    """
    from discord.opus import OpusError
    from discord.ext.voice_recv import opus as vr_opus

    cls = vr_opus.PacketDecoder
    if getattr(cls, "_theo_hardened", False):
        return
    original = cls._decode_packet

    def safe_decode(self, packet):
        try:
            return original(self, packet)
        except OpusError as exc:
            log.debug("dropping undecodable packet: %s", exc)
            return packet, b"\x00" * 3840  # 960 samples * 2 ch * 2 bytes

    cls._decode_packet = safe_decode
    cls._theo_hardened = True
