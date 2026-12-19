from config import Config
from .base import VoiceBackend
from .deepseek_backend import DeepSeekVoiceBackend


def create_backend(cfg: Config) -> VoiceBackend:
    if cfg.backend == "deepseek":
        return DeepSeekVoiceBackend(cfg)
    raise ValueError(f"Unsupported cloud BACKEND={cfg.backend!r}")
