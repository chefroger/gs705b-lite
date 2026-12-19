"""Short, deterministic conversation commands that do not call the chat model."""
import json
import re
from datetime import datetime
from pathlib import Path

from memory import MemoryStore
from reminders import spoken_number

_BRIEF = re.compile(r"(?:早上好|早安|今日简报|今天的简报|播报(?:一下)?今日简报|给我(?:一份)?今日简报)")
_REVIEW = re.compile(r"(?:开始)?(?:复习(?:一下)?(?:昨天的错词|昨天(?:背|答)错的(?:单)?词|今天的错词|今天到期的错词|到期错词|错词|错题|错单词|背错的单词|单词)|开始错词复习)")
_NOTE_ADD = re.compile(r"(?:帮我记一下|记一下|记个便签|新建便签|添加便签)[,，:：、\s]*(.*)")
_NOTE_LIST = re.compile(r"我记了什么|读一下便签|读便签|查看(?:我的)?便签|最近的便签|有什么便签")
_NOTE_ID = r"(?:第)?([0-9零〇一二两三四五六七八九十百]+)(?:条|个)便签"
_NOTE_READ = re.compile(rf"(?:读(?:一下)?|查看){_NOTE_ID}")
_NOTE_DELETE = re.compile(rf"(?:删除|删掉){_NOTE_ID}")


def voice_intent(text: str) -> tuple[str, str] | None:
    text = text.strip().rstrip("。！？!?.")
    if _BRIEF.fullmatch(text):
        return "brief", ""
    if _REVIEW.fullmatch(text):
        return "review", ""
    if match := _NOTE_ADD.fullmatch(text):
        return "note_add", match[1].strip()
    if _NOTE_LIST.fullmatch(text):
        return "note_list", ""
    if match := _NOTE_READ.fullmatch(text):
        return "note_read", match[1]
    if match := _NOTE_DELETE.fullmatch(text):
        return "note_delete", match[1]
    return None


class Notes:
    def __init__(self, path: Path):
        self.path = path

    def reply(self, action: str, value: str, now: datetime) -> str:
        try:
            store = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            store = {"next_id": 1, "notes": []}
        notes = store["notes"]
        if action == "note_add":
            if not value:
                return "请说记一下，再接上要保存的内容。"
            if len(value) > 80:
                return "每条便签最多八十个字。请把内容说短一点。"
            if len(notes) >= 30:
                return "已保存三十条便签。请先删除一条。"
            note_id = store["next_id"]
            store["next_id"] = note_id + 1
            notes.append({"id": note_id, "text": value, "date": now.date().isoformat()})
            MemoryStore._save_json(self.path, store)
            return f"已保存第{note_id}条便签。"
        if action in {"note_read", "note_delete"}:
            index = spoken_number(value)
            match = next((n for n in notes if n["id"] == index), None)
            if match is None:
                return f"没有第{index}条便签。"
            if action == "note_read":
                return f"第{index}条便签，{match['text']}。"
            notes.remove(match)
            MemoryStore._save_json(self.path, store)
            return f"已删除第{index}条便签。"
        if not notes:
            return "现在没有便签。"
        return f"一共有{len(notes)}条便签。最近的便签是，" + "。".join(
            f"第{n['id']}条，{n['text'][:22]}" + ("，还有后续" if len(n["text"]) > 22 else "")
            for n in reversed(notes[-3:])
        ) + "。"
