import asyncio
import ctypes
import json
import logging
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime
from tkinter import simpledialog
from typing import Dict, List, Optional, Set

import numpy as np
import pystray
import requests
import sounddevice as sd
from livekit import rtc
from PIL import Image, ImageDraw

# Windowsの高DPI強制スケーリング（ぼやけ）を無効化し、ドットバイドット描画を有効にする
if sys.platform.startswith("win"):
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

APP_NAME = "QSO One Beacon Dashboard"
API_BASE = "https://qso1.net/api/beacon/w"
SAMPLERATE = 48000
CHANNELS = 1
BLOCKSIZE = 480

HEADERS = {
    "Origin": "https://qso1.net",
    "Referer": "https://qso1.net/beacon",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
}

OFF_SLUG = "__OFF__"
QRZ_URL = "https://www.qrz.com/db/JL1LBI"

DEFAULT_JP_ROOMS = [
    ("place-c-jp", "Japan"),
    ("r-7bad2a17", "Japan-X"),
    ("r-d8ec56c3", "JP-Izumo_Room"),
    ("r-c37428b9", "JP-Kochi"),
]

DEFAULT_SLOTS = [
    "place-c-jp",   # 1ch: Japan
    "r-7bad2a17",   # 2ch: Japan-X
    "r-d8ec56c3",   # 3ch: JP-Izumo_Room
    "r-c37428b9",   # 4ch: JP-Kochi
    OFF_SLUG,       # 5ch: OFF
    OFF_SLUG,       # 6ch: OFF
]

# レトロTUI カラーパレット
C_BG = "#070B0E"
C_PANEL_BG = "#0B1015"
C_HEADER_BG = "#101820"
C_BORDER_OFF = "#222E3A"
C_BORDER_RX = "#1D6B3C"
C_BORDER_WAIT = "#8A6D1B"
C_BORDER_ERR = "#8E2626"
C_BORDER_TX_A = "#FF8C00"
C_BORDER_TX_B = "#FF3B00"

C_TXT = "#D0DCE5"
C_MUTED = "#5A6B7A"
C_GREEN = "#39D353"
C_YELLOW = "#E3B341"
C_CYAN = "#39C5CF"
C_ORANGE = "#FF8C00"
C_RED = "#F85149"
C_BTN_BG = "#16202A"
C_BTN_HOVER = "#233342"
C_CREDIT = "#3E4A56"
C_CREDIT_HOVER = "#6E8092"

LANG_ORDER = ["ja", "en", "fr"]
I18N = {
    "ja": {
        "live": "接続中",
        "idle": "待機中",
        "conn_all": "一括接続",
        "disc_all": "全切断",
        "mute_all": "全ミュート",
        "watch": "監視局",
        "top": "最前面",
        "tray": "トレイ",
        "last_heard": "LAST HEARD (直近の発話履歴)",
        "alert_prefix": "在籍通知",
        "watch_prompt": "監視するコールサインをカンマ区切りで入力してください\n(-WEB 等が付いた局も自動で一致します / 例: JL1LBI, JA1ABC)",
        "tray_show": "ウィンドウを表示",
        "tray_mute": "一括ミュート",
        "tray_top": "常に前面",
        "tray_quit": "終了",
    },
    "en": {
        "live": "ONLINE",
        "idle": "IDLE",
        "conn_all": "CONN ALL",
        "disc_all": "DISC ALL",
        "mute_all": "MUTE ALL",
        "watch": "WATCH",
        "top": "TOP",
        "tray": "TRAY",
        "last_heard": "LAST HEARD TIMELINE",
        "alert_prefix": "ALERT",
        "watch_prompt": "Enter callsigns to watch (comma-separated)\n(Suffixes like -WEB match automatically / e.g. JL1LBI, JA1ABC)",
        "tray_show": "Show Window",
        "tray_mute": "Mute All",
        "tray_top": "Always on Top",
        "tray_quit": "Quit",
    },
    "fr": {
        "live": "EN LIGNE",
        "idle": "VEILLE",
        "conn_all": "CONN TOUT",
        "disc_all": "DÉCONN",
        "mute_all": "MUET TOUT",
        "watch": "VEILLE",
        "top": "DESSUS",
        "tray": "BARRE",
        "last_heard": "DERNIERS ENTENDUS (LAST HEARD)",
        "alert_prefix": "ALERTE",
        "watch_prompt": "Indicatifs à surveiller (séparés par virgule)\n(Les suffixes comme -WEB correspondent automatiquement)",
        "tray_show": "Afficher",
        "tray_mute": "Tout couper",
        "tray_top": "Toujours au premier plan",
        "tray_quit": "Quitter",
    },
}


def sanitize_tui_text(text: str) -> str:
    """国旗絵文字などMS Gothicの等幅ドットを崩す絵文字を除去して整える"""
    cleaned = re.sub(r"[\U00010000-\U0010ffff]", "", text)
    return " ".join(cleaned.split()) or text


def base_callsign(call: str) -> str:
    """'-WEB' や '/P' などのサフィックスを取り除いたベースコールサインを返す"""
    return re.split(r"[-/]", call.strip().upper(), maxsplit=1)[0]


def is_call_matched(identity: str, watch_calls: Set[str]) -> bool:
    """完全一致に加え、-WEB 等のサフィックス付き局もベースコールサインで一致判定する"""
    ident_u = identity.strip().upper()
    if not ident_u or not watch_calls:
        return False
    if ident_u in watch_calls:
        return True
    ident_base = base_callsign(ident_u)
    for w in watch_calls:
        if ident_base == base_callsign(w):
            return True
    return False


def get_room_web_url(slug: str) -> str:
    if not slug or slug == OFF_SLUG:
        return "https://qso1.net/beacon"
    if slug.startswith("r-"):
        return f"https://qso1.net/beacon/r/{slug}"
    return f"https://qso1.net/beacon?room={slug}"


