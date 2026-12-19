from abc import ABC, abstractmethod
from typing import Awaitable, Callable

# Callback signatures for sending events/audio back to the robot client
SendStateFn = Callable[[str, str], Awaitable[None]]  # (state, subtitle_text)
LocalCommandFn = Callable[[str], Awaitable[str | None]]
SendAudioFn = Callable[[bytes], Awaitable[None]]     # raw 16kHz 16-bit mono PCM


class VoiceBackend(ABC):
    """Interface for the voice conversation backend."""

    @abstractmethod
    async def handle_utterance(
        self,
        pcm_16k_mono: bytes,
        send_state: SendStateFn,
        send_audio: SendAudioFn,
        local_command: LocalCommandFn | None = None,
    ) -> None:
        """Process one user utterance and stream response audio back to the robot."""

    def reset_history(self) -> None:
        """Optional hook to clear conversation memory."""
        return None
