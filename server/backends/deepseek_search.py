"""Check the source annotations returned by DeepSeek before reading a search answer."""
import re
from urllib.parse import urlsplit

_SEARCH_REQUEST = re.compile(
    r"新闻|资讯|头条|时事|热点|联网|搜索|搜一下|搜一搜|查(?:一下|一查|找|询|资料)|核实|求证|"
    r"(?:今天|今日|刚刚|最新|当前|实时).{0,12}(?:消息|进展|动态|数据|价格|股价|汇率|比分|天气|发布)"
)
_URL = re.compile(r"https?://[^\s，。；]+", re.IGNORECASE)
_SENTENCE = re.compile(r"[^\n。！？；]+[。！？；]?")
_LIST_PREFIX = re.compile(r"^\s*(?:(?:[-*•]|\d+[.、)])\s*)?")
_COUNTRY_SUFFIX = {"ac", "co", "com", "edu", "gov", "net", "org", "or", "ne"}
_UNCONFIRMED = "我暂时没找到两处能相互印证的来源，先不把这条信息当作已确认。"


def lookup_tools(text: str) -> list[dict[str, str]]:
    reads_url = bool(_URL.search(text))
    if not reads_url and not _SEARCH_REQUEST.search(text):
        return []
    tools = [{"type": "deepseek_web_search"}]
    if reads_url:
        tools.append({"type": "deepseek_read_url"})
    return tools


def _url_and_publisher(raw: str) -> tuple[str, str] | None:
    if not isinstance(raw, str) or len(raw) > 4096:
        return None
    try:
        url = urlsplit(raw)
        host = (url.hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    labels = host.split(".")
    if url.scheme not in {"http", "https"} or len(labels) < 2 or url.username:
        return None
    depth = 3 if len(labels[-1]) == 2 and labels[-2] in _COUNTRY_SUFFIX else 2
    return url._replace(fragment="").geturl(), ".".join(labels[-depth:])


def _fingerprint(value: str, minimum: int) -> str:
    if not isinstance(value, str):
        return ""
    clean = re.sub(r"[^\w]", "", value.casefold())[:180]
    return clean if len(clean) >= minimum else ""


def verified_summary(message: dict) -> tuple[str, int]:
    text = message.get("content")
    if not isinstance(text, str) or not text.strip() or len(text) > 2000:
        return _UNCONFIRMED, 0
    sources = {}
    search_completed = False
    for step in message.get("server_tool_calls") or []:
        for call in step.get("calls") or []:
            if call.get("status") != "completed":
                continue
            search_completed |= call.get("kind") in {"search", "deep_search"}
            for source in [*(call.get("sources") or []), call.get("page") or {}]:
                identity = _url_and_publisher(source.get("url", ""))
                if identity:
                    url, publisher = identity
                    sources[url] = (
                        publisher,
                        _fingerprint(source.get("site_name", ""), 2),
                        _fingerprint(source.get("title", ""), 10),
                        _fingerprint(source.get("snippet", ""), 25),
                    )
    if not search_completed:
        return _UNCONFIRMED, 0

    citations = []
    for annotation in message.get("annotations") or []:
        if annotation.get("type") != "url_citation":
            continue
        cite = annotation.get("url_citation") or {}
        identity = _url_and_publisher(cite.get("url", ""))
        start, end = cite.get("start_index"), cite.get("end_index")
        if identity and type(start) is int and type(end) is int and 0 <= start < end <= len(text):
            if source := sources.get(identity[0]):
                citations.append((start, end, source))

    spoken = []
    omitted = False
    for match in _SENTENCE.finditer(text):
        raw = match.group()
        prefix = _LIST_PREFIX.match(raw).end()
        fact = raw[prefix:].strip()
        if not fact or not fact.rstrip("。！？；"):
            continue
        start = match.start() + prefix
        end = start + len(fact.rstrip("。！？；"))
        candidates = [
            source for left, right, source in citations if left <= start and end <= right
        ]
        independent = any(
            not any(a and a == b for a, b in zip(first, other))
            for index, first in enumerate(candidates)
            for other in candidates[index + 1 :]
        )
        if independent:
            spoken.append(fact if fact[-1] in "。！？；" else fact + "。")
        else:
            omitted = True

    if not spoken:
        return _UNCONFIRMED, 0
    summary = "".join(spoken[:3])
    if omitted:
        summary += "其余信息暂时无法交叉确认。"
    return summary, min(3, len(spoken))
