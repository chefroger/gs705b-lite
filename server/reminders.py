"""Recognize spoken timer and one-off reminder commands before the chat model."""
import re
import unicodedata
from datetime import datetime, timedelta

_NUMBER = r"[0-9零〇一二两三四五六七八九十百]+"
_PART = rf"({_NUMBER}|半)个?(小时|钟头|分钟|分|秒钟|秒)"
_CLOCK = (
    rf"(?P<day>今天|今晚|明天|后天)?(?P<period>凌晨|早上|上午|中午|下午|傍晚|晚上|夜里)?"
    rf"(?P<hour>{_NUMBER})(?:点|时|:)(?:(?P<minute>{_NUMBER})分?|(?P<half>半)|整)?"
)
_DIGITS = dict(zip("零一二三四五六七八九", range(10))) | {"〇": 0, "两": 2}
_UNITS = {"小时": 3600, "钟头": 3600, "分钟": 60, "分": 60, "秒钟": 1, "秒": 1}
_MAX_SECONDS = 7 * 86400


def spoken_number(text: str) -> int:
    if text.isascii() and text.isdigit():
        return int(text)
    total = digit = 0
    for char in text:
        if char in "十百":
            total += (digit or 1) * {"十": 10, "百": 100}[char]
            digit = 0
        elif char in _DIGITS:
            digit = _DIGITS[char]
        else:
            raise ValueError("Unsupported numeral")
    return total + digit


def _duration(text: str) -> int | None:
    text = re.sub(rf"({_NUMBER})个半小时", r"\1小时半小时", text)
    text = re.sub(rf"({_NUMBER})个?小时半$", r"\1小时半小时", text)
    if len(text) > 24:
        return None
    total, consumed = 0, 0
    for part in re.finditer(_PART, text):
        if part.start() != consumed:
            return None
        amount, unit = part.groups()
        total += _UNITS[unit] // 2 if amount == "半" else spoken_number(amount) * _UNITS[unit]
        consumed = part.end()
    if consumed != len(text) or not 1 <= total <= _MAX_SECONDS:
        return None
    return total


def _clock_time(match: re.Match, now: datetime) -> int | None:
    day, period, hour, minute, half = match.groups()[:5]
    hour = spoken_number(hour)
    minute = 30 if half else spoken_number(minute or "0")
    rollover = 0
    if period or day == "今晚":
        if hour > 12:
            return None
        if period in {"下午", "傍晚", "晚上", "夜里", "中午"} or day == "今晚":
            if hour == 12 and (period in {"晚上", "夜里"} or day == "今晚"):
                hour, rollover = 0, 1
            elif hour < 12:
                hour += 12
        else:
            hour %= 12
    if hour > 23 or minute > 59:
        return None
    shift = {"明天": 1, "后天": 2}.get(day, 0)
    for days in (range(shift, shift + 1) if day or now.tzinfo is None else range(2)):
        wall = (now + timedelta(days=days + rollover)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        candidates = []
        for fold in (0, 1):
            timestamp = int(wall.replace(fold=fold).timestamp())
            restored = datetime.fromtimestamp(timestamp, now.tzinfo)
            if restored.replace(tzinfo=None) == wall.replace(tzinfo=None) and timestamp > now.timestamp():
                candidates.append(timestamp)
        if candidates:
            return min(candidates)
        if days == 0 and wall.replace(tzinfo=None) > now.replace(tzinfo=None):
            return None
    return None


def parse_reminder(text: str, now: datetime) -> dict | str | None:
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text[:200])).strip("。.!?！？，,")
    text = re.sub(r"^(请|麻烦)?(帮我|给我|替我)", "", text)
    if match := re.fullmatch(r"(?:取消|删除)(所有|全部)?(.*?)(倒计时|计时器|定时提醒|提醒)(.*)", text):
        all_items, prefix, suffix, tail = match.groups()
        selector = (prefix or tail).strip(",，:：")
        kind = "timer" if suffix in {"倒计时", "计时器"} else "reminder"
        if all_items and selector:
            return "请指定一个名称，或者说取消所有提醒或取消所有计时器。"
        return {"action": "cancel_all" if all_items else "cancel", "kind": kind, "label": selector[:40]}
    if re.fullmatch(r"(?:查看|查询|还有|有哪些|看看)(?:现在的|所有|多少|几个)?(?:倒计时|计时器|定时提醒|提醒|提醒和计时器)", text):
        return {"action": "list"}

    if match := re.fullmatch(r"(.{1,24})后提醒我[,:]?(.*)", text):
        seconds = _duration(match[1])
        if seconds is not None:
            return {"action": "add", "kind": "reminder", "seconds": seconds, "label": match[2][:40]}
        return "请设置七天以内的提醒。"
    if match := re.fullmatch(rf"{_CLOCK}[,、]?提醒我[,:]?(?P<label>.*)", text):
        try:
            due = _clock_time(match, now)
        except (ValueError, OverflowError):
            due = None
        if due is None:
            return "这个时间已过或无法使用。你可以说明天早上七点提醒我起床。"
        return {"action": "add", "kind": "reminder", "due": due, "label": match["label"][:40]}

    if match := re.fullmatch(r"(?:设置|设定|启动|开始)?(?:一个)?(?:倒计时|计时)(?:器)?[,:]?(.*)", text):
        duration, *label = re.split(r"[,:、]", match[1], maxsplit=1)
        seconds = _duration(duration)
        if seconds is None:
            return "请告诉我时长，例如倒计时五分钟。"
        return {"action": "add", "kind": "timer", "seconds": seconds, "label": label[0][:40] if label else ""}
    if match := re.fullmatch(r"(?:设置|设定|启动|开始)(?:一个)?(.+?)的?(?:倒计时|计时器)", text):
        seconds = _duration(match[1])
        if seconds is not None:
            return {"action": "add", "kind": "timer", "seconds": seconds}
    return None


