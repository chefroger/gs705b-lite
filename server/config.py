import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")


@dataclass
class Config:
    cloud_lite: bool = os.getenv("GS705B_CLOUD_LITE") == "1"
    cloud_vocab: bool = os.getenv("GS705B_CLOUD_VOCAB") == "1"
    backend: str = os.getenv("BACKEND", "deepseek").strip().lower()
    host: str = os.getenv("HOST", "0.0.0.0")
    port: int = int(os.getenv("PORT", "8765"))

    # DeepSeek
    deepseek_api_key: str = os.getenv("DEEPSEEK_API_KEY", "").strip()
    deepseek_base_url: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
    deepseek_model: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip()

    # ASR provider: local (sherpa-onnx SenseVoiceSmall INT8) | siliconflow
    asr_provider: str = os.getenv("ASR_PROVIDER", "local").strip().lower()
    local_asr_threads: int = int(os.getenv("LOCAL_ASR_THREADS", "4"))

    # SiliconFlow ASR (fallback when ASR_PROVIDER=siliconflow)
    siliconflow_api_key: str = os.getenv("SILICONFLOW_API_KEY", "").strip()
    siliconflow_asr_url: str = os.getenv(
        "SILICONFLOW_ASR_URL", "https://api.siliconflow.cn/v1/audio/transcriptions"
    ).strip()
    siliconflow_asr_model: str = os.getenv(
        "SILICONFLOW_ASR_MODEL", "FunAudioLLM/SenseVoiceSmall"
    ).strip()

    # Edge-TTS
    tts_voice: str = os.getenv("TTS_VOICE", "zh-CN-YunxiNeural").strip()
    tts_rate: str = os.getenv("TTS_RATE", "+5%").strip()

    # OpenAI Realtime
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "").strip()
    openai_realtime_model: str = os.getenv("OPENAI_REALTIME_MODEL", "gpt-realtime-mini").strip()
    openai_realtime_voice: str = os.getenv("OPENAI_REALTIME_VOICE", "alloy").strip()

    # Proxy
    https_proxy: str = os.getenv("HTTPS_PROXY", "").strip()

    # Persona & VAD
    system_prompt: str = os.getenv(
        "SYSTEM_PROMPT",
        "你是一台放在桌面上的智能语音助手，面对的是成年用户。请用自然、聪明、直奔主题的中文口语回答，"
        "信息密度高、不废话、不幼稚。每次回答尽量控制在 2 到 5 句以内以适合语音收听，除非用户明确要求详细展开。"
        "不要使用 Markdown 格式符号、星号或列表编号，直接输出适合朗读的纯文本。",
    )
    max_history_turns: int = int(os.getenv("MAX_HISTORY_TURNS", "10"))
    vad_energy_threshold: int = int(os.getenv("VAD_ENERGY_THRESHOLD", "450"))
    vad_silence_ms: int = int(os.getenv("VAD_SILENCE_MS", "900"))
    vad_min_speech_ms: int = int(os.getenv("VAD_MIN_SPEECH_MS", "300"))
