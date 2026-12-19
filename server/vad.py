from collections import deque
from typing import Optional
from audio_utils import pcm16_rms


class EnergyVAD:
    """
    Lightweight streaming Voice Activity Detector for 16kHz 16-bit mono PCM.
    Uses adaptive noise floor + energy threshold + pre-roll ring buffer.
    """

    def __init__(
        self,
        sample_rate: int = 16000,
        energy_threshold: int = 450,
        silence_ms: int = 900,
        min_speech_ms: int = 300,
        max_speech_ms: int = 15000,
        preroll_chunks: int = 6,
    ):
        self.sample_rate = sample_rate
        self.energy_threshold = float(energy_threshold)
        self.silence_ms = silence_ms
        self.min_speech_ms = min_speech_ms
        self.max_speech_ms = max_speech_ms

        self._preroll: deque[bytes] = deque(maxlen=preroll_chunks)
        self._buffer = bytearray()
        self._in_speech = False
        self._speech_ms = 0.0
        self._silence_ms = 0.0
        self._noise_floor = float(energy_threshold) * 0.5

    def reset(self) -> None:
        self._preroll.clear()
        self._buffer.clear()
        self._in_speech = False
        self._speech_ms = 0.0
        self._silence_ms = 0.0

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    def feed(self, pcm_chunk: bytes) -> tuple[float, Optional[bytes]]:
        """
        Feed a 16-bit mono PCM chunk.
        Returns (rms, utterance_pcm_or_None).
        When an utterance ends, returns the complete PCM bytes and resets.
        """
        if not pcm_chunk:
            return 0.0, None

        rms = pcm16_rms(pcm_chunk)
        chunk_ms = (len(pcm_chunk) / 2.0) / self.sample_rate * 1000.0

        # Slowly track ambient noise floor when not speaking
        if not self._in_speech:
            self._noise_floor = 0.95 * self._noise_floor + 0.05 * rms

        threshold = max(self.energy_threshold, self._noise_floor * 2.2)
        is_voice = rms >= threshold

        if not self._in_speech:
            self._preroll.append(pcm_chunk)
            if is_voice:
                self._in_speech = True
                self._speech_ms = chunk_ms
                self._silence_ms = 0.0
                self._buffer.clear()
                for pre in self._preroll:
                    self._buffer.extend(pre)
                self._preroll.clear()
            return rms, None

        # Currently inside speech
        self._buffer.extend(pcm_chunk)
        if is_voice:
            self._speech_ms += chunk_ms
            self._silence_ms = 0.0
        else:
            self._silence_ms += chunk_ms

        total_ms = (len(self._buffer) / 2.0) / self.sample_rate * 1000.0
        if self._silence_ms >= self.silence_ms or total_ms >= self.max_speech_ms:
            utterance = bytes(self._buffer)
            had_enough = self._speech_ms >= self.min_speech_ms
            self.reset()
            if had_enough:
                return rms, utterance
            return rms, None

        return rms, None