def _spoken_duration(seconds: int) -> str:
    hours, tail = divmod(max(0, seconds), 3600)
    minutes, seconds = divmod(tail, 60)
    return ("".join(f"{n}{unit}" for n, unit in ((hours, "小时"), (minutes, "分钟"), (seconds, "秒")) if n)
            or "不到一秒")


def reminder_reply(command: dict, result: dict, now: datetime) -> str:
    kind = "计时器" if command.get("kind") == "timer" else "提醒"
    status = result.get("status")
    if status == "ambiguous":
        return f"有多个{kind}，请说取消{kind}加上名称，或说取消所有{kind}。"
    if status == "missing":
        return f"我没找到这个{kind}。"
    if status == "full":
        return "机器人已保存二十项计时和提醒。请先取消一项。"
    if status != "ok":
        return "机器人没能确认这次操作，请先查询计时和提醒，再尝试一次。"
    if command["action"] == "add":
        label = f"，内容是{command['label']}" if command.get("label") else ""
        if command.get("seconds"):
            return f"已在机器人上设好{_spoken_duration(command['seconds'])}的{kind}{label}。"
        when = datetime.fromtimestamp(command["due"], now.tzinfo)
        return f"已设置{when.month}月{when.day}日{when.hour}点{when.minute:02d}分的提醒{label}。"
    if command["action"].startswith("cancel"):
        return f"已取消{result['count']}项{kind}。"
    count = result["count"]
    if not count:
        return "现在没有待响的计时器或提醒。"
    return f"现在有{count}项待响的计时器和提醒，最近一项还有{_spoken_duration(result['seconds'])}。"


def render_reminder_label(text: str) -> str:
    """Rasterize a short label so the robot can show Chinese while offline."""
    import base64

    from PIL import Image, ImageDraw
    from game_stream import _load_font

    font = _load_font(22)
    image = Image.new("1", (480, 52))
    draw = ImageDraw.Draw(image)
    rows = [text[i:i + 20] for i in range(0, len(text), 20)]
    positions = (26,) if len(rows) == 1 else (13, 39)
    for row, y in zip(rows, positions):
        draw.text((240, y), row, fill=1, font=font, anchor="mm")
    return base64.b64encode(image.tobytes()).decode("ascii")
