from config import Config
from dashboard import DashboardProvider
from .base import VoiceBackend
from .deepseek_backend import DeepSeekVoiceBackend


def create_backend(cfg: Config, dashboard: DashboardProvider) -> VoiceBackend:
    if cfg.backend == "deepseek":
        return DeepSeekVoiceBackend(cfg, dashboard)
    raise ValueError(f"Unsupported cloud BACKEND={cfg.backend!r}")