def get_config_path() -> str:
    base = os.getenv("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    cfg_dir = os.path.join(base, "qso1-beacon-dashboard")
    os.makedirs(cfg_dir, exist_ok=True)
    return os.path.join(cfg_dir, "config.json")


def _get_legacy_config_path() -> str:
    base = os.getenv("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "qso1-tui-watch", "config.json")


def load_config() -> dict:
    cfg = {
        "lang": "ja",
        "font_px": 12,
        "topmost": False,
        "global_muted": False,
        "watch_calls": [],
        "slots": [
            {"slug": s, "enabled": (s != OFF_SLUG), "muted": False}
            for s in DEFAULT_SLOTS
        ],
    }
    path = get_config_path()
    legacy_path = _get_legacy_config_path()

    # 新設定がまだない場合は旧設定から監視局・言語等を引き継ぐ（スロットは新デフォルトを使用）
    target_path = path if os.path.exists(path) else (legacy_path if os.path.exists(legacy_path) else None)
    is_new_from_legacy = (not os.path.exists(path)) and (target_path == legacy_path)

    if target_path:
        try:
            with open(target_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                if data.get("lang") in I18N:
                    cfg["lang"] = data["lang"]
                if data.get("font_px") in (12, 14, 16):
                    cfg["font_px"] = data["font_px"]
                if isinstance(data.get("topmost"), bool):
                    cfg["topmost"] = data["topmost"]
                if isinstance(data.get("global_muted"), bool):
                    cfg["global_muted"] = data["global_muted"]
                if isinstance(data.get("watch_calls"), list):
                    cfg["watch_calls"] = [
                        str(c).strip().upper()
                        for c in data["watch_calls"]
                        if str(c).strip()
                    ]
                if not is_new_from_legacy and isinstance(data.get("slots"), list) and len(data["slots"]) == 6:
                    cfg["slots"] = data["slots"]
        except Exception:
            pass
    return cfg


def save_config(cfg: dict) -> None:
    try:
        with open(get_config_path(), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def create_tray_image() -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rectangle(
        (2, 2, 61, 61), fill=(7, 11, 14, 255), outline=(57, 211, 83, 255), width=4
    )
    d.arc((14, 12, 50, 48), start=215, end=325, fill=(255, 140, 0, 255), width=4)
    d.ellipse((28, 28, 36, 36), fill=(208, 220, 229, 255))
    d.line((32, 34, 32, 50), fill=(208, 220, 229, 255), width=4)
    return img


@dataclass
class ParticipantInfo:
    identity: str
    has_mic: bool = False
    is_speaking: bool = False
    quality_level: int = -1


@dataclass
class PaneState:
    index: int
    slug: str = OFF_SLUG
    room_name: str = "-- OFF --"
    enabled: bool = False
    muted: bool = False
    status: str = "OFF"  # OFF, WAIT, RX, ERR
    callsigns: Dict[str, ParticipantInfo] = field(default_factory=dict)
    listener_count: int = 0
    active_speakers: List[str] = field(default_factory=list)
    scroll_offset: int = 0


def quality_to_level(q) -> int:
    try:
        if q == rtc.ConnectionQuality.QUALITY_EXCELLENT:
            return 3
        if q == rtc.ConnectionQuality.QUALITY_GOOD:
            return 2
        if q == rtc.ConnectionQuality.QUALITY_POOR:
            return 1
        if q == rtc.ConnectionQuality.QUALITY_LOST:
            return 0
    except Exception:
        pass
    val = int(q) if isinstance(q, int) else -1
    if val >= 2:
        return 3
    if val == 1:
        return 2
    if val == 0:
        return 1
    return -1


class AudioBuffer:
    def __init__(self, blocksize: int = BLOCKSIZE):
        self.blocksize = blocksize
        self.buffer = np.array([], dtype=np.int16)

    def add_frame(self, frame_data: np.ndarray) -> None:
        if len(self.buffer) == 0:
            self.buffer = frame_data
        else:
            self.buffer = np.concatenate([self.buffer, frame_data])

    def get_chunk(self) -> np.ndarray:
        if len(self.buffer) >= self.blocksize:
            chunk = self.buffer[: self.blocksize]
            self.buffer = self.buffer[self.blocksize :]
            return chunk
        chunk = np.zeros(self.blocksize, dtype=np.int16)
        if len(self.buffer) > 0:
            n = len(self.buffer)
            chunk[:n] = self.buffer
            self.buffer = np.array([], dtype=np.int16)
        return chunk


class _FrameAdapter:
    def __init__(self, audio_stream: rtc.AudioStream):
        self._stream = audio_stream

    def __aiter__(self):
        return self

    async def __anext__(self) -> rtc.AudioFrame:
        event = await self._stream.__anext__()
        return event.frame

    async def aclose(self) -> None:
        await self._stream.aclose()


def build_local_catalog(extra_slugs: List[str]) -> List[dict]:
    room_map: Dict[str, dict] = {
        slug: {"slug": slug, "name": name, "listeners": None, "is_jp": True}
        for slug, name in DEFAULT_JP_ROOMS
    }
    for s in extra_slugs:
        if s and s != OFF_SLUG and s not in room_map:
            room_map[s] = {"slug": s, "name": s, "listeners": None, "is_jp": False}
    return list(room_map.values())


def fetch_rooms_catalog(extra_slugs: List[str]) -> List[dict]:
    room_map: Dict[str, dict] = {
        r["slug"]: r for r in build_local_catalog(extra_slugs)
    }

    try:
        resp = requests.get(f"{API_BASE}/rooms/active?limit=50", headers=HEADERS, timeout=8)
        resp.raise_for_status()
        for r in resp.json().get("rooms", []):
            slug = r["slug"]
            name = sanitize_tui_text(r.get("name", slug))
            place = r.get("place") or {}
            is_jp = (
                slug in {x[0] for x in DEFAULT_JP_ROOMS}
                or place.get("country_code") == "JP"
                or "japan" in name.lower()
                or name.upper().startswith("JP")
            )
            room_map[slug] = {
                "slug": slug,
                "name": name,
                "listeners": r.get("listeners", 0),
                "is_jp": is_jp,
            }
    except Exception:
        pass

    return sorted(
        room_map.values(),
        key=lambda x: (
            0 if x["is_jp"] else 1,
            -(x["listeners"] if x["listeners"] is not None else -1),
            x["name"],
        ),
    )


def fetch_listen_token(room_slug: str) -> dict:
    resp = requests.post(
        f"{API_BASE}/token",
        json={"room": room_slug, "listen_only": True},
        headers=HEADERS,
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()


class SixPaneEngine:
    def __init__(self, ui_queue: queue.Queue, global_muted: bool = False):
        self.ui_queue = ui_queue
        self.global_muted = global_muted
        self.loop = asyncio.new_event_loop()
        self.connect_lock: Optional[asyncio.Lock] = None
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()

        self.mixer: Optional[rtc.AudioMixer] = None
        self.audio_queue: Optional[queue.Queue] = None
        self.sd_stream: Optional[sd.OutputStream] = None
        self.pump_task: Optional[asyncio.Task] = None

        self.slot_tasks: Dict[int, asyncio.Task] = {}
        self.slot_muted: Dict[int, bool] = {i: False for i in range(6)}
        self.slot_mute_cbs: Dict[int, callable] = {}
        self._audio_started = False

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.connect_lock = asyncio.Lock()
        self.loop.run_forever()

    def _emit(self, kind: str, *args) -> None:
        self.ui_queue.put((kind, *args))

    def set_global_muted(self, muted: bool) -> None:
        self.global_muted = muted

    def set_slot_muted(self, idx: int, muted: bool) -> None:
        self.slot_muted[idx] = muted
        cb = self.slot_mute_cbs.get(idx)
        if cb is not None:
            self.loop.call_soon_threadsafe(cb, muted)

    def refresh_catalog(self, extra_slugs: List[str]) -> None:
        asyncio.run_coroutine_threadsafe(self._refresh_catalog(extra_slugs), self.loop)

    async def _refresh_catalog(self, extra_slugs: List[str]) -> None:
        catalog = await asyncio.to_thread(fetch_rooms_catalog, extra_slugs)
        self._emit("catalog_updated", catalog)

    def start_slot(self, idx: int, slug: str, muted: bool) -> None:
        self.slot_muted[idx] = muted
        asyncio.run_coroutine_threadsafe(self._start_slot(idx, slug), self.loop)

    def stop_slot(self, idx: int) -> None:
        asyncio.run_coroutine_threadsafe(self._stop_slot(idx), self.loop)

    def stop_all(self) -> None:
        asyncio.run_coroutine_threadsafe(self._stop_all(), self.loop)

    def shutdown(self) -> None:
        fut = asyncio.run_coroutine_threadsafe(self._stop_all(), self.loop)
        try:
            fut.result(timeout=5)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)

    async def _ensure_audio_pipeline(self) -> None:
        if self._audio_started:
            return
        self._audio_started = True
        self.audio_queue = queue.Queue(maxsize=60)
        buf = AudioBuffer(BLOCKSIZE)
        aq = self.audio_queue
        zero_chunk = np.zeros((BLOCKSIZE, 1), dtype=np.int16)

        def sd_callback(outdata, frames, time_info, status):
            while not aq.empty():
                try:
                    buf.add_frame(aq.get_nowait())
                except queue.Empty:
                    break
            chunk = buf.get_chunk()
            if self.global_muted:
                outdata[:] = zero_chunk
            else:
                outdata[:] = chunk.reshape(-1, 1)

        self.sd_stream = sd.OutputStream(
            samplerate=SAMPLERATE,
            channels=CHANNELS,
            blocksize=BLOCKSIZE,
            dtype="int16",
            callback=sd_callback,
            latency="low",
        )
        self.sd_stream.start()
        self.mixer = rtc.AudioMixer(
            sample_rate=SAMPLERATE, num_channels=CHANNELS, blocksize=BLOCKSIZE
        )
        self.pump_task = asyncio.create_task(self._pump_audio())

    async def _teardown_audio_pipeline(self) -> None:
        if not self._audio_started:
            return
        self._audio_started = False
        if self.pump_task is not None:
            self.pump_task.cancel()
            try:
                await self.pump_task
            except asyncio.CancelledError:
                pass
            self.pump_task = None
        if self.mixer is not None:
            await self.mixer.aclose()
            self.mixer = None
        if self.sd_stream is not None:
            try:
                self.sd_stream.stop()
                self.sd_stream.close()
            except Exception:
                pass
            self.sd_stream = None
        self.audio_queue = None

    async def _pump_audio(self) -> None:
        assert self.mixer is not None and self.audio_queue is not None
        async for mixed_frame in self.mixer:
            samples = np.frombuffer(mixed_frame.data, dtype=np.int16)
            try:
                self.audio_queue.put_nowait(samples)
            except queue.Full:
                try:
                    self.audio_queue.get_nowait()
                    self.audio_queue.put_nowait(samples)
                except queue.Empty:
                    pass

    async def _start_slot(self, idx: int, slug: str) -> None:
        await self._stop_slot(idx, teardown_if_empty=False)
        if not slug or slug == OFF_SLUG:
            return
        await self._ensure_audio_pipeline()
        self.slot_tasks[idx] = asyncio.create_task(self._run_slot(idx, slug))

    async def _stop_slot(self, idx: int, teardown_if_empty: bool = True) -> None:
        self.slot_mute_cbs.pop(idx, None)
        task = self.slot_tasks.pop(idx, None)
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._emit("pane_reset", idx, "OFF")
        if teardown_if_empty and not self.slot_tasks:
            await self._teardown_audio_pipeline()

    async def _stop_all(self) -> None:
        for idx in list(self.slot_tasks.keys()):
            await self._stop_slot(idx, teardown_if_empty=False)
        await self._teardown_audio_pipeline()

    async def _run_slot(self, idx: int, slug: str) -> None:
        assert self.connect_lock is not None
        while True:
            self._emit("pane_status", idx, "WAIT")
            room: Optional[rtc.Room] = None
            audio_tracks: Dict[str, rtc.Track] = {}
            adapters: Dict[str, _FrameAdapter] = {}
            disconnected_event = asyncio.Event()
            prev_speakers: Set[str] = set()

            def sync_audio_streams(is_muted: bool) -> None:
                if self.mixer is None:
                    return
                if is_muted:
                    for sid, adp in list(adapters.items()):
                        self.mixer.remove_stream(adp)
                        asyncio.create_task(adp.aclose())
                        adapters.pop(sid, None)
                else:
                    for sid, trk in list(audio_tracks.items()):
                        if sid not in adapters:
                            st = rtc.AudioStream.from_track(
                                track=trk, sample_rate=SAMPLERATE, num_channels=CHANNELS
                            )
                            adp = _FrameAdapter(st)
                            adapters[sid] = adp
                            self.mixer.add_stream(adp)

            self.slot_mute_cbs[idx] = sync_audio_streams

            try:
                token_info = await asyncio.to_thread(fetch_listen_token, slug)
                ws_url = token_info["url"]
                token = token_info["token"]
                room_name = sanitize_tui_text(token_info.get("room_name", slug))
                self._emit("pane_room_name", idx, room_name)

                async with self.connect_lock:
                    room = rtc.Room()

                    def is_mic_published(p: rtc.Participant) -> bool:
                        for pub in getattr(p, "track_publications", {}).values():
                            if pub.kind == rtc.TrackKind.KIND_AUDIO:
                                return True
                        return False

                    def push_roster_snapshot() -> None:
                        assert room is not None
                        calls: Dict[str, ParticipantInfo] = {}
                        listeners = 0
                        for p in room.remote_participants.values():
                            ident = p.identity
                            if ident.startswith("LISTENER-"):
                                listeners += 1
                            else:
                                calls[ident] = ParticipantInfo(
                                    identity=ident,
                                    has_mic=is_mic_published(p),
                                    is_speaking=(ident in prev_speakers),
                                )
                        self._emit("pane_roster", idx, calls, listeners)

                    @room.on("participant_connected")
                    def on_join(p: rtc.RemoteParticipant):
                        ident = p.identity
                        if not ident.startswith("LISTENER-"):
                            self._emit("participant_joined", idx, ident)
                        push_roster_snapshot()

                    @room.on("participant_disconnected")
                    def on_leave(p: rtc.RemoteParticipant):
                        push_roster_snapshot()

                    @room.on("track_published")
                    def on_pub(pub, p):
                        push_roster_snapshot()

                    @room.on("track_unpublished")
                    def on_unpub(pub, p):
                        push_roster_snapshot()

                    @room.on("track_subscribed")
                    def on_sub(track, pub, p):
                        if track.kind == rtc.TrackKind.KIND_AUDIO:
                            audio_tracks[track.sid] = track
                            if not self.slot_muted.get(idx, False) and self.mixer is not None:
                                if track.sid not in adapters:
                                    st = rtc.AudioStream.from_track(
                                        track=track, sample_rate=SAMPLERATE, num_channels=CHANNELS
                                    )
                                    adp = _FrameAdapter(st)
                                    adapters[track.sid] = adp
                                    self.mixer.add_stream(adp)

                    @room.on("track_unsubscribed")
                    def on_unsub(track, pub, p):
                        audio_tracks.pop(track.sid, None)
                        adp = adapters.pop(track.sid, None)
                        if adp is not None and self.mixer is not None:
                            self.mixer.remove_stream(adp)
                            asyncio.create_task(adp.aclose())

                    @room.on("active_speakers_changed")
                    def on_speakers(speakers):
                        nonlocal prev_speakers
                        curr = {
                            s.identity
                            for s in speakers
                            if not s.identity.startswith("LISTENER-")
                        }
                        newly_talking = curr - prev_speakers
                        prev_speakers = curr
                        self._emit("pane_speakers", idx, sorted(curr), sorted(newly_talking))

                    @room.on("connection_quality_changed")
                    def on_quality(p: rtc.Participant, quality):
                        if not p.identity.startswith("LISTENER-"):
                            self._emit("pane_quality", idx, p.identity, quality_to_level(quality))

                    @room.on("disconnected")
                    def on_disc(reason=None):
                        disconnected_event.set()

                    connect_task = asyncio.create_task(
                        room.connect(
                            ws_url, token, options=rtc.RoomOptions(auto_subscribe=True)
                        )
                    )
                    try:
                        await asyncio.shield(connect_task)
                    except asyncio.CancelledError:
                        try:
                            await connect_task
                        except Exception:
                            pass
                        raise

                    await asyncio.sleep(0.15)

                for p in room.remote_participants.values():
                    for pub in p.track_publications.values():
                        if (
                            pub.subscribed
                            and pub.track is not None
                            and pub.track.kind == rtc.TrackKind.KIND_AUDIO
                        ):
                            audio_tracks[pub.track.sid] = pub.track
                sync_audio_streams(self.slot_muted.get(idx, False))

                push_roster_snapshot()
                self._emit("pane_status", idx, "RX")
                await disconnected_event.wait()

            except asyncio.CancelledError:
                raise
            except Exception:
                self._emit("pane_reset", idx, "ERR")
            finally:
                for adp in list(adapters.values()):
                    if self.mixer is not None:
                        self.mixer.remove_stream(adp)
                    try:
                        await adp.aclose()
                    except Exception:
                        pass
                adapters.clear()
                audio_tracks.clear()
                if room is not None:
                    try:
                        await room.disconnect()
                    except Exception:
                        pass

            await asyncio.sleep(5)


class TuiDashboardApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(APP_NAME)
        self.root.configure(bg=C_BG)

        self.cfg = load_config()
        self.lang: str = self.cfg["lang"]
        self.font_px: int = self.cfg["font_px"]
        self.topmost: bool = self.cfg["topmost"]
        self.global_muted: bool = self.cfg["global_muted"]
        self.watch_calls: Set[str] = set(self.cfg["watch_calls"])

        self.panes: List[PaneState] = []
        for i in range(6):
            sc = self.cfg["slots"][i]
            slug = sc.get("slug", OFF_SLUG)
            self.panes.append(
                PaneState(
                    index=i,
                    slug=slug,
                    room_name=(slug if slug != OFF_SLUG else "-- OFF --"),
                    enabled=bool(sc.get("enabled", False)) and slug != OFF_SLUG,
                    muted=bool(sc.get("muted", False)),
                )
            )

        self.catalog: List[dict] = build_local_catalog([p.slug for p in self.panes])
        self._sync_pane_names_from_catalog()

        self.last_heard: List[dict] = []
        self.lh_scroll: int = 0
        self.alert_text: str = ""
        self.alert_until: float = 0.0
        self.notified_sessions: Set[tuple] = set()
        self.blink_phase: bool = False
        self._closing = False

        self.ui_queue: queue.Queue = queue.Queue()
        self.engine = SixPaneEngine(self.ui_queue, global_muted=self.global_muted)
        self.tray_icon: Optional[pystray.Icon] = None

        self._init_fonts()
        self._build_ui()
        self.root.attributes("-topmost", self.topmost)
        self._start_tray()

        extra = [p.slug for p in self.panes]
        self.engine.refresh_catalog(extra)

        for p in self.panes:
            if p.enabled and p.slug != OFF_SLUG:
                self.engine.start_slot(p.index, p.slug, p.muted)

        self.root.protocol("WM_DELETE_WINDOW", self._quit_app)
        self.root.after(50, self._poll_ui_queue)
        self.root.after(220, self._tick_blink)

    def _t(self, key: str) -> str:
        return I18N.get(self.lang, I18N["ja"]).get(key, key)

    def _save_cfg(self) -> None:
        self.cfg["lang"] = self.lang
        self.cfg["font_px"] = self.font_px
        self.cfg["topmost"] = self.topmost
        self.cfg["global_muted"] = self.global_muted
        self.cfg["watch_calls"] = sorted(self.watch_calls)
        self.cfg["slots"] = [
            {"slug": p.slug, "enabled": p.enabled, "muted": p.muted}
            for p in self.panes
        ]
        save_config(self.cfg)

    def _init_fonts(self) -> None:
        self.f_main = tkfont.Font(family="MS Gothic", size=-self.font_px)
        self.f_bold = tkfont.Font(family="MS Gothic", size=-self.font_px, weight="bold")
        self.f_small = tkfont.Font(family="Segoe UI", size=8)
        self.cw = max(6, self.f_main.measure("M"))
        self.lh = max(12, self.f_main.metrics("linespace") + 1)

    def _sync_pane_names_from_catalog(self) -> None:
        cmap = {r["slug"]: r["name"] for r in self.catalog}
        for p in self.panes:
            if p.slug == OFF_SLUG:
                p.room_name = "-- OFF --"
            elif p.slug in cmap:
                p.room_name = cmap[p.slug]

    def _build_ui(self) -> None:
        for w in self.root.winfo_children():
            w.destroy()
        self.root.geometry("")

        self.pane_chars = 27
        self.pane_w = self.pane_chars * self.cw + 14
        self.pane_h = self.lh * 29 + 16

        # 上部TUIコマンドバー
        top_bar = tk.Frame(self.root, bg=C_BG, padx=6, pady=4)
        top_bar.pack(fill="x")

        self.top_canvas = tk.Canvas(
            top_bar,
            height=self.lh + 8,
            bg=C_BG,
            highlightthickness=0,
        )
        self.top_canvas.pack(fill="x")
        self.top_canvas.bind("<Button-1>", self._on_top_click)
        self.top_canvas.bind("<Motion>", self._on_top_motion)
        self.top_canvas.bind("<Configure>", lambda e: self._redraw_top_bar())

        # 中央：縦型6ペイン（横6列）
        grid_frame = tk.Frame(self.root, bg=C_BG, padx=6)
        grid_frame.pack(fill="both", expand=True)

        self.pane_canvases: List[tk.Canvas] = []
        self.pane_hitboxes: List[List[tuple]] = [[] for _ in range(6)]
        self.top_hitboxes: List[tuple] = []

        for i in range(6):
            c = tk.Canvas(
                grid_frame,
                width=self.pane_w,
                height=self.pane_h,
                bg=C_PANEL_BG,
                highlightthickness=0,
            )
            c.grid(row=0, column=i, padx=(0 if i == 0 else 4, 0), sticky="nsew")
            c.bind("<Button-1>", lambda e, idx=i: self._on_pane_click(idx, e.x, e.y))
            c.bind("<Motion>", lambda e, idx=i: self._on_pane_motion(idx, e.x, e.y))
            c.bind("<MouseWheel>", lambda e, idx=i: self._on_pane_wheel(idx, e.delta))
            c.bind("<Configure>", lambda e, idx=i: self._redraw_pane(idx))
            grid_frame.grid_columnconfigure(i, weight=1)
            self.pane_canvases.append(c)
        grid_frame.grid_rowconfigure(0, weight=1)

        # 下段：Last Heard タイムラインペイン
        lh_frame = tk.Frame(self.root, bg=C_BG, padx=6)
        lh_frame.pack(fill="x", pady=(4, 2))

        self.lh_canvas = tk.Canvas(
            lh_frame,
            height=self.lh * 8 + 8,
            bg=C_PANEL_BG,
            highlightthickness=0,
        )
        self.lh_canvas.pack(fill="x")
        self.lh_canvas.bind("<MouseWheel>", self._on_lh_wheel)
        self.lh_canvas.bind("<Configure>", lambda e: self._redraw_last_heard())

        # 最下部右下：目立たない JL1LBi リンク
        footer = tk.Frame(self.root, bg=C_BG, padx=8)
        footer.pack(fill="x", pady=(0, 3))

        credit = tk.Label(
            footer,
            text="JL1LBi",
            bg=C_BG,
            fg=C_CREDIT,
            font=self.f_small,
            cursor="hand2",
        )
        credit.pack(side="right")
        credit.bind("<Button-1>", lambda e: webbrowser.open(QRZ_URL))
        credit.bind("<Enter>", lambda e: credit.config(fg=C_CREDIT_HOVER))
        credit.bind("<Leave>", lambda e: credit.config(fg=C_CREDIT))

        self.root.update_idletasks()
        self._redraw_all()

    def _draw_quality_bars(
        self, c: tk.Canvas, x: int, y_bottom: int, level: int, has_mic: bool
    ) -> None:
        bar_w = max(2, self.cw // 3)
        gap = 1
        heights = [
            max(2, self.lh // 5),
            max(4, self.lh // 3),
            max(6, (self.lh * 2) // 3),
            max(8, self.lh - 3),
        ]
        if level == 0:
            c.create_text(
                x,
                y_bottom - self.lh // 2,
                text="x",
                fill=C_RED,
                font=self.f_bold,
                anchor="w",
            )
            return

        for b in range(4):
            bx = x + b * (bar_w + gap)
            bh = heights[b]
            if level < 0:
                col = "#202A33" if has_mic else "#141A20"
                bh = 2
            elif b <= level:
                if level == 3:
                    col = C_GREEN
                elif level == 2:
                    col = C_YELLOW
                else:
                    col = C_ORANGE
            else:
                col = "#1D262F"
            c.create_rectangle(
                bx, y_bottom - bh, bx + bar_w, y_bottom, fill=col, outline=""
            )

    def _redraw_top_bar(self) -> None:
        c = self.top_canvas
        c.delete("all")
        self.top_hitboxes.clear()
        w = max(c.winfo_width(), self.pane_w * 6)
        h = self.lh + 8
        y_mid = h // 2

        any_rx = any(p.status == "RX" for p in self.panes)
        st_color = C_GREEN if any_rx else C_MUTED
        st_txt = f"{'●' if any_rx else '○'} {self._t('live') if any_rx else self._t('idle')}"

        x = 4
        c.create_text(
            x, y_mid, text=st_txt, fill=st_color, font=self.f_bold, anchor="w"
        )
        x += self.f_bold.measure(st_txt) + 14

        def add_btn(
            label: str, action: str, active: bool = False, active_col: str = C_ORANGE
        ):
            nonlocal x
            txt = f"[{label}]"
            tw = self.f_main.measure(txt) + 6
            bg = active_col if active else C_BTN_BG
            fg = "#000000" if active else C_TXT
            c.create_rectangle(x, 2, x + tw, h - 2, fill=bg, outline=C_BORDER_OFF)
            c.create_text(x + tw // 2, y_mid, text=txt, fill=fg, font=self.f_bold)
            self.top_hitboxes.append((x, 2, x + tw, h - 2, action))
            x += tw + 6

        add_btn(self._t("conn_all"), "conn_all")
        add_btn(self._t("disc_all"), "disc_all")
        add_btn(self._t("mute_all"), "mute_all", self.global_muted, C_RED)
        add_btn(
            f"{self._t('watch')}:{len(self.watch_calls)}",
            "watch",
            len(self.watch_calls) > 0,
            C_CYAN,
        )
        add_btn(self._t("top"), "top", self.topmost, C_ORANGE)
        add_btn(self._t("tray"), "tray")
        add_btn(f"{self.font_px}px", "font")
        add_btn(self.lang.upper(), "lang")

        if self.alert_text and time.time() < self.alert_until:
            acol = C_YELLOW if self.blink_phase else C_RED
            c.create_text(
                w - 4, y_mid, text=self.alert_text, fill=acol, font=self.f_bold, anchor="e"
            )

    def _redraw_pane(self, idx: int) -> None:
        c = self.pane_canvases[idx]
        c.delete("all")
        self.pane_hitboxes[idx].clear()

        p = self.panes[idx]
        w = max(c.winfo_width(), self.pane_w)
        h = max(c.winfo_height(), self.pane_h)

        is_talking = bool(p.active_speakers) and p.status == "RX"

        if is_talking:
            border_col = C_BORDER_TX_A if self.blink_phase else C_BORDER_TX_B
            border_w = 2
        elif p.status == "RX":
            border_col = C_BORDER_RX
            border_w = 1
        elif p.status == "WAIT":
            border_col = C_BORDER_WAIT
            border_w = 1
        elif p.status == "ERR":
            border_col = C_BORDER_ERR
            border_w = 1
        else:
            border_col = C_BORDER_OFF
            border_w = 1

        hdr_h = self.lh * 3 + 6
        hdr_bg = "#2A1604" if (is_talking and self.blink_phase) else C_HEADER_BG
        c.create_rectangle(0, 0, w, hdr_h, fill=hdr_bg, outline="")

        # 1行目: [1] ルーム名（クリックでルーム選択）
        y = 3
        max_name_chars = max(8, (w - 10) // self.cw - 4)
        rname = p.room_name[:max_name_chars]
        title_txt = f"[{idx + 1}] {rname}"
        c.create_text(
            5,
            y + self.lh // 2,
            text=title_txt,
            fill=C_CYAN if p.slug != OFF_SLUG else C_MUTED,
            font=self.f_bold,
            anchor="w",
        )
        self.pane_hitboxes[idx].append((2, y, w - 2, y + self.lh, "pick_room", None))

        # 2行目: CS:xx L:yy  状態タグ
        y += self.lh
        cs_cnt = len(p.callsigns)
        counts_txt = f"CS:{cs_cnt:<2d} L:{p.listener_count:<2d}"
        c.create_text(
            5, y + self.lh // 2, text=counts_txt, fill=C_TXT, font=self.f_main, anchor="w"
        )

        st_map = {
            "RX": ("RX", C_GREEN),
            "WAIT": ("..", C_YELLOW),
            "ERR": ("ER", C_RED),
            "OFF": ("--", C_MUTED),
        }
        st_str, st_col = st_map.get(p.status, ("--", C_MUTED))
        c.create_text(
            w - 6, y + self.lh // 2, text=st_str, fill=st_col, font=self.f_bold, anchor="e"
        )

        # 3行目: [ON/OFF] [SND/MUTE] TX表示
        y += self.lh
        on_txt = "[ON ]" if p.enabled else "[OFF]"
        on_bg = "#144225" if p.enabled else C_BTN_BG
        on_fg = C_GREEN if p.enabled else C_MUTED
        on_w = self.f_bold.measure(on_txt) + 4
        c.create_rectangle(
            5, y + 1, 5 + on_w, y + self.lh - 1, fill=on_bg, outline=C_BORDER_OFF
        )
        c.create_text(
            5 + on_w // 2, y + self.lh // 2, text=on_txt, fill=on_fg, font=self.f_bold
        )
        self.pane_hitboxes[idx].append(
            (5, y, 5 + on_w, y + self.lh, "toggle_enable", None)
        )

        mx = 5 + on_w + 4
        m_txt = "[MUTE]" if p.muted else "[SND ]"
        m_bg = "#521414" if p.muted else C_BTN_BG
        m_fg = C_RED if p.muted else C_GREEN
        m_w = self.f_bold.measure(m_txt) + 4
        c.create_rectangle(
            mx, y + 1, mx + m_w, y + self.lh - 1, fill=m_bg, outline=C_BORDER_OFF
        )
        c.create_text(
            mx + m_w // 2, y + self.lh // 2, text=m_txt, fill=m_fg, font=self.f_bold
        )
        self.pane_hitboxes[idx].append(
            (mx, y, mx + m_w, y + self.lh, "toggle_mute", None)
        )

        if is_talking:
            tx_call = p.active_speakers[0][:10]
            tx_col = C_ORANGE if self.blink_phase else C_YELLOW
            c.create_text(
                w - 5,
                y + self.lh // 2,
                text=f"TX:{tx_call}",
                fill=tx_col,
                font=self.f_bold,
                anchor="e",
            )

        c.create_line(0, hdr_h, w, hdr_h, fill=border_col)

        # 底部：Go Web フッター領域を確保
        footer_h = self.lh + 6
        footer_top = h - footer_h
        list_top = hdr_h + 3
        list_bottom = footer_top - 2

        sorted_calls = sorted(
            p.callsigns.values(),
            key=lambda info: (
                0 if is_call_matched(info.identity, self.watch_calls) else 1,
                0 if info.has_mic else 1,
                info.identity,
            ),
        )

        visible_rows = max(1, (list_bottom - list_top) // self.lh)
        max_scroll = max(0, len(sorted_calls) - visible_rows)
        if p.scroll_offset > max_scroll:
            p.scroll_offset = max_scroll

        bar_x = w - (max(2, self.cw // 3) + 1) * 4 - 6

        for row_i, info in enumerate(
            sorted_calls[p.scroll_offset : p.scroll_offset + visible_rows]
        ):
            ry = list_top + row_i * self.lh
            is_watch = is_call_matched(info.identity, self.watch_calls)

            if info.is_speaking:
                row_bg = "#3A1E04" if self.blink_phase else "#261202"
                c.create_rectangle(2, ry, w - 2, ry + self.lh, fill=row_bg, outline="")
            elif is_watch:
                c.create_rectangle(2, ry, w - 2, ry + self.lh, fill="#0D262B", outline="")

            if info.is_speaking:
                tx_fg = "#FFFFFF" if self.blink_phase else C_ORANGE
                c.create_text(
                    5, ry + self.lh // 2, text="TX", fill=tx_fg, font=self.f_bold, anchor="w"
                )
            else:
                c.create_text(
                    5,
                    ry + self.lh // 2,
                    text="..",
                    fill="#1F2A34",
                    font=self.f_main,
                    anchor="w",
                )

            mic_x = 5 + self.cw * 2 + 3
            if info.has_mic:
                c.create_text(
                    mic_x,
                    ry + self.lh // 2,
                    text="M",
                    fill=C_GREEN,
                    font=self.f_bold,
                    anchor="w",
                )

            call_x = mic_x + self.cw + 3
            max_call_chars = max(6, (bar_x - call_x - 3) // self.cw)
            call_str = info.identity[:max_call_chars]
            if info.is_speaking:
                call_col = C_ORANGE
            elif is_watch:
                call_col = C_CYAN
            elif info.has_mic:
                call_col = C_TXT
            else:
                call_col = "#95A4B3"

            c.create_text(
                call_x,
                ry + self.lh // 2,
                text=call_str,
                fill=call_col,
                font=(self.f_bold if (info.is_speaking or is_watch) else self.f_main),
                anchor="w",
            )
            self.pane_hitboxes[idx].append(
                (2, ry, w - 2, ry + self.lh, "toggle_watch", info.identity)
            )

            self._draw_quality_bars(
                c, bar_x, ry + self.lh - 2, info.quality_level, info.has_mic
            )

        if max_scroll > 0:
            avail_h = max(10, list_bottom - list_top)
            sb_h = max(10, int(avail_h * (visible_rows / len(sorted_calls))))
            sb_y = list_top + int((avail_h - sb_h) * (p.scroll_offset / max_scroll))
            c.create_rectangle(w - 3, sb_y, w - 1, sb_y + sb_h, fill="#3D4C5C", outline="")

        # ペイン底部：[ Go Web ] ボタン
        c.create_rectangle(0, footer_top, w, h, fill=C_HEADER_BG, outline="")
        c.create_line(0, footer_top, w, footer_top, fill=C_BORDER_OFF)

        web_active = p.slug != OFF_SLUG
        web_bg = C_BTN_BG if web_active else "#0E1318"
        web_fg = C_CYAN if web_active else C_MUTED
        c.create_rectangle(
            4, footer_top + 2, w - 4, h - 3, fill=web_bg, outline=C_BORDER_OFF
        )
        c.create_text(
            w // 2,
            footer_top + footer_h // 2,
            text="[ Go Web ]",
            fill=web_fg,
            font=self.f_bold,
        )
        if web_active:
            self.pane_hitboxes[idx].append(
                (4, footer_top + 2, w - 4, h - 3, "go_web", p.slug)
            )

        for bw in range(border_w):
            c.create_rectangle(bw, bw, w - 1 - bw, h - 1 - bw, outline=border_col)

    def _redraw_last_heard(self) -> None:
        c = self.lh_canvas
        c.delete("all")
        w = max(c.winfo_width(), self.pane_w * 6)
        h = self.lh * 8 + 8

        c.create_rectangle(0, 0, w - 1, h - 1, outline=C_BORDER_OFF)
        c.create_rectangle(1, 1, w - 2, self.lh + 2, fill=C_HEADER_BG, outline="")
        c.create_text(
            6,
            self.lh // 2 + 1,
            text=self._t("last_heard"),
            fill=C_CYAN,
            font=self.f_bold,
            anchor="w",
        )

        visible = 7
        max_s = max(0, len(self.last_heard) - visible)
        if self.lh_scroll > max_s:
            self.lh_scroll = max_s

        y = self.lh + 4
        for item in self.last_heard[self.lh_scroll : self.lh_scroll + visible]:
            is_watch = is_call_matched(item["call"], self.watch_calls)
            mute_tag = " [MUTE]" if item["muted"] else ""
            line = (
                f"{item['time']} | CH{item['pane'] + 1}:{item['room']:<14s} | "
                f"{item['call']:<12s}{mute_tag}"
            )
            col = C_CYAN if is_watch else C_TXT
            c.create_text(
                6,
                y + self.lh // 2,
                text=line,
                fill=col,
                font=(self.f_bold if is_watch else self.f_main),
                anchor="w",
            )
            y += self.lh

    def _redraw_all(self) -> None:
        self._redraw_top_bar()
        for i in range(6):
            self._redraw_pane(i)
        self._redraw_last_heard()

    def _tick_blink(self) -> None:
        if self._closing:
            return
        self.blink_phase = not self.blink_phase
        self._redraw_top_bar()
        for i, p in enumerate(self.panes):
            if p.active_speakers and p.status == "RX":
                self._redraw_pane(i)
        self.root.after(220, self._tick_blink)

    # --- マウス操作ハンドラ ---
    def _on_top_motion(self, e) -> None:
        hit = any(
            x1 <= e.x <= x2 and y1 <= e.y <= y2 for x1, y1, x2, y2, _ in self.top_hitboxes
        )
        self.top_canvas.config(cursor=("hand2" if hit else ""))

    def _on_pane_motion(self, idx: int, x: int, y: int) -> None:
        hit = any(
            x1 <= x <= x2 and y1 <= y <= y2
            for x1, y1, x2, y2, _, _ in self.pane_hitboxes[idx]
        )
        self.pane_canvases[idx].config(cursor=("hand2" if hit else ""))

    def _on_top_click(self, e) -> None:
        for x1, y1, x2, y2, action in self.top_hitboxes:
            if x1 <= e.x <= x2 and y1 <= e.y <= y2:
                if action == "conn_all":
                    self._connect_all()
                elif action == "disc_all":
                    self._disconnect_all()
                elif action == "mute_all":
                    self._toggle_global_mute()
                elif action == "watch":
                    self._edit_watch_calls()
                elif action == "top":
                    self._toggle_topmost()
                elif action == "tray":
                    self.root.withdraw()
                elif action == "font":
                    self._cycle_font()
                elif action == "lang":
                    self._cycle_lang()
                break

    def _on_pane_click(self, idx: int, x: int, y: int) -> None:
        for x1, y1, x2, y2, action, payload in self.pane_hitboxes[idx]:
            if x1 <= x <= x2 and y1 <= y <= y2:
                if action == "pick_room":
                    self._show_room_menu(idx)
                elif action == "toggle_enable":
                    self._toggle_pane_enable(idx)
                elif action == "toggle_mute":
                    self._toggle_pane_mute(idx)
                elif action == "toggle_watch":
                    self._toggle_watch_call(payload)
                elif action == "go_web":
                    webbrowser.open(get_room_web_url(payload))
                break

    def _on_pane_wheel(self, idx: int, delta: int) -> None:
        p = self.panes[idx]
        step = -2 if delta > 0 else 2
        p.scroll_offset = max(0, p.scroll_offset + step)
        self._redraw_pane(idx)

    def _on_lh_wheel(self, e) -> None:
        step = -2 if e.delta > 0 else 2
        self.lh_scroll = max(0, self.lh_scroll + step)
        self._redraw_last_heard()

    def _show_room_menu(self, idx: int) -> None:
        menu = tk.Menu(
            self.root,
            tearoff=0,
            bg=C_HEADER_BG,
            fg=C_TXT,
            activebackground=C_BTN_HOVER,
            activeforeground=C_CYAN,
            font=self.f_main,
        )
        menu.add_command(
            label="-- OFF --",
            command=lambda: self._select_pane_room(idx, OFF_SLUG, "-- OFF --"),
        )
        menu.add_separator()
        for r in self.catalog:
            slug = r["slug"]
            name = r["name"]
            cnt = f" ({r['listeners']})" if r["listeners"] is not None else ""
            menu.add_command(
                label=f"{name}{cnt}",
                command=lambda s=slug, n=name: self._select_pane_room(idx, s, n),
            )
        px = self.pane_canvases[idx].winfo_rootx() + 6
        py = self.pane_canvases[idx].winfo_rooty() + self.lh + 6
        menu.tk_popup(px, py)

    def _select_pane_room(self, idx: int, slug: str, name: str) -> None:
        p = self.panes[idx]
        p.slug = slug
        p.room_name = name
        p.callsigns.clear()
        p.active_speakers.clear()
        p.listener_count = 0
        self.notified_sessions = {k for k in self.notified_sessions if k[0] != idx}
        if slug == OFF_SLUG:
            p.enabled = False
            self.engine.stop_slot(idx)
        else:
            p.enabled = True
            self.engine.start_slot(idx, slug, p.muted)
        self._save_cfg()
        self._redraw_pane(idx)

    def _toggle_pane_enable(self, idx: int) -> None:
        p = self.panes[idx]
        if p.slug == OFF_SLUG:
            self._show_room_menu(idx)
            return
        p.enabled = not p.enabled
        if p.enabled:
            self.engine.start_slot(idx, p.slug, p.muted)
        else:
            self.engine.stop_slot(idx)
        self._save_cfg()
        self._redraw_pane(idx)

    def _toggle_pane_mute(self, idx: int) -> None:
        p = self.panes[idx]
        p.muted = not p.muted
        self.engine.set_slot_muted(idx, p.muted)
        self._save_cfg()
        self._redraw_pane(idx)

    def _connect_all(self) -> None:
        self.engine.refresh_catalog([p.slug for p in self.panes])
        for p in self.panes:
            if p.slug != OFF_SLUG:
                p.enabled = True
                self.engine.start_slot(p.index, p.slug, p.muted)
        self._save_cfg()
        self._redraw_all()

    def _disconnect_all(self) -> None:
        for p in self.panes:
            p.enabled = False
        self.engine.stop_all()
        self._save_cfg()
        self._redraw_all()

    def _toggle_global_mute(self) -> None:
        self.global_muted = not self.global_muted
        self.engine.set_global_muted(self.global_muted)
        self._save_cfg()
        self._redraw_top_bar()
        self._update_tray_menu()

    def _toggle_topmost(self) -> None:
        self.topmost = not self.topmost
        self.root.attributes("-topmost", self.topmost)
        self._save_cfg()
        self._redraw_top_bar()
        self._update_tray_menu()

    def _toggle_watch_call(self, call: Optional[str]) -> None:
        if not call:
            return
        cu = call.strip().upper()
        cb = base_callsign(cu)
        # すでに一致する登録があれば削除（ベースまたは完全一致）
        removed = False
        for existing in list(self.watch_calls):
            if existing == cu or base_callsign(existing) == cb:
                self.watch_calls.remove(existing)
                removed = True
        if not removed:
            # クリック登録時はサフィックスなしでも広めに拾えるようベースコールサインで登録
            self.watch_calls.add(cb)
        self._save_cfg()
        self._redraw_all()

    def _edit_watch_calls(self) -> None:
        cur = ", ".join(sorted(self.watch_calls))
        res = simpledialog.askstring(
            self._t("watch"),
            self._t("watch_prompt"),
            initialvalue=cur,
            parent=self.root,
        )
        if res is not None:
            self.watch_calls = {
                c.strip().upper() for c in res.split(",") if c.strip()
            }
            self._save_cfg()
            self._redraw_all()

    def _cycle_font(self) -> None:
        sizes = [12, 14, 16]
        self.font_px = sizes[(sizes.index(self.font_px) + 1) % len(sizes)]
        self._save_cfg()
        self._init_fonts()
        self._build_ui()

    def _cycle_lang(self) -> None:
        self.lang = LANG_ORDER[(LANG_ORDER.index(self.lang) + 1) % len(LANG_ORDER)]
        self._save_cfg()
        self._redraw_all()
        self._update_tray_menu()

    # --- 通知＆トレイ ---
    def _trigger_watch_alert(self, idx: int, call: str) -> None:
        key = (idx, self.panes[idx].slug, call.upper())
        if key in self.notified_sessions:
            return
        self.notified_sessions.add(key)

        msg = f"[{self._t('alert_prefix')}] {call} -> CH{idx + 1} ({self.panes[idx].room_name})"
        self.alert_text = msg
        self.alert_until = time.time() + 10.0
        try:
            self.root.bell()
        except Exception:
            pass
        if self.tray_icon is not None:
            try:
                self.tray_icon.notify(msg, APP_NAME)
            except Exception:
                pass

    def _start_tray(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem(
                lambda item: self._t("tray_show"),
                lambda icon, item: self.ui_queue.put(("show_window",)),
                default=True,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda item: self._t("tray_mute"),
                lambda icon, item: self.ui_queue.put(("toggle_mute",)),
                checked=lambda item: self.global_muted,
            ),
            pystray.MenuItem(
                lambda item: self._t("tray_top"),
                lambda icon, item: self.ui_queue.put(("toggle_top",)),
                checked=lambda item: self.topmost,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda item: self._t("tray_quit"),
                lambda icon, item: self.ui_queue.put(("quit_app",)),
            ),
        )
        self.tray_icon = pystray.Icon(
            "qso1_beacon_dashboard", create_tray_image(), APP_NAME, menu
        )
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

    def _update_tray_menu(self) -> None:
        if self.tray_icon is not None:
            try:
                self.tray_icon.update_menu()
            except Exception:
                pass

    def _poll_ui_queue(self) -> None:
        if self._closing:
            return
        dirty_panes: Set[int] = set()
        dirty_top = False
        dirty_lh = False

        while not self.ui_queue.empty():
            try:
                ev = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            kind = ev[0]

            if kind == "catalog_updated":
                self.catalog = ev[1]
                self._sync_pane_names_from_catalog()
                for i in range(6):
                    dirty_panes.add(i)
            elif kind == "pane_status":
                self.panes[ev[1]].status = ev[2]
                dirty_panes.add(ev[1])
                dirty_top = True
            elif kind == "pane_room_name":
                self.panes[ev[1]].room_name = ev[2]
                dirty_panes.add(ev[1])
            elif kind == "pane_reset":
                p = self.panes[ev[1]]
                p.status = ev[2]
                p.callsigns.clear()
                p.active_speakers.clear()
                p.listener_count = 0
                if ev[2] == "OFF":
                    self.notified_sessions = {
                        k for k in self.notified_sessions if k[0] != ev[1]
                    }
                dirty_panes.add(ev[1])
                dirty_top = True
            elif kind == "pane_roster":
                idx, calls, listeners = ev[1], ev[2], ev[3]
                p = self.panes[idx]
                for k, info in calls.items():
                    if k in p.callsigns:
                        info.quality_level = p.callsigns[k].quality_level
                p.callsigns = calls
                p.listener_count = listeners

                # 退室した局の通知済みフラグを解除し、再入室時に再び通知できるようにする
                present_upper = {c.upper() for c in calls}
                self.notified_sessions = {
                    k
                    for k in self.notified_sessions
                    if k[0] != idx or k[2] in present_upper
                }

                for c_id in calls:
                    if is_call_matched(c_id, self.watch_calls):
                        self._trigger_watch_alert(idx, c_id)
                        dirty_top = True
                dirty_panes.add(idx)
            elif kind == "participant_joined":
                idx, ident = ev[1], ev[2]
                if is_call_matched(ident, self.watch_calls):
                    self._trigger_watch_alert(idx, ident)
                    dirty_top = True
            elif kind == "pane_speakers":
                idx, curr, newly = ev[1], ev[2], ev[3]
                p = self.panes[idx]
                p.active_speakers = curr
                curr_set = set(curr)
                for ident, info in p.callsigns.items():
                    info.is_speaking = ident in curr_set
                now_str = datetime.now().strftime("%H:%M:%S")
                for c_id in newly:
                    self.last_heard.insert(
                        0,
                        {
                            "time": now_str,
                            "pane": idx,
                            "room": p.room_name[:14],
                            "call": c_id,
                            "muted": (p.muted or self.global_muted),
                        },
                    )
                    self.last_heard = self.last_heard[:100]
                    dirty_lh = True
                dirty_panes.add(idx)
            elif kind == "pane_quality":
                idx, ident, lvl = ev[1], ev[2], ev[3]
                p = self.panes[idx]
                if ident in p.callsigns:
                    p.callsigns[ident].quality_level = lvl
                    dirty_panes.add(idx)
            elif kind == "show_window":
                self.root.deiconify()
                self.root.lift()
                self.root.focus_force()
                self.root.attributes("-topmost", self.topmost)
            elif kind == "toggle_mute":
                self._toggle_global_mute()
            elif kind == "toggle_top":
                self._toggle_topmost()
            elif kind == "quit_app":
                self._quit_app()
                return

        if dirty_top:
            self._redraw_top_bar()
        for idx in dirty_panes:
            self._redraw_pane(idx)
        if dirty_lh:
            self._redraw_last_heard()

        self.root.after(50, self._poll_ui_queue)

    def _quit_app(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._save_cfg()
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.engine.shutdown()
        self.root.destroy()


def main() -> None:
    logging.getLogger("livekit").setLevel(logging.CRITICAL)
    root = tk.Tk()
    TuiDashboardApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()