"""Review dates persisted with the existing vocabulary progress file."""
from datetime import date, timedelta

REVIEW_DELAYS = (1, 3, 7)


def due_words(words: list[dict], schedule: dict, today: date) -> list[dict]:
    day = today.isoformat()
    return [word for word in words if schedule.get(word["w"], {}).get("due", "") <= day]


def next_review(today: date, previous: dict | None, *, correct: bool) -> dict | None:
    if not correct:
        return {"due": (today + timedelta(days=1)).isoformat(), "level": 0}
    if previous and previous.get("due", "") > today.isoformat():
        return previous
    level = previous.get("level", 0) if previous else 0
    if level >= len(REVIEW_DELAYS):
        return None
    return {"due": (today + timedelta(days=REVIEW_DELAYS[level])).isoformat(), "level": level + 1}
