"""Saved robot location and timezone, selected by an explicit voice command."""
import asyncio
import json
import logging
import math
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

logger = logging.getLogger("gs705b.location")

# Common Chinese cities -> uppercase ASCII label for the robot's bitmap screen
CN_CITY_MAP: dict[str, str] = {
    "北京": "BEIJING",
    "上海": "SHANGHAI",
    "天津": "TIANJIN",
    "重庆": "CHONGQING",
    "深圳": "SHENZHEN",
    "广州": "GUANGZHOU",
    "杭州": "HANGZHOU",
    "南京": "NANJING",
    "武汉": "WUHAN",
    "成都": "CHENGDU",
    "西安": "XIAN",
    "苏州": "SUZHOU",
    "青岛": "QINGDAO",
    "大连": "DALIAN",
    "厦门": "XIAMEN",
    "长沙": "CHANGSHA",
    "郑州": "ZHENGZHOU",
    "济南": "JINAN",
    "哈尔滨": "HARBIN",
    "沈阳": "SHENYANG",
    "昆明": "KUNMING",
    "合肥": "HEFEI",
    "福州": "FUZHOU",
    "宁波": "NINGBO",
    "无锡": "WUXI",
    "东莞": "DONGGUAN",
    "佛山": "FOSHAN",
    "珠海": "ZHUHAI",
    "海口": "HAIKOU",
    "三亚": "SANYA",
    "香港": "HONG KONG",
    "澳门": "MACAU",
    "台北": "TAIPEI",
    "石家庄": "SHIJIAZHUANG",
    "太原": "TAIYUAN",
    "呼和浩特": "HOHHOT",
    "长春": "CHANGCHUN",
    "南昌": "NANCHANG",
    "南宁": "NANNING",
    "贵阳": "GUIYANG",
    "拉萨": "LHASA",
    "兰州": "LANZHOU",
    "西宁": "XINING",
    "银川": "YINCHUAN",
    "乌鲁木齐": "URUMQI",
    "温州": "WENZHOU",
    "泉州": "QUANZHOU",
    "常州": "CHANGZHOU",
    "南通": "NANTONG",
    "徐州": "XUZHOU",
    "烟台": "YANTAI",
    "潍坊": "WEIFANG",
    "唐山": "TANGSHAN",
    "保定": "BAODING",
    "洛阳": "LUOYANG",
    "嘉兴": "JIAXING",
    "绍兴": "SHAOXING",
    "金华": "JINHUA",
    "惠州": "HUIZHOU",
    "中山": "ZHONGSHAN",
    "江门": "JIANGMEN",
    "汕头": "SHANTOU",
    "桂林": "GUILIN",
    "威海": "WEIHAI",
}

CN_CITY_MAP.update({
    "伦敦": "LONDON", "巴黎": "PARIS", "东京": "TOKYO", "大阪": "OSAKA",
    "纽约": "NEW YORK CITY", "洛杉矶": "LOS ANGELES", "旧金山": "SAN FRANCISCO",
    "多伦多": "TORONTO", "温哥华": "VANCOUVER", "新加坡": "SINGAPORE",
    "悉尼": "SYDNEY", "墨尔本": "MELBOURNE", "首尔": "SEOUL", "柏林": "BERLIN",
    "波特兰": "PORTLAND", "斯普林菲尔德": "SPRINGFIELD",
})
_COUNTRY_CODES = {
    "中国": "CN", "英国": "GB", "美国": "US", "加拿大": "CA", "法国": "FR",
    "德国": "DE", "澳大利亚": "AU", "日本": "JP", "韩国": "KR", "新加坡": "SG",
}
_REGIONS = {"俄勒冈": "Oregon", "缅因": "Maine", "马萨诸塞": "Massachusetts",
            "伊利诺伊": "Illinois", "密苏里": "Missouri", "加利福尼亚": "California"}
_LOCATION_CHANGE = re.compile(
    r"^(?:请|帮我|请帮我)?(?:把|将)?(?:我的|本机|机器人)?(?:天气)?(?:位置|城市)"
    r"(?:设置|设定|设|修改|更改|改|切换|换)(?:为|成|到|在|回)?\s*[,，:：]?\s*(.*)$"
)
_MOVED = re.compile(r"^我(?:现在在|搬到了|搬到)\s*[,，:：]?\s*(.+?)了?$")
_CLOCK = re.compile(
    r"^(?:现在|当地|本地|今天|当前)?(?:几点(?:了)?|什么时间|几点钟|时间|报时|"
    r"几月几(?:号|日)|几(?:号|日)|星期几|周几|什么日期|日期)(?:啊|呢|了|吗)?$"
)
_WEATHER = re.compile(
    r"^(?:现在|当地|本地|今天|今日|当前|这儿|这里)?(?:的)?"
    r"(?:天气|气温|温度)(?:怎么样|如何|是多少|多少度|好不好|怎样|啊|呢|吗)?$"
)
_INTRO = re.compile(r"^(?:请)?(?:(?:帮我|给我)?(?:播报|报告|查|说|告诉我)(?:一下)?)")
_CITY_TEXT = re.compile(r"[\u3400-\u9fffA-Za-zÀ-ÖØ-öø-ÿ0-9 .,'’\-，]+")


