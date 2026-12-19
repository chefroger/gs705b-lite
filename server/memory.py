import json
import logging
import uuid
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("server.memory")

DATA_DIR = Path(__file__).parent / "data"
MEMORIES_FILE = DATA_DIR / "memories.json"
HISTORY_FILE = DATA_DIR / "history.json"


class MemoryStore:
    """
    Lightweight local long-term memory + persistent short-term history store.
    Stored as human-readable JSON under server/data/.
    """

    def __init__(self, max_facts: int = 200):
        self.max_facts = max_facts
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.facts: list[dict[str, str]] = self._load_json(MEMORIES_FILE, [])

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

    def add_fact(self, fact: str) -> bool:
        fact = fact.strip()
        if not fact or len(fact) < 2:
            return False
        # Deduplicate exact or substring duplicates
        for item in self.facts:
            existing = item.get("fact", "").strip()
            if existing == fact or fact in existing:
                return False
            if existing and existing in fact:
                # Replace shorter fact with more detailed one
                item["fact"] = fact
                item["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                self._save_json(MEMORIES_FILE, self.facts)
                logger.info("Memory updated: %s", fact)
                return True

        self.facts.append(
            {
                "id": uuid.uuid4().hex[:8],
                "fact": fact,
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            }
        )
        if len(self.facts) > self.max_facts:
            self.facts = self.facts[-self.max_facts :]
        self._save_json(MEMORIES_FILE, self.facts)
        logger.info("Memory saved: %s", fact)
        return True

    def forget_fact(self, keyword: str) -> int:
        kw = keyword.strip().lower()
        if not kw:
            return 0
        before = len(self.facts)
        self.facts = [f for f in self.facts if kw not in f.get("fact", "").lower()]
        removed = before - len(self.facts)
        if removed > 0:
            self._save_json(MEMORIES_FILE, self.facts)
            logger.info("Memory forgot %d item(s) matching %r", removed, keyword)
        return removed

    def list_facts(self) -> list[str]:
        return [f.get("fact", "") for f in self.facts if f.get("fact")]

    def format_for_prompt(self) -> str:
        facts = self.list_facts()
        if not facts:
            return ""
        lines = "\n".join(f"- {f}" for f in facts[-60:])
        return f"\n\n【关于用户的长期记忆（回答时请自然参考，不必刻意复述）】\n{lines}"

    def load_history(self, max_turns: int = 10) -> list[dict[str, str]]:
        hist = self._load_json(HISTORY_FILE, [])
        if not isinstance(hist, list):
            return []
        return hist[-(max_turns * 2) :]

    def save_history(self, history: list[dict[str, str]], max_turns: int = 10) -> None:
        trimmed = history[-(max_turns * 2) :]
        self._save_json(HISTORY_FILE, trimmed)

    def clear_history(self) -> None:
        self._save_json(HISTORY_FILE, [])
