import html
import logging
import re
from typing import Optional

import httpx

logger = logging.getLogger("server.web_search")

_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")
_BING_ITEM_RE = re.compile(
    r'<li class="b_algo"[^>]*>.*?<h2>\s*<a[^>]*>(.*?)</a>\s*</h2>.*?<p[^>]*>(.*?)</p>',
    re.S,
)
_DDG_ITEM_RE = re.compile(
    r'class="result__a"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>',
    re.S,
)


def _clean_html(s: str) -> str:
    s = _TAG_RE.sub("", s)
    s = html.unescape(s)
    return _SPACE_RE.sub(" ", s).strip()


async def web_search(query: str, max_results: int = 5, proxy: Optional[str] = None) -> str:
    """
    Lightweight zero-key web search (cn.bing.com primary, DuckDuckGo HTML fallback).
    Returns concise text snippets suitable for LLM tool response.
    """
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }

    # 1) Try cn.bing.com (fast and works directly in mainland China)
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            resp = await client.get(
                "https://cn.bing.com/search",
                params={"q": query, "count": str(max_results + 2)},
                headers=headers,
            )
            if resp.status_code == 200:
                matches = _BING_ITEM_RE.findall(resp.text)
                results = []
                for title, snippet in matches[:max_results]:
                    t = _clean_html(title)
                    sn = _clean_html(snippet)
                    if t or sn:
                        results.append(f"- {t}: {sn}")
                if results:
                    logger.info("Bing search '%s' -> %d results", query, len(results))
                    return "\n".join(results)
    except Exception as e:
        logger.warning("Bing search failed: %s", e)

    # 2) Fallback: DuckDuckGo HTML
    try:
        async with httpx.AsyncClient(
            timeout=10.0, follow_redirects=True, proxy=proxy or None
        ) as client:
            resp = await client.post(
                "https://html.duckduckgo.com/html/",
                data={"q": query},
                headers=headers,
            )
            if resp.status_code == 200:
                matches = _DDG_ITEM_RE.findall(resp.text)
                results = []
                for title, snippet in matches[:max_results]:
                    t = _clean_html(title)
                    sn = _clean_html(snippet)
                    if t or sn:
                        results.append(f"- {t}: {sn}")
                if results:
                    logger.info("DDG search '%s' -> %d results", query, len(results))
                    return "\n".join(results)
    except Exception as e:
        logger.warning("DDG search failed: %s", e)

    return "未搜索到相关结果。"


async def get_weather(city: str) -> str:
    """Fetch live weather for a city using wttr.in JSON API (zero-key)."""
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            resp = await client.get(
                f"https://wttr.in/{city}",
                params={"format": "j1", "lang": "zh"},
                headers={"User-Agent": "curl/8.0"},
            )
            if resp.status_code == 200:
                data = resp.json()
                cur = data["current_condition"][0]
                desc = (
                    cur.get("lang_zh", [{}])[0].get("value")
                    or cur.get("weatherDesc", [{}])[0].get("value", "")
                )
                temp = cur.get("temp_C", "?")
                feels = cur.get("FeelsLikeC", "?")
                hum = cur.get("humidity", "?")
                wind = cur.get("windspeedKmph", "?")
                today = data.get("weather", [{}])[0]
                tmin = today.get("mintempC", "?")
                tmax = today.get("maxtempC", "?")
                return (
                    f"{city}当前天气：{desc}，实时气温 {temp}°C（体感 {feels}°C），"
                    f"今日气温 {tmin}°C~{tmax}°C，湿度 {hum}%，风速 {wind} km/h。"
                )
    except Exception as e:
        logger.warning("wttr.in failed for %s: %s", city, e)
    return await web_search(f"{city} 今天天气 实时温度")
