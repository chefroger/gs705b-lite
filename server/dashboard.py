import asyncio
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from memory import DATA_DIR, MEMORIES_FILE, MemoryStore

logger = logging.getLogger("gs705b.dashboard")

WEEKDAYS_EN = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
EXTRA_USAGE_FILE = DATA_DIR / "extra_usage.json"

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

_LOC_RE = re.compile(
    r"(?:住在|居住在|所在(?:城市|位置|地)(?:是|为)?|位于|在)([\u4e00-\u9fa5A-Za-z]{2,12}?)(?:市|区|县|省|[，。,\s]|$)"
)

_IS_LINUX = platform.system() == "Linux"
_PREV_PROC_CPU: tuple[int, int] | None = None


def extract_city_from_memory(memory: MemoryStore) -> tuple[str, str]:
    """Extract (query_city, ascii_label) from env WEATHER_CITY or user long-term memory."""
    env_city = os.getenv("WEATHER_CITY", "").strip()
    if env_city:
        ascii_label = CN_CITY_MAP.get(env_city.rstrip("市"), env_city.upper())
        return env_city, ascii_label

    facts_raw = memory._load_json(MEMORIES_FILE, [])
    facts = [str(item.get("fact", "")) for item in reversed(facts_raw) if item.get("fact")]

    for fact in facts:
        for cn_name, en_name in CN_CITY_MAP.items():
            if cn_name in fact:
                return cn_name, en_name

    for fact in facts:
        m = _LOC_RE.search(fact)
        if m:
            candidate = m.group(1).strip()
            if candidate and candidate not in ("家里", "公司", "中国", "国内", "国外", "本地"):
                en = CN_CITY_MAP.get(candidate, candidate.upper() if candidate.isascii() else "")
                return candidate, en

    return "", ""


def _read_cpu_percent_sync() -> int:
    global _PREV_PROC_CPU
    if _IS_LINUX:
        try:
            with open("/proc/stat", "r", encoding="utf-8") as f:
                parts = f.readline().split()[1:]
            vals = [int(x) for x in parts[:8]]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            total = sum(vals)
            prev = _PREV_PROC_CPU
            _PREV_PROC_CPU = (total, idle)
            if prev is None:
                return 0
            dt = total - prev[0]
            di = idle - prev[1]
            if dt <= 0:
                return 0
            return max(0, min(100, int(round((dt - di) * 100.0 / dt))))
        except Exception:
            return 0

    try:
        cores = os.cpu_count() or 1
        out = subprocess.check_output(["ps", "-A", "-o", "%cpu"], text=True, timeout=2.0)
        total = 0.0
        for line in out.splitlines()[1:]:
            s = line.strip()
            if not s:
                continue
            try:
                total += float(s)
            except ValueError:
                pass
        return max(0, min(100, int(round(total / cores))))
    except Exception:
        return 0


def _read_mem_percent_sync() -> int:
    if _IS_LINUX:
        try:
            info: dict[str, int] = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2:
                        info[parts[0].rstrip(":")] = int(parts[1])
            total = info.get("MemTotal", 0)
            avail = info.get("MemAvailable", info.get("MemFree", 0))
            if total <= 0:
                return 0
            return max(0, min(100, int(round((total - avail) * 100.0 / total))))
        except Exception:
            return 0

    try:
        total_bytes = int(
            subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=2.0).strip()
        )
        vm_out = subprocess.check_output(["vm_stat"], text=True, timeout=2.0)
        page_size = 4096
        m_ps = re.search(r"page size of (\d+) bytes", vm_out)
        if m_ps:
            page_size = int(m_ps.group(1))

        def _pages(label: str) -> int:
            m = re.search(rf"{re.escape(label)}:\s+(\d+)\.", vm_out)
            return int(m.group(1)) if m else 0

        used_pages = (
            _pages("Pages active")
            + _pages("Pages wired down")
            + _pages("Pages occupied by compressor")
        )
        return max(0, min(100, int(round(used_pages * page_size * 100.0 / total_bytes))))
    except Exception:
        return 0


def _read_disk_percent_sync() -> int:
    try:
        disk_path = os.getenv("DASHBOARD_DISK_PATH", "/").strip() or "/"
        usage = shutil.disk_usage(disk_path)
        if usage.total <= 0:
            return 0
        return max(0, min(100, int(round(usage.used * 100.0 / usage.total))))
    except Exception:
        return 0


