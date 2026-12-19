import asyncio
import logging
import os
import platform
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger("gs705b.dashboard")

WEEKDAYS_EN = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")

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

_IS_LINUX = platform.system() == "Linux"
_PREV_PROC_CPU: tuple[int, int] | None = None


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


class DashboardProvider:
    """Provides live server clock, CPU/MEM/DISK stats, cached weather."""

    def __init__(self, weather_ttl: float = 1800.0):
        self.weather_ttl = weather_ttl
        self._cached_city = ""
        self._cached_weather: dict[str, str] = {
            "city": "",
            "temp": "--",
            "range": "",
            "cond": "SET WEATHER CITY",
            "icon": "unknown",
        }
        self._weather_ts = 0.0
        self._fetching_weather = False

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

    async def get_snapshot(self) -> dict[str, Any]:
        now = datetime.now()
        cpu, mem, disk = await asyncio.gather(
            asyncio.to_thread(_read_cpu_percent_sync),
            asyncio.to_thread(_read_mem_percent_sync),
            asyncio.to_thread(_read_disk_percent_sync),
        )

        query_city = os.getenv("WEATHER_CITY", "").strip()
        ascii_label = CN_CITY_MAP.get(query_city.rstrip("市"), query_city.upper())
        if not ascii_label.isascii():
            ascii_label = "LOCAL"
        if not query_city:
            self._cached_city = ""
            self._cached_weather = {
                "city": "",
                "temp": "--",
                "range": "",
                "cond": "SET WEATHER CITY",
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
        }