@dataclass(frozen=True)
class Location:
    name: str
    label: str
    query: str
    timezone: str

    def __post_init__(self):
        ZoneInfo(self.timezone)
        if not self.label.isascii() or len(self.label) > 17 or len(self.query) > 160:
            raise ValueError("Invalid location")


def local_intent(text: str) -> tuple[str, str] | None:
    phrase = text.strip().rstrip("。？！?!，, .")
    match = _LOCATION_CHANGE.fullmatch(phrase) or _MOVED.fullmatch(phrase)
    if match:
        return "set", match.group(1).strip()
    phrase = _INTRO.sub("", phrase, count=1).strip()
    pair = re.split("[和与、]", phrase)
    if len(pair) == 2 and (
        (_CLOCK.fullmatch(pair[0]) and _WEATHER.fullmatch(pair[1]))
        or (_WEATHER.fullmatch(pair[0]) and _CLOCK.fullmatch(pair[1]))
    ):
        return "both", ""
    if _CLOCK.fullmatch(phrase):
        return "clock", ""
    if _WEATHER.fullmatch(phrase):
        return "weather", ""
    return None


class CityNotFound(ValueError):
    pass


class AmbiguousCity(ValueError):
    pass


def _population(row: dict) -> int:
    return row.get("population") or 0


def _pick_city(rows: list[dict], query: str) -> dict:
    cities = [row for row in rows if str(row.get("feature_code", "")).startswith("P")
              and row.get("timezone") and row.get("name")]
    if not cities:
        raise CityNotFound
    exact = [row for row in cities if row["name"].casefold() == query.casefold()]
    candidates = sorted(exact or cities, key=_population, reverse=True)
    top = candidates[0]
    for other in candidates[1:]:
        distance = math.hypot(top["latitude"] - other["latitude"], top["longitude"] - other["longitude"])
        if distance >= 0.25 and (
            _population(top) < 4 * max(_population(other), 1)
            or not exact and _population(top) < 100000
            or not _population(top)
        ):
            raise AmbiguousCity
    return top


async def resolve_city(spoken: str) -> Location:
    if not 2 <= len(spoken) <= 80 or not _CITY_TEXT.fullmatch(spoken):
        raise CityNotFound
    city, comma, region = spoken.replace("，", ",").partition(",")
    city, region = city.strip(), region.strip()
    if not comma and "的" in city:
        region, city = city.split("的", 1)
    if len(city) < 2:
        raise CityNotFound
    latin_city = CN_CITY_MAP.get(city.rstrip("市"), city).title()
    params = {"name": latin_city, "count": 10, "language": "en", "format": "json"}
    if code := _COUNTRY_CODES.get(region):
        params["countryCode"] = code
    elif region:
        params["name"] += ", " + _REGIONS.get(region.rstrip("州"), region)
    async with httpx.AsyncClient(timeout=8) as client:
        response = await client.get("https://geocoding-api.open-meteo.com/v1/search", params=params)
        response.raise_for_status()
    row = _pick_city(response.json().get("results", []), latin_city)
    label = row["name"].encode("ascii", "ignore").decode().upper()[:17] or "LOCAL"
    name = city if not city.isascii() else row["name"]
    return Location(name, label, f"{row['latitude']:.4f},{row['longitude']:.4f}", row["timezone"])


class LocationStore:
    def __init__(self, path: Path):
        self.path = path
        city = os.getenv("WEATHER_CITY", "").strip()
        label = CN_CITY_MAP.get(city.rstrip("市"), city.upper())
        fallback_name = next((name for name, ascii_name in CN_CITY_MAP.items() if ascii_name == label), city)
        zone = os.getenv("WEATHER_TIMEZONE", "Asia/Shanghai").strip()
        try:
            self.current = Location(fallback_name, label[:17] if label.isascii() else "LOCAL", city, zone)
        except (ValueError, ZoneInfoNotFoundError):
            logger.warning("Invalid default weather location or timezone")
            self.current = Location("", "", "", "Asia/Shanghai")
        self._lock = asyncio.Lock()
        try:
            self.current = Location(**json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, ZoneInfoNotFoundError):
            logger.warning("Saved robot location is unreadable; using configured default")

    async def update(self, spoken: str) -> Location:
        async with self._lock:
            location = await resolve_city(spoken)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(asdict(location), ensure_ascii=False) + "\n", encoding="utf-8")
            temp.chmod(0o600)
            temp.replace(self.path)
            self.current = location
            return location