def _classify_weather(desc: str, code: str) -> tuple[str, str]:
    d = desc.lower()
    if any(k in d for k in ("thunder", "storm")):
        return "STORM", "storm"
    if any(k in d for k in ("snow", "sleet", "blizzard", "ice")):
        return "SNOW", "snow"
    if any(k in d for k in ("rain", "drizzle", "shower")):
        return "RAIN", "rain"
    if any(k in d for k in ("fog", "mist", "haze", "smoke")):
        return "FOG", "fog"
    if any(k in d for k in ("partly", "scattered")):
        return "PARTLY CLOUDY", "partly"
    if any(k in d for k in ("cloud", "overcast")):
        return "CLOUDY", "cloud"
    if any(k in d for k in ("sun", "clear")):
        return "CLEAR", "sun"
    if code in ("113",):
        return "CLEAR", "sun"
    if code in ("116",):
        return "PARTLY CLOUDY", "partly"
    if code in ("119", "122"):
        return "CLOUDY", "cloud"
    return (desc.upper()[:14] or "CLEAR"), "partly"


def _load_extra_usage() -> list[str]:
    """
    Optional external usage snippets written by host scripts (e.g. agy usage / CodexBar)
    into server/data/extra_usage.json as {"items": ["AGY 85%", "CODEX 70%"]}.
    """
    try:
        if not EXTRA_USAGE_FILE.exists():
            return []
        data = json.loads(EXTRA_USAGE_FILE.read_text(encoding="utf-8"))
        items = data.get("items", []) if isinstance(data, dict) else []
        return [str(x).strip().upper() for x in items if str(x).strip()][:3]
    except Exception:
        return []


