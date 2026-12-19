import asyncio
import logging
import os
import platform
import re
import shutil
import subprocess
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo
from urllib.parse import quote

import httpx

from location import AmbiguousCity, CityNotFound, Location, LocationStore, local_intent
from memory import DATA_DIR

logger = logging.getLogger("gs705b.dashboard")

WEEKDAYS_EN = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")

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

    def __init__(self, weather_ttl: float = 1800.0, location_store: LocationStore | None = None):
        self.weather_ttl = weather_ttl
        self.location = location_store or LocationStore(DATA_DIR / "location.json")
        self._cached_location: Location | None = None
        self._cached_weather: dict[str, str] = {}
        self._weather_ts = 0.0
        self._weather_task: asyncio.Task | None = None

    def local_now(self) -> datetime:
        return datetime.now(ZoneInfo(self.location.current.timezone))

    async def _refresh_weather(self, place: Location) -> None:
        try:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
                resp = await client.get(
                    f"https://wttr.in/{quote(place.query, safe='')}",
                    params={"format": "j1"},
                    headers={"User-Agent": "curl/8.0"},
                )
                resp.raise_for_status()
                data = resp.json()
            if place != self.location.current:
                return
            current = data["current_condition"][0]
            temp = str(int(current["temp_C"]))
            desc = current.get("weatherDesc", [{}])[0].get("value", "")
            cond, icon = _classify_weather(desc, str(current.get("weatherCode", "")))
            date = self.local_now().date().isoformat()
            today = next((day for day in data.get("weather", []) if day.get("date") == date), {})
            low, high = today.get("mintempC"), today.get("maxtempC")
            self._cached_weather = {
                "city": place.label,
                "temp": temp,
                "range": f"{int(low)}/{int(high)}C" if low is not None and high is not None else "",
                "date": date,
                "cond": cond,
                "icon": icon,
            }
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
            if place == self.location.current:
                cached = self._cached_weather["temp"] != "--"
                self._cached_weather["cond"] = "CACHED WEATHER" if cached else "WEATHER OFFLINE"
            logger.warning("Dashboard weather refresh failed")

    def _ensure_weather(self) -> asyncio.Task | None:
        place = self.location.current
        if place != self._cached_location:
            if self._weather_task and not self._weather_task.done():
                self._weather_task.cancel()
            self._cached_location = place
            self._weather_task = None
            self._weather_ts = 0.0
            self._cached_weather = {
                "city": place.label, "temp": "--", "range": "", "date": "",
                "cond": "LOADING..." if place.query else "SET WEATHER CITY", "icon": "unknown",
            }
        if self._weather_task and not self._weather_task.done():
            return self._weather_task
        now = time.monotonic()
        if place.query and (not self._weather_ts or now - self._weather_ts >= self.weather_ttl):
            self._weather_ts = now
            self._weather_task = asyncio.create_task(self._refresh_weather(place))
            return self._weather_task
        return None

    async def local_reply(self, text: str) -> str | None:
        intent = local_intent(text)
        if not intent:
            return None
        action, city = intent
        if action == "set":
            try:
                place = await self.location.update(city)
            except AmbiguousCity:
                return "找到了几个同名城市。请再说一次城市名，并加上省、州或国家。"
            except CityNotFound:
                return "我没找到这个城市。请说城市名，可以加上省份或国家，也可以试试英文名。"
            except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
                logger.warning("Robot location update failed")
                return "这次没能更新位置，暂时保留原来的设置。"
            self._ensure_weather()
            return f"已把位置改为{place.name}。以后会按当地时间和天气播报。"

        place = self.location.current
        reply = ""
        if action in {"clock", "both"}:
            now = self.local_now()
            week = "一二三四五六日"[now.weekday()]
            minute = "整" if now.minute == 0 else f"{now.minute}分"
            city_name = f"{place.name}当地" if place.name else ""
            reply = f"{city_name}现在是{now.hour}点{minute}，今天是{now.month}月{now.day}日，星期{week}。"
        if action in {"weather", "both"}:
            if not place.query:
                return reply + "请先告诉我城市，例如说，把位置改成上海。"
            if task := self._ensure_weather():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    if not task.cancelled():
                        raise
            if place != self.location.current:
                return reply + "位置刚刚变更了，请再问一次天气。"
            weather = self._cached_weather
            if weather["temp"] == "--":
                return reply + f"暂时查不到{place.name}的天气。"
            condition = {
                "sun": "晴", "partly": "局部多云", "cloud": "阴或多云", "rain": "有雨",
                "storm": "有雷暴", "snow": "有雪", "fog": "有雾",
            }.get(weather["icon"], "")
            update = "上次更新时" if weather["cond"] == "CACHED WEATHER" else "现在"
            prefix = f"{place.name}{update}"
            reply += f"{prefix}{condition + '，' if condition else ''}气温{weather['temp']}摄氏度。"
            if weather["range"] and weather["date"] == self.local_now().date().isoformat():
                low, high = weather["range"].removesuffix("C").split("/")
                reply += f"今天最低{low}度，最高{high}度。"
        return reply

    async def get_snapshot(self) -> dict[str, Any]:
        cpu, mem, disk = await asyncio.gather(
            asyncio.to_thread(_read_cpu_percent_sync),
            asyncio.to_thread(_read_mem_percent_sync),
            asyncio.to_thread(_read_disk_percent_sync),
        )
        self._ensure_weather()
        now = self.local_now()
        weather = self._cached_weather
        date = now.date().isoformat()
        return {
            "type": "dashboard",
            "time": now.strftime("%H:%M"),
            "date": date,
            "weekday": WEEKDAYS_EN[now.weekday()],
            "city": weather["city"],
            "temp": weather["temp"],
            "range": weather["range"] if weather["date"] == date else "",
            "cond": weather["cond"],
            "icon": weather["icon"],
            "cpu": cpu,
            "mem": mem,
            "disk": disk,
        }
