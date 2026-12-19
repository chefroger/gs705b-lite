import asyncio
import json
import logging
import os
import signal
import socket
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Callable, Optional

import websockets
from websockets.asyncio.server import ServerConnection

from backends import create_backend
from config import Config
from dashboard import DashboardProvider
from game_stream import GameStreamer, SCREEN_H, SCREEN_W
from memory import DATA_DIR, MemoryStore
from vad import EnergyVAD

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


class DiscoveryProtocol(asyncio.DatagramProtocol):
    """UDP LAN auto-discovery responder so the robot finds the server even when IPs change."""

    def __init__(self, ws_port: int):
        self.ws_port = ws_port
        self.transport: Optional[asyncio.DatagramTransport] = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            msg = json.loads(data.decode("utf-8", errors="ignore"))
        except json.JSONDecodeError:
            return
        if msg.get("type") != "gs705b_discover":
            return
        robot_ip = str(msg.get("ip") or addr[0]).strip()
        device = str(msg.get("device") or "gs705b").strip()
        logger.info("UDP discovery from %s (%s) -> replying ws port %d", device, robot_ip, self.ws_port)
        _save_robot_info(device, robot_ip, "udp_discover")
        reply = json.dumps({"type": "gs705b_server", "port": self.ws_port}).encode("utf-8")
        if self.transport is not None:
            self.transport.sendto(reply, addr)


class VoicePlaybackLimit(Exception):
    pass


