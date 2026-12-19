"""Framing and recognition rules for short, idle-only wake candidates."""
import re

WAKE_MAGIC = b"WAK1"
MAX_WAKE_PCM = 2 * 32000


def valid_wake_packet(packet: bytes) -> bool:
    size = len(packet) - len(WAKE_MAGIC)
    return packet.startswith(WAKE_MAGIC) and 3200 <= size <= MAX_WAKE_PCM and size % 2 == 0


def matches_wake_phrase(transcript: str) -> bool:
    compact = re.sub(r"[\s，,。.!！?？、]", "", transcript)
    return compact in {
        "你好智伴", "你好智班", "你好智办", "你好智半", "你好智版", "你好智拌",
        "你好主吧",  # SenseVoice transcription observed with the synthetic wake sample.
        "你好小智", "你好小志",
    }
