import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from dashboard import DashboardProvider
from location import AmbiguousCity, Location, LocationStore, _pick_city, local_intent


class LocationTests(unittest.IsolatedAsyncioTestCase):
    def test_voice_intent(self):
        cases = {
            "把位置改成上海。": ("set", "上海"),
            "我搬到了伦敦。": ("set", "伦敦"),
            "把城市改回天津": ("set", "天津"),
            "把城市设为波特兰，俄勒冈州": ("set", "波特兰，俄勒冈州"),
            "现在几点了": ("clock", ""),
            "今天天气怎么样？": ("weather", ""),
            "播报当地时间和天气": ("both", ""),
            "北京明天天气怎么样": None,
            "分析气候变化对中国的影响": None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(local_intent(text), expected)

    def test_ambiguous_names_are_not_guessed(self):
        rows = [
            {"name": "Springfield", "population": 170000, "timezone": "America/Chicago",
             "feature_code": "PPLA2", "latitude": 37.2, "longitude": -93.3},
            {"name": "Springfield", "population": 155000, "timezone": "America/New_York",
             "feature_code": "PPLA2", "latitude": 42.1, "longitude": -72.6},
        ]
        with self.assertRaises(AmbiguousCity):
            _pick_city(rows, "Springfield")

    async def test_city_persists_and_drives_clock_and_weather(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "location.json"
            london = Location("伦敦", "LONDON", "51.5074,-0.1278", "Europe/London")
            store = LocationStore(path)
            with patch("location.resolve_city", new=AsyncMock(return_value=london)):
                await store.update("伦敦")
            fresh = LocationStore(path)
            self.assertEqual(fresh.current, london)
            provider = DashboardProvider(location_store=fresh)
            provider._cached_location = london
            provider._weather_ts = time.monotonic()
            provider._cached_weather = {
                "city": "LONDON", "temp": "11", "range": "8/13C",
                "date": "2026-07-03", "cond": "RAIN", "icon": "rain",
            }
            local_noon = datetime(2026, 7, 3, 12, 15, tzinfo=ZoneInfo("Europe/London"))
            with patch.object(provider, "local_now", return_value=local_noon):
                reply = await provider.local_reply("播报当地时间和天气")
                snapshot = await provider.get_snapshot()
            self.assertIn("伦敦当地现在是12点15分", reply)
            self.assertIn("气温11摄氏度", reply)
            self.assertEqual(snapshot["time"], "12:15")
            self.assertEqual(snapshot["city"], "LONDON")

    async def test_failed_lookup_does_not_overwrite_saved_city(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "location.json"
            store = LocationStore(path)
            previous = store.current
            provider = DashboardProvider(location_store=store)
            with patch("location.resolve_city", new=AsyncMock(side_effect=AmbiguousCity)):
                reply = await provider.local_reply("把位置改成Springfield")
            self.assertIn("同名城市", reply)
            self.assertEqual(store.current, previous)
            self.assertFalse(path.exists())