class RobotSession:
    def __init__(
        self,
        ws: ServerConnection,
        cfg: Config,
        limits: "CloudLimits | None" = None,
        dashboard: DashboardProvider | None = None,
    ):
        self.ws = ws
        self.limits = limits
        self.cfg = cfg
        self.backend = create_backend(cfg)
        self.vad = EnergyVAD(
            sample_rate=16000,
            energy_threshold=cfg.vad_energy_threshold,
            silence_ms=cfg.vad_silence_ms,
            min_speech_ms=cfg.vad_min_speech_ms,
        )
        self.state = "idle"
        self._turn_task: Optional[asyncio.Task] = None
        self._send_lock = asyncio.Lock()
        if dashboard is None:
            mem = getattr(self.backend, "memory", None) or MemoryStore()
            dashboard = DashboardProvider(mem)
        self.dashboard = dashboard
        self._dashboard_task: Optional[asyncio.Task] = None
        self.game: Optional[GameStreamer] = None
        self._owns_vocab = False
        self._dashboard_notice = ""

    async def send_dashboard_once(self) -> None:
        try:
            snap = await self.dashboard.get_snapshot()
            if self.limits:
                snap["usage"] = self._dashboard_notice or f"{self.limits.voice_day} VOICE TURNS/DAY"
                snap["vocab_enabled"] = self.cfg.cloud_vocab
            await self.send_json(snap)
        except Exception as e:
            logger.debug("Dashboard push skipped: %s", e)

    async def _dashboard_loop(self) -> None:
        try:
            while True:
                if not self.limits or self.state == "idle":
                    await self.send_dashboard_once()
                pause = 60 - datetime.now().second if self.limits else 5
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
        await self.send_json({"type": "state", "state": state, "text": text})

    async def send_audio(self, pcm_chunk: bytes) -> None:
        async with self._send_lock:
            await self.ws.send(pcm_chunk)

    async def start_game(self) -> None:
        if self.game is not None:
            return
        if self.limits:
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

        try:
            await self.cancel_turn()
            await self.stop_dashboard_loop()
            self.vad.reset()
            self._dashboard_notice = ""
            game = GameStreamer(
                send_binary=self.send_audio,
                reserve_bytes=self.limits.vocab_transfer_allowed if self.limits else None,
                reserve_tts=self.limits.vocab_tts_allowed if self.limits else None,
                on_limit=on_limit,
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
        if self._turn_task and not self._turn_task.done():
            self._turn_task.cancel()
            try:
                await self._turn_task
            except asyncio.CancelledError:
                pass
        self._turn_task = None

    async def _run_turn(self, utterance_pcm: bytes) -> None:
        remaining = 30 * 32000

        async def send_limited_audio(chunk: bytes) -> None:
            nonlocal remaining
            if remaining:
                await self.send_audio(chunk[:remaining])
            remaining -= min(remaining, len(chunk))
            if not remaining:
                raise VoicePlaybackLimit

        try:
            if self.limits:
                async with asyncio.timeout(65):
                    await self.backend.handle_utterance(
                        utterance_pcm[:15 * 32000], self.send_state, send_limited_audio
                    )
            else:
                await self.backend.handle_utterance(
                    utterance_pcm, self.send_state, self.send_audio
                )
            await self.send_json({"type": "audio_end"})
        except VoicePlaybackLimit:
            await self.send_json({"type": "audio_end"})
        except asyncio.CancelledError:
            logger.info("Turn cancelled (interrupted by user)")
            raise
        except Exception as e:
            if self.limits:
                logger.warning("Cloud voice turn failed: %s", type(e).__name__)
                await self.send_state("listening", "出错: 云端语音暂时无法完成，请稍后再试")
            else:
                logger.exception("Turn failed: %s", e)
                await self.send_state("listening", f"出错: {e}")

    async def handle_message(self, message: str | bytes) -> None:
        if isinstance(message, bytes):
            if self.state != "listening":
                return
            _, utterance = self.vad.feed(message)
            if utterance is not None:
                dur_s = len(utterance) / (16000 * 2)
                logger.info("Detected utterance: %.2fs (%d bytes)", dur_s, len(utterance))
                await self.cancel_turn()
                if self.limits:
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
        if self.limits and (
            mtype == "select_backend" or
            (self.state == "game" and mtype not in {"start_game", "stop_game", "game_touch"})
        ):
            return
        if mtype == "hello":
            remote_ip = self.ws.remote_address[0] if self.ws.remote_address else ""
            peer_ip = remote_ip if self.limits else str(ev.get("ip") or remote_ip).strip()
            device = str(ev.get("device") or "gs705b")[:64]
            logger.info("Robot connected: %r ip=%r (backend=%s)", device, peer_ip, self.cfg.backend)
            if peer_ip:
                _save_robot_info(device, peer_ip, "ws_hello")
            await self.send_state("idle", "")
            self.start_dashboard_loop()
        elif mtype == "start_listening":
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
                    if self.limits:
                        await self.game.handle_touch(x, y)
                    else:
                        asyncio.create_task(self.game.handle_touch(x, y))
        elif mtype == "reset":
            await self.cancel_turn()
            self.vad.reset()
            self.backend.reset_history()
            await self.send_state("idle", "记忆已清空")


ACTIVE_SESSIONS: set[RobotSession] = set()


async def handle_client(
    ws: ServerConnection,
    cfg: Config,
    limits: "CloudLimits | None" = None,
    validate: Callable[[str | bytes], bool] | None = None,
    dashboard: DashboardProvider | None = None,
) -> None:
    peer = ws.remote_address
    logger.info("Client connected from %s", peer)
    session = RobotSession(ws, cfg, limits, dashboard)
    ACTIVE_SESSIONS.add(session)
    try:
        async for msg in ws:
            if validate is not None and not validate(msg):
                await ws.close(1008, "Invalid or excessive robot messages")
                return
            await session.handle_message(msg)
    except websockets.ConnectionClosed:
        logger.info("Client disconnected: %s", peer)
    finally:
        ACTIVE_SESSIONS.discard(session)
        await session.stop_game(notify=False)
        await session.stop_dashboard_loop()
        await session.cancel_turn()
        if limits:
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
                return (
                    0 < len(message) <= 8192 and len(message) % 2 == 0
                    and audio_bytes.allow(len(message)) and audio_frames.allow(1)
                )
            return len(message.encode("utf-8")) <= 4096 and commands.allow(1)

        await handle_client(ws, cfg, limits, validate, dashboard)
    finally:
        limits.sessions -= 1


async def _handle_control_http(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        req_line = await asyncio.wait_for(reader.readline(), timeout=2.0)
        if not req_line:
            return
        parts = req_line.decode("utf-8", errors="ignore").split()
        method = parts[0] if len(parts) >= 1 else "GET"
        path = parts[1] if len(parts) >= 2 else "/"
        # Drain headers
        while True:
            line = await asyncio.wait_for(reader.readline(), timeout=2.0)
            if not line or line in (b"\r\n", b"\n"):
                break

        if path == "/api/game/start" and method == "POST":
            for s in list(ACTIVE_SESSIONS):
                asyncio.create_task(s.start_game())
            body = json.dumps({"ok": True, "sessions": len(ACTIVE_SESSIONS)}).encode("utf-8")
            hdr = f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
            writer.write(hdr.encode("utf-8") + body)
        elif path == "/api/game/stop" and method == "POST":
            for s in list(ACTIVE_SESSIONS):
                asyncio.create_task(s.stop_game())
            body = json.dumps({"ok": True, "sessions": len(ACTIVE_SESSIONS)}).encode("utf-8")
            hdr = f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
            writer.write(hdr.encode("utf-8") + body)
        elif path == "/api/status":
            in_game = any(s.state == "game" for s in ACTIVE_SESSIONS)
            body = json.dumps({"connected": len(ACTIVE_SESSIONS), "in_game": in_game}).encode("utf-8")
            hdr = f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
            writer.write(hdr.encode("utf-8") + body)
        else:
            in_game = any(s.state == "game" for s in ACTIVE_SESSIONS)
            status_txt = f"在线机器人: {len(ACTIVE_SESSIONS)} 台 · 当前模式: {'刘晓艳背单词' if in_game else 'AI 语音助手'}"
            html_page = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>智伴 1X · 控制台</title>
<style>body{{margin:0;min-height:100vh;background:#0a0e1a;color:#e2e8f0;font-family:-apple-system,sans-serif;display:flex;align-items:center;justify-content:center;padding:20px}}
.card{{width:100%;max-width:380px;background:#131b2e;border:1px solid #1e293b;border-radius:18px;padding:26px;text-align:center}}
h1{{margin:0 0 8px;font-size:20px;color:#38bdf8}}.st{{font-size:13px;color:#94a3b8;margin-bottom:22px}}
button{{width:100%;padding:13px;border:0;border-radius:12px;font-size:15px;font-weight:700;cursor:pointer;margin-top:10px}}
.go{{background:#22c55e;color:#052e16}}.stop{{background:#f43f5e;color:#fff}}.tip{{margin-top:16px;font-size:12px;color:#64748b}}</style></head>
<body><div class="card"><h1>智伴 1X · 模式控制</h1><div class="st" id="st">{status_txt}</div>
<button class="go" onclick="act('start')">进入《刘晓艳行动》背单词</button>
<button class="stop" onclick="act('stop')">退出游戏，返回 AI 语音助手</button>
<div class="tip">机身快捷键：圆圈键进入 · 左三角键退出</div></div>
<script>async function act(a){{await fetch('/api/game/'+a,{{method:'POST'}});setTimeout(refresh,400)}}
async function refresh(){{const r=await (await fetch('/api/status')).json();document.getElementById('st').textContent='在线机器人: '+r.connected+' 台 · 当前模式: '+(r.in_game?'刘晓艳背单词':'AI 语音助手')}}
setInterval(refresh,2500);</script></body></html>""".encode("utf-8")
            hdr = f"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {len(html_page)}\r\nConnection: close\r\n\r\n"
            writer.write(hdr.encode("utf-8") + html_page)
        await writer.drain()
    except Exception:
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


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
        dashboard = DashboardProvider(MemoryStore(), weather_ttl=1800, include_usage=False)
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
