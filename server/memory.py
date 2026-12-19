import json
import logging
from pathlib import Path

logger = logging.getLogger("server.memory")

DATA_DIR = Path(__file__).parent / "data"
HISTORY_FILE = DATA_DIR / "history.json"


class MemoryStore:
    """Persistent short-term history for one robot."""

    def __init__(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _load_json(path: Path, default):
        if not path.exists():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("Failed to load %s: %s", path, e)
            return default

    @staticmethod
    def _save_json(path: Path, data) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def load_history(self, max_turns: int = 10) -> list[dict[str, str]]:
        hist = self._load_json(HISTORY_FILE, [])
        if max_turns <= 0 or not isinstance(hist, list):
            return []
        return hist[-(max_turns * 2) :]

    def save_history(self, history: list[dict[str, str]], max_turns: int = 10) -> None:
        trimmed = history[-(max_turns * 2) :] if max_turns > 0 else []
        self._save_json(HISTORY_FILE, trimmed)

    def clear_history(self) -> None:
        self._save_json(HISTORY_FILE, [])
