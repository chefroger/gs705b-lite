import asyncio
from datetime import date
from contextlib import suppress
import io
import json
import logging
import math
import os
import random
import re
import struct
import time
from pathlib import Path
from typing import Awaitable, Callable, Optional

from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger("gs705b.game")

DATA_DIR = Path(__file__).resolve().parent / "data"
ASSET_DIR = Path(os.getenv("GS705B_VOCAB_ASSET_DIR", str(DATA_DIR)))
VOCAB_DB_PATH = ASSET_DIR / "vocab_db.json"
from vocab_review import due_words, next_review

PROGRESS_PATH = DATA_DIR / "vocab_progress.json"
SPEECH_DIR = ASSET_DIR / "liuxiaoyan_web" / "docs" / "speech"

GAME_FRAME_MAGIC = b"GIMG"
SCREEN_W = 800
SCREEN_H = 480
SPEECH_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _clean_ipa(value):
    value = re.sub(r"\\+:","ɜː", value or "")
    return value.replace("(?@)", "(US)").translate(str.maketrans({
        "ә":"ə", "є":"ɛ", "^":"ɡ", "'":"ˈ", ":":"ː", "\u200b":None
    })).strip()


def _ipa_font(size):
    for name in ("/Library/Fonts/Arial Unicode.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return _load_font(size)


def _find_font(bold: bool = False) -> Optional[str]:
    """Locate a crisp CJK + Latin font on macOS or Linux Docker."""
    candidates = (
        [
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/Library/Fonts/Arial Unicode.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        ]
        if bold
        else [
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/System/Library/Fonts/STHeiti Light.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/Library/Fonts/Arial Unicode.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        ]
    )
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = _find_font(bold=bold)
    if path:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            pass
    return ImageFont.load_default()


def _shorten_meaning(raw: str, max_chars: int = 20) -> str:
    """Clean and shorten dictionary meaning so it reads effortlessly on big 2x2 cards."""
    s = re.sub(r"\[[^\]]*\]", "", raw or "").strip()
    # Normalize separators
    s = s.replace("；", "; ").replace("，", ", ")
    parts = [p.strip() for p in re.split(r"[;；]", s) if p.strip()]
    out = ""
    for part in parts:
        # Trim very long comma lists inside one part of speech
        sub = [x.strip() for x in part.split(",") if x.strip()]
        compact = ", ".join(sub[:2])
        if not out:
            out = compact
        elif len(out) + len(compact) + 2 <= max_chars:
            out += "；" + compact
        else:
            break
    if len(out) > max_chars:
        out = out[: max_chars - 1] + "…"
    return out or (raw[:max_chars] if raw else "")


def _wrap_two_lines(text: str, font, draw: ImageDraw.ImageDraw, max_w: int) -> list[str]:
    """Wrap text into at most 2 clean lines fitting within max_w pixels."""
    if draw.textlength(text, font=font) <= max_w:
        return [text]
    line1 = ""
    idx = 0
    for i, ch in enumerate(text):
        if draw.textlength(line1 + ch, font=font) <= max_w:
            line1 += ch
            idx = i + 1
        else:
            break
    rest = text[idx:].strip()
    if not rest:
        return [line1]
    line2 = ""
    for ch in rest:
        if draw.textlength(line2 + ch + "…", font=font) <= max_w:
            line2 += ch
        else:
            line2 += "…"
            break
    return [line1, line2]


def _make_tone_pcm(notes: list[tuple[float, float]], volume: float = 0.28) -> bytes:
    """Synthesize pleasant soft chime tones as 16kHz S16LE mono PCM."""
    sr = 16000
    samples = []
    for freq, dur_s in notes:
        n = int(sr * dur_s)
        fade = max(1, int(sr * 0.015))
        for i in range(n):
            env = 1.0
            if i < fade:
                env = i / fade
            elif i > n - fade:
                env = (n - i) / fade
            val = math.sin(2.0 * math.pi * freq * i / sr) * volume * env
            samples.append(int(max(-32767, min(32767, val * 32767))))
    return struct.pack(f"<{len(samples)}h", *samples)


CHIME_CORRECT = _make_tone_pcm([(659.25, 0.09), (880.0, 0.14)], volume=0.25)
CHIME_WRONG = _make_tone_pcm([(260.0, 0.12), (210.0, 0.16)], volume=0.25)


class VocabDatabase:
    def __init__(self) -> None:
        self.books: list[dict] = []
        self.packs: dict[str, list[dict]] = {}
        self._loaded = False

    def ensure_loaded(self) -> None:
        if self._loaded:
            return
        if not VOCAB_DB_PATH.exists():
            raise FileNotFoundError(f"Missing vocab_db.json at {VOCAB_DB_PATH}")
        data = json.loads(VOCAB_DB_PATH.read_text(encoding="utf-8"))
        self.books = data.get("books", [])
        self.packs = data.get("packs", {})
        self._loaded = True
        logger.info(
            "Loaded vocab_db: %s",
            ", ".join(f"{b['name']}({b['count']})" for b in self.books),
        )


_vocab_db = VocabDatabase()


class GameStreamer:
    """Native 800x480 big-font touch vocabulary trainer for Zhiban 1X (GS705B).

    Replaces headless browser streaming with zero-latency Pillow rendering,
    5 complete wordbooks (初中/高中3500/四级/六级/考研 + 错词本), and real speech audio.
    """

    # Hitboxes (x0, y0, x1, y1)
    BTN_BOOK = (18, 10, 260, 58)
    BTN_SPEAK = (662, 10, 782, 58)
    ZONE_WORD = (20, 68, 780, 236)
    OPTION_BOXES = [
        (20, 248, 392, 348),   # A
        (408, 248, 780, 348),  # B
        (20, 364, 392, 464),   # C
        (408, 364, 780, 464),  # D
    ]

    def __init__(
        self,
        send_binary: Callable[[bytes], Awaitable[None]],
        game_url: Optional[str] = None,
        jpeg_quality: int = 82,
        *,
        reserve_bytes: Callable[[int], bool] | None = None,
        reserve_tts: Callable[[], bool] | None = None,
        on_limit: Callable[[], Awaitable[None]] | None = None,
        on_review_complete: Callable[[], Awaitable[None]] | None = None,
        today: Callable[[], date] = date.today,
        scheduled_review: bool = False,
    ):
        self._send_binary = send_binary
        self._reserve_bytes = reserve_bytes
        self._reserve_tts = reserve_tts
        self._on_limit = on_limit
        self._on_review_complete = on_review_complete
        self._today = today
        self._scheduled_review = scheduled_review
        self._schedule: dict[str, dict] = {}
        self._jpeg_quality = jpeg_quality
        self._running = False

        # Progress state
        self._book_id = "gk"  # Default: 高中3500
        self._mastered: dict[str, set[str]] = {}
        self._wrong_list: list[dict] = []  # [{"w", "m", "p", "s"}]
        self._review_queue: list[dict] = []  # Re-test wrong words soon
        self._streak = 0
        self._best_streak = 0

        # Current question state
        self._current_word: Optional[dict] = None
        self._options: list[dict] = []
        self._correct_idx = 0
        self._selected_idx = -1
        self._locked = False
        self._is_review_card = False

        # Fonts (cached)
        self._f_top = _load_font(24, bold=True)
        self._f_meta = _load_font(21, bold=False)
        self._f_word_lg = _load_font(68, bold=True)
        self._f_word_md = _load_font(54, bold=True)
        self._f_word_sm = _load_font(42, bold=True)
        self._f_phon = _ipa_font(26)
        self.backend_label = ""
        self._f_opt = _load_font(27, bold=True)
        self._f_badge = _load_font(22, bold=True)

        self._audio_task: Optional[asyncio.Task] = None
        self._next_task: Optional[asyncio.Task] = None
        self._speech_cache: dict[str, bytes] = {}

    @property
    def is_running(self) -> bool:
        return self._running

    def _load_progress(self) -> None:
        if not PROGRESS_PATH.exists():
            return
        try:
            d = json.loads(PROGRESS_PATH.read_text(encoding="utf-8"))
            self._book_id = d.get("book_id", "gk")
            self._mastered = {k: set(v) for k, v in d.get("mastered", {}).items()}
            self._wrong_list = d.get("wrong_list", [])
            self._schedule = d.get("review_schedule", {})
            self._best_streak = int(d.get("best_streak", 0))
        except Exception as e:
            logger.debug("Failed to load vocab_progress.json: %s", e)

    def _save_progress(self) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            payload = {
                "book_id": self._book_id,
                "mastered": {k: sorted(v) for k, v in self._mastered.items()},
                "wrong_list": self._wrong_list[-300:],
                "review_schedule": {w["w"]: self._schedule[w["w"]] for w in self._wrong_list[-300:]
                                    if w["w"] in self._schedule},
                "best_streak": self._best_streak,
            }
            tmp = PROGRESS_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(PROGRESS_PATH)
        except Exception as e:
            logger.debug("Failed to save vocab_progress.json: %s", e)

    def _book_cycle_ids(self) -> list[str]:
        ids = [b["id"] for b in _vocab_db.books]
        if self._wrong_list:
            ids.append("wrong")
        return ids

    def _current_book_name(self) -> str:
        if self._scheduled_review:
            return f"到期错词({len(self._current_pool())})"
        if self._book_id == "wrong":
            return f"错词本({len(self._wrong_list)})"
        for b in _vocab_db.books:
            if b["id"] == self._book_id:
                return b["name"]
        return "高中3500"

    def _current_pool(self) -> list[dict]:
        if self._scheduled_review:
            return due_words(self._wrong_list, self._schedule, self._today())
        if self._book_id == "wrong":
            if self._wrong_list:
                return self._wrong_list
            self._book_id = "gk"
        return _vocab_db.packs.get(self._book_id) or _vocab_db.packs.get("gk", [])

    async def start(self) -> None:
        if self._running:
            return
        _vocab_db.ensure_loaded()
        self._load_progress()
        self._running = True
        self._streak = 0
        logger.info("Native Big-Font Vocab Trainer started (book=%s)", self._book_id)
        await self._next_question()

    async def stop(self) -> None:
        self._running = False
        for t in (self._audio_task, self._next_task):
            if t and t is not asyncio.current_task() and not t.done():
                t.cancel()
        self._audio_task = None
        self._next_task = None
        self._save_progress()
        logger.info("Native Big-Font Vocab Trainer stopped")

    async def _next_question(self) -> None:
        if not self._running:
            return
        pool = self._current_pool()
        if not pool and self._scheduled_review:
            if self._on_review_complete:
                await self._on_review_complete()
            return
        if not pool:
            pool = _vocab_db.packs.get("gk", [])

        self._selected_idx = -1
        self._locked = False
        self._is_review_card = False

        # Re-test a recent wrong word every few questions
        if not self._scheduled_review and self._book_id != "wrong" and self._review_queue and random.random() < 0.35:
            word = self._review_queue.pop(0)
            self._is_review_card = True
        else:
            mastered_set = set() if self._scheduled_review else self._mastered.get(self._book_id, set())
            unlearned = [w for w in pool if w["w"] not in mastered_set]
            candidates = unlearned if unlearned else pool
            word = random.choice(candidates)

        # Pick 3 distinct distractors from the current book (or gk fallback)
        distractor_pool = pool if len(pool) >= 4 else _vocab_db.packs.get("gk", [])
        distractors: list[dict] = []
        if not distractor_pool:
            distractor_pool = pool
        used_words = {word["w"].lower()}
        used_meanings = {_shorten_meaning(word["m"])}
        attempts = 0
        while len(distractors) < 3 and attempts < 60:
            attempts += 1
            cand = random.choice(distractor_pool)
            cw = cand["w"].lower()
            cm = _shorten_meaning(cand["m"])
            if cw not in used_words and cm not in used_meanings:
                used_words.add(cw)
                used_meanings.add(cm)
                distractors.append(cand)

        opts = [word] + distractors
        random.shuffle(opts)
        self._current_word = word
        self._options = opts
        self._correct_idx = opts.index(word)

        if await self._push_frame():
            self._speak_current_word()

    def _speak_current_word(self) -> None:
        if not self._current_word or not self._running:
            return
        if self._audio_task and not self._audio_task.done():
            self._audio_task.cancel()
        word_copy = dict(self._current_word)
        self._audio_task = asyncio.create_task(self._play_word_audio(word_copy))

    async def _play_word_audio(self, word: dict) -> None:
        try:
            key = word["w"].lower()
            pcm = self._speech_cache.get(key)

            if pcm is None:
                speech_id = word.get("s")
                if isinstance(speech_id, str) and SPEECH_ID.fullmatch(speech_id):
                    path = (SPEECH_DIR / f"{speech_id}.ogg").resolve()
                    if path.parent == SPEECH_DIR.resolve() and path.is_file():
                        pcm = await self._decode_audio_to_pcm(str(path))
                if not pcm and (self._reserve_tts is None or self._reserve_tts()):
                    async with asyncio.timeout(15):
                        pcm = await self._tts_fallback_pcm(word["w"][:100])

                if pcm:
                    if len(self._speech_cache) > 120:
                        self._speech_cache.pop(next(iter(self._speech_cache)))
                    self._speech_cache[key] = pcm

            if pcm and self._running:
                await self._stream_pcm(pcm)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug("Word audio playback skipped: %s", e)

    async def _decode_audio_to_pcm(self, file_path: str) -> bytes:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            file_path,
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "-ac",
            "1",
            "-ar",
            "16000",
            "pipe:1",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            out, _ = await proc.communicate()
            return out or b""
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()

    async def _tts_fallback_pcm(self, text: str) -> bytes:
        try:
            import edge_tts

            comm = edge_tts.Communicate(text, voice="en-US-JennyNeural")
            mp3_buf = bytearray()
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    mp3_buf.extend(chunk["data"])
            if not mp3_buf:
                return b""
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                "pipe:0",
                "-f",
                "s16le",
                "-acodec",
                "pcm_s16le",
                "-ac",
                "1",
                "-ar",
                "16000",
                "pipe:1",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                out, _ = await proc.communicate(bytes(mp3_buf))
                return out or b""
            finally:
                if proc.returncode is None:
                    with suppress(ProcessLookupError):
                        proc.kill()
                    await proc.wait()
        except Exception:
            return b""

    def _allow_transfer(self, size: int) -> bool:
        if not self._running:
            return False
        if self._reserve_bytes is None or self._reserve_bytes(size):
            return True
        self._running = False
        if self._on_limit is not None:
            asyncio.create_task(self._on_limit())
        return False

    async def _stream_pcm(self, pcm: bytes) -> None:
        if not pcm or not self._allow_transfer(len(pcm)):
            return
        chunk_size = 3200  # 100ms chunks
        for off in range(0, len(pcm), chunk_size):
            if not self._running:
                return
            await self._send_binary(pcm[off : off + chunk_size])
            await asyncio.sleep(0.02)

    @staticmethod
    def _in_box(x: int, y: int, box: tuple[int, int, int, int]) -> bool:
        return box[0] <= x <= box[2] and box[1] <= y <= box[3]

    async def handle_touch(self, x: int, y: int) -> None:
        if not self._running:
            return
        logger.info("Vocab touch: (%d, %d)", x, y)

        # 1. Switch wordbook button (top-left)
        if self._in_box(x, y, self.BTN_BOOK):
            if self._scheduled_review:
                return
            if self._next_task and not self._next_task.done():
                self._next_task.cancel()
            cycle = self._book_cycle_ids()
            idx = cycle.index(self._book_id) if self._book_id in cycle else -1
            self._book_id = cycle[(idx + 1) % len(cycle)]
            self._streak = 0
            self._save_progress()
            await self._next_question()
            return

        # 2. Replay pronunciation (top-right speaker button or word card area)
        if self._in_box(x, y, self.BTN_SPEAK) or self._in_box(x, y, self.ZONE_WORD):
            self._speak_current_word()
            return

        # 3. 2x2 answer option cards
        if self._locked:
            return
        for idx, box in enumerate(self.OPTION_BOXES):
            if idx < len(self._options) and self._in_box(x, y, box):
                await self._select_option(idx)
                return

    async def _select_option(self, idx: int) -> None:
        self._locked = True
        self._selected_idx = idx
        correct = idx == self._correct_idx
        word = self._current_word

        if correct and word:
            self._streak += 1
            if self._streak > self._best_streak:
                self._best_streak = self._streak
            if self._book_id == "wrong" or self._scheduled_review:
                review = next_review(self._today(), self._schedule.get(word["w"]), correct=True)
                if review is None:
                    self._wrong_list = [w for w in self._wrong_list if w["w"] != word["w"]]
                    self._schedule.pop(word["w"], None)
                else:
                    self._schedule[word["w"]] = review
            else:
                self._mastered.setdefault(self._book_id, set()).add(word["w"])
            self._save_progress()
            if not await self._push_frame():
                return
            asyncio.create_task(self._stream_pcm(CHIME_CORRECT))
            delay_s = 0.65
        else:
            self._streak = 0
            if word:
                if not any(w["w"] == word["w"] for w in self._wrong_list):
                    self._wrong_list.append(word)
                self._schedule[word["w"]] = next_review(self._today(), None, correct=False)
                if not any(w["w"] == word["w"] for w in self._review_queue):
                    self._review_queue.append(word)
                self._save_progress()
            if not await self._push_frame():
                return
            asyncio.create_task(self._stream_pcm(CHIME_WRONG))
            delay_s = 1.65

        async def _advance() -> None:
            try:
                await asyncio.sleep(delay_s)
                if self._running:
                    await self._next_question()
            except asyncio.CancelledError:
                pass

        self._next_task = asyncio.create_task(_advance())

    def _render_jpeg(self) -> bytes:
        img = Image.new("RGB", (SCREEN_W, SCREEN_H), (10, 15, 28))
        draw = ImageDraw.Draw(img)

        # --- Top Bar ---
        # Book switcher pill
        draw.rounded_rectangle(self.BTN_BOOK, radius=14, fill=(24, 38, 64), outline=(56, 189, 248), width=2)
        book_label = f"{self._current_book_name()}"
        bx0, by0, bx1, by1 = self.BTN_BOOK
        if not self._scheduled_review:
            draw.polygon([(bx1-24,31),(bx1-12,31),(bx1-18,38)], fill=(240,249,255))
        draw.text(((bx0 + bx1) / 2, (by0 + by1) / 2), book_label, font=self._f_top, fill=(240, 249, 255), anchor="mm")

        # Progress & Streak
        pool_len = len(self._current_pool())
        mastered_n = len(self._mastered.get(self._book_id, set())) if self._book_id != "wrong" else 0
        if self._scheduled_review or self._book_id == "wrong":
            stat_txt = f"待复习 {pool_len} 词  ·  连击 {self._streak}"
        else:
            stat_txt = f"已掌握 {mastered_n}/{pool_len}  ·  连击 {self._streak}"
        draw.text((462, 34), stat_txt, font=self._f_meta, fill=(148, 163, 184), anchor="mm")

        # Replay audio button
        draw.rounded_rectangle(self.BTN_SPEAK, radius=14, fill=(20, 34, 56), outline=(51, 65, 85), width=2)
        sx0, sy0, sx1, sy1 = self.BTN_SPEAK
        draw.text(((sx0 + sx1) / 2, (sy0 + sy1) / 2), "朗读", font=self._f_top, fill=(125, 211, 252), anchor="mm")

        # --- Center Word Stage ---
        draw.rounded_rectangle(self.ZONE_WORD, radius=20, fill=(16, 25, 44), outline=(30, 48, 78), width=2)
        if self._current_word:
            w_text = self._current_word["w"]
            # Adaptive font size so long words never clip
            font_w = self._f_word_lg
            if draw.textlength(w_text, font=font_w) > 720:
                font_w = self._f_word_md
            if draw.textlength(w_text, font=font_w) > 720:
                font_w = self._f_word_sm

            draw.text((400, 134), w_text, font=font_w, fill=(255, 255, 255), anchor="mm")

            phon = _clean_ipa(self._current_word.get("p"))
            label = "错词重考" if self._is_review_card else ""
            if not phon and not label:
                label = "点击单词区域可重播发音"
            ipa = f"/{phon}/" if phon else ""
            col = (251, 146, 60) if self._is_review_card else (56, 189, 248)
            font = self._f_phon
            extra = draw.textlength(label, font=self._f_meta) + (14 if label and ipa else 0)
            width = draw.textlength(ipa, font=font)
            if width + extra > 740:
                font = _ipa_font(max(12, int(26 * (740-extra)/width)))
                width = draw.textlength(ipa, font=font)
            x = (800 - width - extra)/2
            if ipa:
                draw.text((x,202), ipa, font=font, fill=col, anchor="lm")
            if label:
                draw.text((800-x,202), label, font=self._f_meta, fill=col, anchor="rm")
            if self.backend_label:
                draw.text((775,76), self.backend_label, font=self._f_meta, fill=col, anchor="rt")

        # --- Bottom 2x2 Big Option Cards ---
        letters = ["A", "B", "C", "D"]
        for i, box in enumerate(self.OPTION_BOXES):
            x0, y0, x1, y1 = box
            fill = (22, 34, 56)
            outline = (45, 66, 99)
            badge_bg = (36, 54, 86)
            badge_fg = (148, 163, 184)
            text_fg = (241, 245, 249)

            if self._selected_idx >= 0:
                if i == self._correct_idx:
                    fill = (16, 128, 86)
                    outline = (52, 211, 153)
                    badge_bg = (6, 95, 70)
                    badge_fg = (255, 255, 255)
                    text_fg = (255, 255, 255)
                elif i == self._selected_idx:
                    fill = (185, 28, 28)
                    outline = (248, 113, 113)
                    badge_bg = (127, 29, 29)
                    badge_fg = (255, 255, 255)
                    text_fg = (255, 255, 255)

            draw.rounded_rectangle(box, radius=18, fill=fill, outline=outline, width=3)

            # Left letter badge (A/B/C/D)
            bx = x0 + 16
            by = (y0 + y1) // 2 - 20
            draw.rounded_rectangle((bx, by, bx + 40, by + 40), radius=10, fill=badge_bg)
            draw.text((bx + 20, by + 20), letters[i], font=self._f_badge, fill=badge_fg, anchor="mm")

            # Meaning text (max 2 big lines)
            if i < len(self._options):
                meaning = _shorten_meaning(self._options[i]["m"], max_chars=22)
                lines = _wrap_two_lines(meaning, self._f_opt, draw, max_w=(x1 - x0 - 82))
                tx = x0 + 70
                cy = (y0 + y1) / 2
                if len(lines) == 1:
                    draw.text((tx, cy), lines[0], font=self._f_opt, fill=text_fg, anchor="lm")
                else:
                    draw.text((tx, cy - 17), lines[0], font=self._f_opt, fill=text_fg, anchor="lm")
                    draw.text((tx, cy + 17), lines[1], font=self._f_opt, fill=text_fg, anchor="lm")

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=self._jpeg_quality, subsampling=0)
        return buf.getvalue()

    async def _push_frame(self) -> bool:
        if not self._running:
            return False
        frame = GAME_FRAME_MAGIC + self._render_jpeg()
        if not self._allow_transfer(len(frame)):
            return False
        await self._send_binary(frame)
        return True
