"""Resource limits for the public, single-robot relay."""
import os
import sqlite3
from collections import Counter, deque
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

from websockets.asyncio.server import ServerConnection


class DailyBudget:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS usage (
                kind TEXT PRIMARY KEY, day TEXT NOT NULL, day_used INTEGER NOT NULL,
                month TEXT NOT NULL, month_used INTEGER NOT NULL
            )
        """)
        self.timezone = ZoneInfo("Asia/Shanghai")

    def reserve(self, kind: str, amount: int, daily: int, monthly: int) -> bool:
        now = datetime.now(self.timezone)
        day, month = now.date().isoformat(), now.strftime("%Y-%m")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT day, day_used, month, month_used FROM usage WHERE kind = ?", (kind,)
            ).fetchone()
            day_used = row[1] if row and row[0] == day else 0
            month_used = row[3] if row and row[2] == month else 0
            if day_used + amount > daily or month_used + amount > monthly:
                return False
            self.db.execute(
                "INSERT OR REPLACE INTO usage VALUES (?, ?, ?, ?, ?)",
                (kind, day, day_used + amount, month, month_used + amount),
            )
        return True


class TokenBucket:
    def __init__(self, rate: float, capacity: int):
        self.rate = rate
        self.capacity = capacity
        self.tokens = capacity
        self.updated = monotonic()

    def allow(self, amount: int) -> bool:
        now = monotonic()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now
        if amount > self.tokens:
            return False
        self.tokens -= amount
        return True


class CloudLimits:
    def __init__(self, data_dir: Path):
        self.budget = DailyBudget(data_dir / "quota.sqlite3")
        self.voice_day = int(os.getenv("GS705B_VOICE_TURNS_DAY", "60"))
        self.voice_month = int(os.getenv("GS705B_VOICE_TURNS_MONTH", "900"))
        self.wake_day = int(os.getenv("GS705B_WAKE_DAY", "80"))
        self.wake_month = int(os.getenv("GS705B_WAKE_MONTH", "1200"))
        self.wake_rate = TokenBucket(rate=0.125, capacity=2)
        self.ota_day = int(os.getenv("GS705B_OTA_MIB_DAY", "32")) << 20
        self.ota_month = int(os.getenv("GS705B_OTA_MIB_MONTH", "256")) << 20
        self.vocab_day = int(os.getenv("GS705B_VOCAB_MIB_DAY", "20")) << 20
        self.vocab_month = int(os.getenv("GS705B_VOCAB_MIB_MONTH", "576")) << 20
        if min(self.voice_day, self.voice_month, self.wake_day, self.wake_month, self.ota_day, self.ota_month, self.vocab_day, self.vocab_month) < 0:
            raise ValueError("Cloud quotas must be non-negative")
        self.connected = Counter()
        self.total_connections = 0
        self.window = 0
        self.requests = Counter()
        self.request_totals = Counter()
        self.sessions = 0
        self.downloads = 0
        self.recent_turns = deque()
        self.vocab_active = False
        self.vocab_tts_rate = TokenBucket(rate=0.1, capacity=6)

    def admit_connection(self, ip: str) -> bool:
        if self.total_connections >= 32 or self.connected[ip] >= 8:
            return False
        self.total_connections += 1
        self.connected[ip] += 1
        return True

    def release_connection(self, ip: str) -> None:
        self.total_connections -= 1
        self.connected[ip] -= 1
        if not self.connected[ip]:
            del self.connected[ip]

    def admit_request(self, ip: str, authenticated: bool) -> bool:
        window = int(monotonic() // 60)
        if window != self.window:
            self.window = window
            self.requests.clear()
            self.request_totals.clear()
        key = (ip, authenticated)
        if self.request_totals[authenticated] >= 180 or self.requests[key] >= 24:
            return False
        self.request_totals[authenticated] += 1
        self.requests[key] += 1
        return True

    def turn_limit(self) -> str | None:
        now = monotonic()
        while self.recent_turns and self.recent_turns[0] <= now - 60:
            self.recent_turns.popleft()
        if len(self.recent_turns) >= 8:
            return "对话太频繁，请稍后再试"
        if not self.budget.reserve("voice", 1, self.voice_day, self.voice_month):
            return "对话额度已用完"
        self.recent_turns.append(now)
        return None

    def wake_admission(self) -> tuple[bool, int]:
        if not self.wake_rate.allow(1):
            return False, 0
        if self.budget.reserve("wake", 1, self.wake_day, self.wake_month):
            return True, 0
        now = datetime.now(self.budget.timezone)
        midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return False, min(86400, max(1, int((midnight - now).total_seconds()) + 1))

    def download_allowed(self, size: int) -> bool:
        return self.budget.reserve("ota_bytes", size, self.ota_day, self.ota_month)

    def vocab_transfer_allowed(self, size: int) -> bool:
        return self.budget.reserve("vocab_bytes", size, self.vocab_day, self.vocab_month)

    def vocab_tts_allowed(self) -> bool:
        return self.vocab_tts_rate.allow(1) and self.budget.reserve("vocab_tts", 1, 36, 600)


class CloudConnection(ServerConnection):
    def __init__(self, *args, limits: CloudLimits, **kwargs):
        super().__init__(*args, **kwargs)
        self.limits = limits
        self.ip = ""
        self.admitted = False
        self.header_deadline = None
        self.download_reserved = False

    def connection_made(self, transport):
        super().connection_made(transport)
        peer = transport.get_extra_info("peername")
        self.ip = peer[0] if peer else "unknown"
        self.admitted = self.limits.admit_connection(self.ip)
        if self.admitted:
            self.header_deadline = self.loop.call_later(8, transport.abort)
        else:
            transport.abort()

    def request_received(self) -> None:
        if self.header_deadline is not None:
            self.header_deadline.cancel()
            self.header_deadline = None

    def connection_lost(self, exc):
        self.request_received()
        if self.admitted:
            self.limits.release_connection(self.ip)
        if self.download_reserved:
            self.limits.downloads -= 1
        super().connection_lost(exc)
