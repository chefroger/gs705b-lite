import asyncio
import json
import logging
import os
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Callable, Optional

import websockets
from websockets.asyncio.server import ServerConnection

from backends import create_backend
from config import Config
from dashboard import DashboardProvider
from game_stream import GameStreamer, PROGRESS_PATH, SCREEN_H, SCREEN_W
from memory import DATA_DIR, MemoryStore
from reminders import parse_reminder, reminder_reply, render_reminder_label
from vad import EnergyVAD
from vocab_review import due_words
from voice_tools import Notes, voice_intent
from wake import WAKE_MAGIC, valid_wake_packet

if TYPE_CHECKING:
    from cloud_limits import CloudLimits

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("gs705b.server")

ROBOT_INFO_FILE = DATA_DIR / "robot_info.json"


def _save_robot_info(device: str, ip: str, source: str) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        info = {
            "device": device or "gs705b",
            "ip": ip,
            "source": source,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        tmp = ROBOT_INFO_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(ROBOT_INFO_FILE)
    except Exception as e:
        logger.debug("Failed to save robot_info.json: %s", e)


class VoicePlaybackLimit(Exception):
    pass


class RobotSession:
    def __init__(
        self,
        ws: ServerConnection,
        cfg: Config,
        limits: "CloudLimits",
        dashboard: DashboardProvider,
    ):
        self.ws = ws
        self.limits = limits
        self.cfg = cfg
        self.backend = create_backend(cfg, dashboard)
        self.vad = EnergyVAD(
            sample_rate=16000,
            energy_threshold=cfg.vad_energy_threshold,
            silence_ms=cfg.vad_silence_ms,
            min_speech_ms=cfg.vad_min_speech_ms,
        )
        self.state = "idle"
        self._turn_task: Optional[asyncio.Task] = None
        self._wake_task: Optional[asyncio.Task] = None
        self._wake_supported = False
        self._reminders_supported = False
        self._agenda_supported = False
        self._review_after_turn = False
        self._reminder_id = 0
        self._reminder_result: asyncio.Future | None = None
        self._hands_free = False
        self._listen_deadline = 0.0
        self._send_lock = asyncio.Lock()
        self.dashboard = dashboard
        self._dashboard_task: Optional[asyncio.Task] = None
        self.game: Optional[GameStreamer] = None
        self._owns_vocab = False
        self._dashboard_notice = ""

    async def send_dashboard_once(self) -> None:
        try:
            snap = await self.dashboard.get_snapshot()
            snap["usage"] = self._dashboard_notice or f"{self.limits.voice_day} VOICE TURNS/DAY"
            snap["vocab_enabled"] = self.cfg.cloud_vocab
            snap["wake_enabled"] = self.cfg.voice_wake and self._wake_supported
            await self.send_json(snap)
        except Exception as e:
            logger.debug("Dashboard push skipped: %s", e)

    async def _dashboard_loop(self) -> None:
        try:
            while True:
                if self.state == "idle":
                    await self.send_dashboard_once()
                pause = 60 - datetime.now().second
                await asyncio.sleep(pause)
        except asyncio.CancelledError:
            raise

    def start_dashboard_loop(self) -> None:
        if self._dashboard_task is None or self._dashboard_task.done():
            self._dashboard_task = asyncio.create_task(self._dashboard_loop())

    async def stop_dashboard_loop(self) -> None:
        if self._dashboard_task and not self._dashboard_task.done():
            self._dashboard_task.cancel()
            try:
                await self._dashboard_task
            except asyncio.CancelledError:
                pass
        self._dashboard_task = None

    async def send_json(self, payload: dict) -> None:
        async with self._send_lock:
            await self.ws.send(json.dumps(payload, ensure_ascii=False))

    async def send_state(self, state: str, text: str = "") -> None:
        self.state = state
        if state in {"idle", "game"}:
            self._hands_free = False
        if state == "listening" and self._hands_free:
            self._listen_deadline = asyncio.get_running_loop().time() + 15
        if state != "idle":
            await self.cancel_wake()
        await self.send_json({"type": "state", "state": state, "text": text})

    async def send_audio(self, pcm_chunk: bytes) -> None:
        async with self._send_lock:
            await self.ws.send(pcm_chunk)

    async def start_game(self, *, scheduled_review: bool = False) -> None:
        if self.game is not None:
            return
        if not self.cfg.cloud_vocab or self.limits.vocab_active:
            self._dashboard_notice = "VOCAB DISABLED" if not self.cfg.cloud_vocab else "VOCAB SESSION BUSY"
            await self.cancel_turn()
            self.vad.reset()
            await self.send_state("idle", "")
            self.start_dashboard_loop()
            return
        self.limits.vocab_active = True
        self._owns_vocab = True

        async def on_limit() -> None:
            if self.game is game:
                self._dashboard_notice = "VOCAB DATA LIMIT REACHED"
                try:
                    await self.stop_game(message="背单词流量额度已用完")
                except websockets.ConnectionClosed:
                    pass

        async def on_review_complete() -> None:
            self._dashboard_notice = "REVIEW COMPLETE"
            await self.stop_game()

        try:
            await self.cancel_turn()
            await self.stop_dashboard_loop()
            self.vad.reset()
            self._dashboard_notice = ""
            game = GameStreamer(
                send_binary=self.send_audio,
                reserve_bytes=self.limits.vocab_transfer_allowed,
                reserve_tts=self.limits.vocab_tts_allowed,
                on_limit=on_limit,
                scheduled_review=scheduled_review,
                today=lambda: self.dashboard.local_now().date(),
                on_review_complete=on_review_complete,
            )
            self.game = game
            await self.send_state("game", "背单词")
            await game.start()
        except websockets.ConnectionClosed:
            await self.stop_game(notify=False)
            raise
        except Exception as e:
            logger.exception("Failed to start GameStreamer: %s", e)
            await self.stop_game(message="背单词暂时无法启动")

    async def stop_game(self, *, message: str = "", notify: bool = True) -> None:
        game, self.game = self.game, None
        try:
            if game is not None:
                await game.stop()
        finally:
            if self._owns_vocab:
                self.limits.vocab_active = False
                self._owns_vocab = False
        if self.state == "game" and notify:
            await self.send_state("idle", message)
            self.start_dashboard_loop()

    async def cancel_turn(self) -> None:
        if self._turn_task is asyncio.current_task():
            return
        if self._turn_task and not self._turn_task.done():
            self._turn_task.cancel()
            try:
                await self._turn_task
            except asyncio.CancelledError:
                pass
        self._turn_task = None

    def review_count(self, now: datetime) -> int:
        if not self.cfg.cloud_vocab:
            return 0
        progress = MemoryStore._load_json(PROGRESS_PATH, {})
        return len(due_words(progress.get("wrong_list", []), progress.get("review_schedule", {}), now.date()))

    async def handle_voice_command(self, text: str) -> str | None:
        now = self.dashboard.local_now()
        if intent := voice_intent(text):
            action, value = intent
            if action == "review":
                if not self.cfg.cloud_vocab:
                    return "背单词还没有开启。"
                if self.limits.vocab_active:
                    return "背单词正在使用，请稍后打开复习。"
                if not self.review_count(now):
                    return "今天还没有到期的错词。"
                self._review_after_turn = True
                return ""
            if action == "brief":
                speech = await self.dashboard.local_reply("播报当地时间和天气") or ""
                if self._agenda_supported:
                    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                    agenda = await self.request_reminder({"action": "day", "due": int(tomorrow.timestamp())}, now)
                    if agenda.get("status") == "ok":
                        count = agenda["count"]
                        speech += f"今天还有{count}条待响提醒。" if count else "今天没有待响的提醒。"
                if count := self.review_count(now):
                    speech += f"还有{count}个错词到期，可以说复习背错的单词。"
                return speech
            try:
                return Notes(DATA_DIR / "voice_notes.json").reply(action, value, now)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                return "便签操作暂时没有完成。"

        command = parse_reminder(text, now)
        if not isinstance(command, dict):
            return command
        if not self._reminders_supported:
            return "请先把机器人更新到支持本机计时和提醒的版本。"
        return reminder_reply(command, await self.request_reminder(command, now), now)

    async def request_reminder(self, command: dict, now: datetime) -> dict:
        label = ""
        if command["action"] == "add" and command.get("label"):
            label = await asyncio.to_thread(render_reminder_label, command["label"])
        self._reminder_id += 1
        result = asyncio.get_running_loop().create_future()
        self._reminder_result = result
        try:
            await self.send_json({
                "type": "reminder_command", "id": self._reminder_id,
                "now": int(now.timestamp() * 1000), "label_tile": label, **command,
            })
            async with asyncio.timeout(5):
                return await result
        except TimeoutError:
            return {}
        finally:
            if not result.done():
                result.cancel()
            self._reminder_result = None

    async def _run_turn(self, utterance_pcm: bytes) -> None:
        self._review_after_turn = False
        remaining = 30 * 32000
        initial_location = self.dashboard.location.current

        async def send_limited_audio(chunk: bytes) -> None:
            nonlocal remaining
            if remaining:
                await self.send_audio(chunk[:remaining])
            remaining -= min(remaining, len(chunk))
            if not remaining:
                raise VoicePlaybackLimit

        try:
            async with asyncio.timeout(65):
                await self.backend.handle_utterance(
                    utterance_pcm[:15 * 32000], self.send_state, send_limited_audio, self.handle_voice_command
                )
            if self._review_after_turn:
                await self.start_game(scheduled_review=True)
                return
            await self.send_json({"type": "audio_end"})
            if self.dashboard.location.current != initial_location:
                await self.send_dashboard_once()
        except VoicePlaybackLimit:
            await self.send_json({"type": "audio_end"})
        except asyncio.CancelledError:
            logger.info("Turn cancelled (interrupted by user)")
            raise
        except Exception as e:
            logger.warning("Cloud voice turn failed: %s", type(e).__name__)
            await self.send_state("listening", "出错: 云端语音暂时无法完成，请稍后再试")

    async def cancel_wake(self) -> None:
        task, self._wake_task = self._wake_task, None
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _check_wake(self, pcm: bytes) -> None:
        try:
            async with asyncio.timeout(18):
                matched = await self.backend.recognize_wake(pcm)
            if matched and self.state == "idle":
                await self.send_json({"type": "wake_detected"})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Wake recognition did not finish: %s", type(exc).__name__)

    async def handle_message(self, message: str | bytes) -> None:
        if isinstance(message, bytes):
            if message.startswith(WAKE_MAGIC):
                if (self.state == "idle" and self.cfg.voice_wake and self._wake_supported
                    and (not self._wake_task or self._wake_task.done())
                    and valid_wake_packet(message)):
                    allowed, pause = self.limits.wake_admission()
                    if allowed:
                        self._wake_task = asyncio.create_task(self._check_wake(message[len(WAKE_MAGIC):]))
                    elif pause:
                        await self.send_json({"type": "wake_paused", "retry_seconds": pause})
                return
            if self.state != "listening":
                return
            _, utterance = self.vad.feed(message)
            if (utterance is None and self._hands_free and not self.vad.in_speech
                and asyncio.get_running_loop().time() >= self._listen_deadline):
                self.vad.reset()
                await self.send_state("idle")
                return
            if utterance is not None:
                dur_s = len(utterance) / (16000 * 2)
                logger.info("Detected utterance: %.2fs (%d bytes)", dur_s, len(utterance))
                await self.cancel_turn()
                message = self.limits.turn_limit()
                if message is not None:
                    await self.send_state("idle", message)
                    return
                self._turn_task = asyncio.create_task(self._run_turn(utterance))
            return

        # Text JSON control message
        try:
            ev = json.loads(message)
        except (ValueError, RecursionError):
            return

        if not isinstance(ev, dict):
            return
        mtype = ev.get("type", "")
        if not isinstance(mtype, str):
            return
        if (
            mtype == "select_backend" or
            (self.state == "game" and mtype not in {"start_game", "stop_game", "game_touch"})
        ):
            return
        if mtype == "hello":
            self._wake_supported = ev.get("wake_supported") is True
            self._reminders_supported = ev.get("reminders_supported") is True
            self._agenda_supported = self._reminders_supported and ev.get("agenda_supported") is True
            remote_ip = self.ws.remote_address[0] if self.ws.remote_address else ""
            peer_ip = remote_ip
            device = str(ev.get("device") or "gs705b")[:64]
            logger.info("Robot connected: %r ip=%r (backend=%s)", device, peer_ip, self.cfg.backend)
            if peer_ip:
                _save_robot_info(device, peer_ip, "ws_hello")
            await self.send_state("idle", "")
            if self._reminders_supported:
                await self.send_json({"type": "reminder_clock", "now": int(self.dashboard.local_now().timestamp() * 1000)})
            self.start_dashboard_loop()
        elif mtype == "reminder_result":
            result = self._reminder_result
            if result and not result.done() and type(ev.get("id")) is int and ev["id"] == self._reminder_id:
                status, count, seconds = ev.get("status"), ev.get("count", 0), ev.get("seconds", 0)
                if (status in ("ok", "missing", "ambiguous", "full", "unavailable")
                    and type(count) is int and 0 <= count <= 20
                    and type(seconds) is int and 0 <= seconds <= 7 * 86400):
                    result.set_result({"status": status, "count": count, "seconds": seconds})
        elif mtype == "start_listening":
            self._hands_free = self.cfg.voice_wake and self._wake_supported and ev.get("via_wake") is True
            self._dashboard_notice = ""
            await self.cancel_turn()
            self.vad.reset()
            await self.send_state("listening", "")
        elif mtype == "interrupt":
            logger.info("User interrupted playback/thinking")
            await self.cancel_turn()
            self.vad.reset()
            await self.send_state("listening", "")
        elif mtype == "playback_done":
            # Robot finished playing all queued TTS audio; resume continuous listening
            if self.state == "speaking":
                self.vad.reset()
                await self.send_state("listening", "")
        elif mtype == "stop_listening":
            await self.cancel_turn()
            self.vad.reset()
            await self.send_state("idle", "")
        elif mtype == "start_game":
            logger.info("Robot requested entering vocabulary mode")
            await self.start_game()
        elif mtype == "stop_game":
            logger.info("Robot requested exiting Game Mode")
            await self.stop_game()
        elif mtype == "game_touch":
            if self.game and self.game.is_running:
                x, y = ev.get("x"), ev.get("y")
                if type(x) is int and type(y) is int and 0 <= x < SCREEN_W and 0 <= y < SCREEN_H:
                    await self.game.handle_touch(x, y)
        elif mtype == "reset":
            await self.cancel_turn()
            self.vad.reset()
            self.backend.reset_history()
            await self.send_state("idle", "记忆已清空")


async def handle_client(
    ws: ServerConnection,
    cfg: Config,
    limits: "CloudLimits",
    validate: Callable[[str | bytes], bool],
    dashboard: DashboardProvider,
) -> None:
    peer = ws.remote_address
    logger.info("Client connected from %s", peer)
    session = RobotSession(ws, cfg, limits, dashboard)
    try:
        async for msg in ws:
            if not validate(msg):
                await ws.close(1008, "Invalid or excessive robot messages")
                return
            await session.handle_message(msg)
    except websockets.ConnectionClosed:
        logger.info("Client disconnected: %s", peer)
    finally:
        await session.stop_game(notify=False)
        await session.stop_dashboard_loop()
        await session.cancel_turn()
        await session.cancel_wake()
        await session.backend.aclose()


async def handle_cloud_client(
    ws: ServerConnection, cfg: Config, limits: "CloudLimits", dashboard: DashboardProvider
) -> None:
    from cloud_limits import TokenBucket

    if limits.sessions >= 2:
        await ws.close(1013, "Robot relay busy")
        return
    limits.sessions += 1
    audio_bytes = TokenBucket(48000, 96000)
    audio_frames = TokenBucket(160, 320)
    commands = TokenBucket(3, 12)
    try:
        def validate(message: str | bytes) -> bool:
            if isinstance(message, bytes):
                valid = valid_wake_packet(message) if message.startswith(WAKE_MAGIC) else (
                    0 < len(message) <= 8192 and len(message) % 2 == 0
                )
                return valid and audio_bytes.allow(len(message)) and audio_frames.allow(1)
            return len(message.encode("utf-8")) <= 4096 and commands.allow(1)

        await handle_client(ws, cfg, limits, validate, dashboard)
    finally:
        limits.sessions -= 1


async def main() -> None:
    cfg = Config()
    logger.info(
        "Starting GS705B AI Relay Server on ws://%s:%d (backend=%s)",
        cfg.host,
        cfg.port,
        cfg.backend,
    )
    if cfg.cloud_lite:
        from cloud_limits import CloudConnection
        from cloud_relay import CloudRelay

        if cfg.backend != "deepseek" or cfg.asr_provider != "siliconflow":
            raise ValueError("Cloud lite requires DeepSeek and SiliconFlow")
        if not cfg.deepseek_api_key or not cfg.siliconflow_api_key:
            raise ValueError("Cloud lite requires both DeepSeek and SiliconFlow API keys")
        logging.getLogger("backend.deepseek").setLevel(logging.WARNING)
        logging.getLogger("server.memory").setLevel(logging.WARNING)
        logging.getLogger("websockets.server").setLevel(logging.WARNING)
        relay = CloudRelay(DATA_DIR)
        dashboard = DashboardProvider()
        async with websockets.serve(
            lambda ws: handle_cloud_client(ws, cfg, relay.limits, dashboard),
            cfg.host,
            cfg.port,
            ssl=relay.ssl_context,
            process_request=relay.process_request,
            create_connection=partial(CloudConnection, limits=relay.limits),
            ssl_handshake_timeout=6,
            open_timeout=120,
            close_timeout=5,
            compression=None,
            max_size=64 * 1024,
            ping_interval=20,
            ping_timeout=20,
        ):
            await asyncio.Future()
        return

    raise RuntimeError("This service requires cloud lite mode")


if __name__ == "__main__":
    asyncio.run(main())