class DashboardProvider:
    """Provides live server clock, CPU/MEM/DISK stats, memory-driven weather, and AI usage."""

    def __init__(
        self,
        memory: MemoryStore,
        weather_ttl: float = 900.0,
        usage_ttl: float = 600.0,
        include_usage: bool = True,
    ):
        self.memory = memory
        self.weather_ttl = weather_ttl
        self.usage_ttl = usage_ttl
        self.include_usage = include_usage
        self._cached_city = ""
        self._cached_weather: dict[str, str] = {
            "city": "",
            "temp": "--",
            "range": "",
            "cond": "SAY YOUR CITY",
            "icon": "unknown",
        }
        self._weather_ts = 0.0
        self._fetching_weather = False

        self._cached_usage = ""
        self._usage_ts = 0.0
        self._fetching_usage = False

    async def _refresh_weather(self, query_city: str, ascii_label: str) -> None:
        if self._fetching_weather:
            return
        self._fetching_weather = True
        try:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
                resp = await client.get(
                    f"https://wttr.in/{quote(query_city, safe='')}",
                    params={"format": "j1"},
                    headers={"User-Agent": "curl/8.0"},
                )
                resp.raise_for_status()
                if query_city == self._cached_city:
                    data = resp.json()
                    cur = data["current_condition"][0]
                    temp = str(cur.get("temp_C", "--"))
                    desc = cur.get("weatherDesc", [{}])[0].get("value", "")
                    code = str(cur.get("weatherCode", ""))
                    cond, icon = _classify_weather(desc, code)
                    today = data.get("weather", [{}])[0]
                    tmin = today.get("mintempC")
                    tmax = today.get("maxtempC")
                    temp_range = (
                        f"{tmin}/{tmax}C" if tmin is not None and tmax is not None else ""
                    )

                    label = ascii_label
                    if not label:
                        area = (
                            data.get("nearest_area", [{}])[0]
                            .get("areaName", [{}])[0]
                            .get("value", "")
                        )
                        label = area.upper()[:14] if area and area.isascii() else "LOCAL"

                    self._cached_weather = {
                        "city": label,
                        "temp": temp,
                        "range": temp_range,
                        "cond": cond,
                        "icon": icon,
                    }
                    logger.info(
                        "Dashboard weather updated: %s %sC %s (%s)",
                        label,
                        temp,
                        cond,
                        temp_range,
                    )
        except Exception as e:
            if query_city == self._cached_city:
                cached = self._cached_weather["temp"] != "--"
                self._cached_weather["cond"] = "CACHED WEATHER" if cached else "WEATHER OFFLINE"
            logger.warning("Dashboard weather refresh failed for %s: %s", query_city, e)
        finally:
            self._fetching_weather = False

    async def _refresh_usage(self) -> None:
        if self._fetching_usage:
            return
        self._fetching_usage = True
        try:
            parts: list[str] = []
            proxy = os.getenv("HTTPS_PROXY", "").strip() or None

            # 1) DeepSeek official balance API
            ds_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
            if ds_key:
                try:
                    async with httpx.AsyncClient(timeout=8.0) as client:
                        resp = await client.get(
                            "https://api.deepseek.com/user/balance",
                            headers={"Authorization": f"Bearer {ds_key}"},
                        )
                        if resp.status_code == 200:
                            infos = resp.json().get("balance_infos") or []
                            if infos:
                                bal = infos[0].get("total_balance", "?")
                                cur = str(infos[0].get("currency", "CNY")).upper()
                                parts.append(f"DS {bal} {cur}")
                except Exception as e:
                    logger.debug("DeepSeek balance check skipped: %s", e)

            # 2) SiliconFlow official user info / balance API
            sf_key = os.getenv("SILICONFLOW_API_KEY", "").strip()
            if sf_key:
                try:
                    async with httpx.AsyncClient(timeout=8.0) as client:
                        resp = await client.get(
                            "https://api.siliconflow.cn/v1/user/info",
                            headers={"Authorization": f"Bearer {sf_key}"},
                        )
                        if resp.status_code == 200:
                            d = resp.json().get("data") or {}
                            bal = d.get("totalBalance") or d.get("balance")
                            if bal is not None:
                                parts.append(f"SF {bal}")
                except Exception as e:
                    logger.debug("SiliconFlow balance check skipped: %s", e)

            # 3) OpenAI official Organization Costs API (requires OPENAI_ADMIN_KEY)
            oai_admin = os.getenv("OPENAI_ADMIN_KEY", "").strip()
            if oai_admin:
                try:
                    now_utc = datetime.now(timezone.utc)
                    month_start = int(
                        now_utc.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
                    )
                    async with httpx.AsyncClient(timeout=10.0, proxy=proxy) as client:
                        resp = await client.get(
                            "https://api.openai.com/v1/organization/costs",
                            params={"start_time": month_start, "limit": 31},
                            headers={"Authorization": f"Bearer {oai_admin}"},
                        )
                        if resp.status_code == 200:
                            total_usd = 0.0
                            for bucket in resp.json().get("data") or []:
                                for r in bucket.get("results") or []:
                                    val = (r.get("amount") or {}).get("value", 0)
                                    try:
                                        total_usd += float(val)
                                    except (TypeError, ValueError):
                                        pass
                            parts.append(f"OAI ${total_usd:.2f}")
                except Exception as e:
                    logger.debug("OpenAI costs check skipped: %s", e)

            self._cached_usage = "   ".join(parts)
            self._usage_ts = time.monotonic()
            if self._cached_usage:
                logger.info("Dashboard AI usage updated: %s", self._cached_usage)
        finally:
            self._fetching_usage = False

    async def get_snapshot(self) -> dict[str, Any]:
        now = datetime.now()
        cpu, mem, disk = await asyncio.gather(
            asyncio.to_thread(_read_cpu_percent_sync),
            asyncio.to_thread(_read_mem_percent_sync),
            asyncio.to_thread(_read_disk_percent_sync),
        )

        query_city, ascii_label = extract_city_from_memory(self.memory)
        if not query_city:
            self._cached_city = ""
            self._cached_weather = {
                "city": "",
                "temp": "--",
                "range": "",
                "cond": "SAY YOUR CITY",
                "icon": "unknown",
            }
        else:
            if query_city != self._cached_city:
                self._cached_city = query_city
                self._weather_ts = 0.0
                self._cached_weather = {
                    "city": ascii_label or "LOCAL",
                    "temp": "--",
                    "range": "",
                    "cond": "LOADING...",
                    "icon": "partly",
                }
            now_mono = time.monotonic()
            if not self._fetching_weather and (
                self._weather_ts == 0.0 or now_mono - self._weather_ts >= self.weather_ttl
            ):
                self._weather_ts = now_mono
                asyncio.create_task(self._refresh_weather(query_city, ascii_label))

        usage_line = ""
        if self.include_usage:
            if (time.monotonic() - self._usage_ts) >= self.usage_ttl or self._usage_ts == 0.0:
                asyncio.create_task(self._refresh_usage())
            usage_line = "   ".join(filter(None, [self._cached_usage, *_load_extra_usage()]))

        return {
            "type": "dashboard",
            "time": now.strftime("%H:%M"),
            "date": now.strftime("%Y-%m-%d"),
            "weekday": WEEKDAYS_EN[now.weekday()],
            "city": self._cached_weather["city"],
            "temp": self._cached_weather["temp"],
            "range": self._cached_weather["range"],
            "cond": self._cached_weather["cond"],
            "icon": self._cached_weather["icon"],
            "cpu": cpu,
            "mem": mem,
            "disk": disk,
            "usage": usage_line,
        }
