"""SkyDive Antigravity-Native MCP Server & MCP App Host.

Exposes:
- Native Antigravity UI App (`ui://skydive/app.html`) in Side Pane (`aux_pane`) & Left Sidebar (`global`)
- Model-callable fast Windows desktop automation tools (Tier 0 system, Tier 1 UIA, Tier 2 Vision, TTS speak_reply)
- App-only tools (`visibility: ["app"]`) for low-latency mic capture, warm offline Chinese STT,
  <25ms local Tier-0 reflex routing, voice preview, settings persistence, and Antigravity-only dispatch.
"""

from __future__ import annotations

import asyncio
import collections
import datetime
import json
import logging
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

# Critical for stdio MCP servers: NEVER write logs to stdout!
logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("skydive.mcp")

# Ensure project root is importable regardless of working directory
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from mcp import types
from mcp.server.mcpserver import MCPServer

from skydive.ag_bridge import dispatch_to_antigravity_conversation, is_bridge_available
from skydive.audio_io import LowLatencyAudioIO, list_audio_devices
from skydive.automation.apps import AppLauncher, open_url_or_search
from skydive.automation.input_ctrl import clipboard_control, mouse_action, press_hotkey, type_text_fast
from skydive.automation.uia_engine import UIAEngine
from skydive.automation.vision import capture_screen_frame
from skydive.automation.volume import control_media_or_volume
from skydive.automation.win_dpi import enable_dpi_awareness
from skydive.automation.windows import control_window, get_active_window_info, list_windows, get_active_window_info
from skydive.config import (
    ANTIGRAVITY_AI_ENGINE_ID,
    ANTIGRAVITY_AI_ENGINE_LABEL,
    AppConfig,
)
from skydive.fast_router import LocalReflexRouter, normalize_chinese_speech
from skydive.hotkeys import GlobalHotkeyMonitor, PTT_HOTKEY_PRESETS, format_ptt_keys
from skydive.safety import check_system_action
from skydive.stt import WarmOfflineChineseSTT
from skydive.ui.gemini_orb import GeminiFlowOrb
from skydive.voice_preview import EDGE_TTS_VOICES, VoiceSpeaker, normalize_voice_id

APP_URI = "ui://skydive/app.html"
DEFAULT_HTML_PATH = PROJECT_ROOT / "skydive" / "mcp_app_dist" / "index.html"


def _tool_result(text: str, structured: Optional[dict[str, Any]] = None, is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=structured,
        is_error=is_error,
    )


class SkyDiveRuntime:
    """Persistent Antigravity-only voice & Windows automation engine inside the MCP server."""

    def __init__(self) -> None:
        enable_dpi_awareness()
        self.config = AppConfig.load()
        self._lock = threading.Lock()

        self.apps = AppLauncher()
        self.uia = UIAEngine()
        self.reflex = LocalReflexRouter(self.apps)
        self.stt = WarmOfflineChineseSTT()

        self.audio = LowLatencyAudioIO(
            input_device=self.config.input_device,
            output_device=self.config.output_device,
            target_in_rate=self.config.input_sample_rate,
            target_out_rate=self.config.output_sample_rate,
            chunk_ms=self.config.audio_chunk_ms,
            on_mic_pcm=self._on_mic_pcm,
        )
        self.audio.set_output_muted(self.config.tts_muted)
        self.speaker = VoiceSpeaker(self.audio)

        self.orb = GeminiFlowOrb(
            get_mic_level=lambda: self.audio.mic_level,
            get_out_level=lambda: self.audio.out_level,
            mode=self.config.gemini_orb_mode,
            y_ratio=self.config.gemini_orb_y_ratio,
            fps=45,
        )

        self.hotkeys = GlobalHotkeyMonitor(
            ptt_keys=self.config.ptt_keys,
            toggle_handsfree_key=self.config.toggle_handsfree_key,
            toggle_vision_key="PAUSE",
            interrupt_key=self.config.interrupt_key,
            on_ptt_down=self.ptt_start,
            on_ptt_up=self.ptt_stop,
            on_toggle_handsfree=self.toggle_voice_mode,
            on_interrupt=self.stop_speaking,
        )

        # Runtime state exposed to the Antigravity MCP App UI
        self._status = "ready"
        self._status_text = self._ready_status_text()
        self._last_latency = ""
        self._preview_status = ""
        self._hotkey_capture_status = ""
        self._feed: collections.deque[dict[str, Any]] = collections.deque(maxlen=40)
        self._pending_dispatches: collections.deque[dict[str, Any]] = collections.deque(maxlen=8)
        self._ui_can_send_message = False
        self._bound_views: dict[str, float] = {}

        # Recording buffer (PTT & Hands-Free local VAD)
        self._rec_lock = threading.Lock()
        self._rec_buf = bytearray()
        self._rec_max_rms = 0.0
        self._ptt_active = False
        self._ptt_started_at = 0.0
        self._hf_speaking = False
        self._hf_last_voice_ts = 0.0
        self._started = False
        self._start_lock = threading.Lock()
        self._started_at = time.monotonic()
        self._last_activity_ts = time.monotonic()
        self._watchdog_stop = threading.Event()
        self._watchdog_thread: Optional[threading.Thread] = None

    def ensure_started(self) -> None:
        with self._start_lock:
            if self._started:
                return
            self._started = True
        self._started_at = time.monotonic()
        self._watchdog_stop.clear()
        self.orb.start()
        self.orb.set_state("ready")
        self.hotkeys.start()
        self.stt.warmup_async()
        self.speaker.warmup_local_tts()
        try:
            self.audio.start()
            self.audio.set_capture_enabled(self.config.voice_mode == "handsfree")
        except Exception as e:
            self._push_feed("sys", f"音频初始化警告：{e}")
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop, daemon=True, name="SkyDiveWatchdog"
        )
        self._watchdog_thread.start()
        self._push_feed("sys", "Antigravity 专属引擎已常驻启动（本地反射 <25ms + 反重力深度控制）")

    def shutdown(self) -> None:
        self._watchdog_stop.set()
        self.hotkeys.stop()
        self.orb.stop()
        self.audio.stop()
        self.stt.stop()
        self.speaker.stop_local_tts()

    def _ready_status_text(self) -> str:
        if self.config.voice_mode == "handsfree":
            return "自由对话中 · 直接开口说话"
        return f"就绪 · 按住 {format_ptt_keys(self.config.ptt_keys)} 或点麦克风说话"

    def _watchdog_loop(self) -> None:
        """Keep audio, STT, hotkeys, and Gemini orb permanently alive & self-healing."""
        while not self._watchdog_stop.wait(4.0):
            try:
                # 1. Keep Gemini orb thread alive
                self.orb.start()
                # 2. Keep global hotkeys alive
                self.hotkeys.start()
                # 3. Auto-heal audio streams after sleep or Bluetooth headset reconnect
                if not self.audio.is_healthy():
                    log.info("Audio stream inactive; auto-recovering...")
                    self.audio.start()
                    self.audio.set_capture_enabled(self.config.voice_mode == "handsfree" or self._ptt_active)
                # 4. Keep warm offline Chinese STT engine pre-heated
                if not self.stt.is_healthy():
                    self.stt.warmup_async()
                # 5. Prevent status from staying stuck in thinking/tool forever
                now = time.monotonic()
                with self._lock:
                    stuck = self._status in ("thinking", "tool") and (now - self._last_activity_ts) > 45.0
                if stuck and not self._ptt_active:
                    self._set_status("ready", self._ready_status_text())
            except Exception as e:
                log.debug("Watchdog cycle note: %s", e)

    def _touch_activity(self) -> None:
        self._last_activity_ts = time.monotonic()

    def _push_feed(self, kind: str, text: str, meta: str = "") -> None:
        self._last_activity_ts = time.monotonic()
        with self._lock:
            self._feed.append(
                {
                    "id": uuid.uuid4().hex[:8],
                    "kind": kind,  # "user" | "reflex" | "ag" | "ai" | "sys"
                    "text": text,
                    "meta": meta,
                    "ts": datetime.datetime.now().strftime("%H:%M:%S"),
                }
            )

    def _set_status(self, state: str, text: str, latency: Optional[str] = None, orb_caption: Optional[str] = None) -> None:
        self._last_activity_ts = time.monotonic()
        with self._lock:
            self._status = state
            self._status_text = text
            if latency is not None:
                self._last_latency = latency
        self.orb.set_state(state, caption=orb_caption)

    # ---- Voice Capture & Processing ----

    def _on_mic_pcm(self, pcm_bytes: bytes, rms: float) -> None:
        if self.config.voice_mode == "ptt":
            if not self._ptt_active:
                return
            with self._rec_lock:
                self._rec_buf.extend(pcm_bytes)
                if rms > self._rec_max_rms:
                    self._rec_max_rms = rms
            return

        # Hands-Free local energy VAD (protect both active playback and in-flight TTS synthesis from low noise)
        if self.config.echo_suppression_in_handsfree and self.speaker.is_busy and rms < 0.045:
            return
        now = time.monotonic()
        if rms >= 0.018:
            if not self._hf_speaking:
                self._hf_speaking = True
                self.speaker.stop_speaking()
                with self._rec_lock:
                    self._rec_buf.clear()
                    self._rec_max_rms = rms
                self._set_status("listening", "正在聆听...", orb_caption="正在聆听...")
            self._hf_last_voice_ts = now
            with self._rec_lock:
                self._rec_buf.extend(pcm_bytes)
                if rms > self._rec_max_rms:
                    self._rec_max_rms = rms
        elif self._hf_speaking:
            with self._rec_lock:
                self._rec_buf.extend(pcm_bytes)
            if (now - self._hf_last_voice_ts) >= 0.68:
                self._hf_speaking = False
                with self._rec_lock:
                    pcm = bytes(self._rec_buf)
                    self._rec_buf.clear()
                if len(pcm) >= 5600:
                    threading.Thread(target=self._process_recorded_audio, args=(pcm,), daemon=True).start()
                else:
                    self._set_status("ready", "自由对话中 · 直接开口说话")

    def ptt_start(self) -> dict[str, Any]:
        self.ensure_started()
        if self._ptt_active:
            return {"ok": True, "listening": True}
        self._ptt_active = True
        self._ptt_started_at = time.monotonic()
        self.speaker.stop_speaking()
        with self._rec_lock:
            self._rec_buf.clear()
            self._rec_max_rms = 0.0
        self.audio.set_capture_enabled(True)
        self._set_status("listening", "正在聆听... 松开立即执行", orb_caption="正在聆听...")
        return {"ok": True, "listening": True}

    def ptt_stop(self) -> dict[str, Any]:
        if not self._ptt_active:
            return {"ok": True, "listening": False}
        held_s = time.monotonic() - self._ptt_started_at
        if held_s < 0.16:
            self._ptt_active = False
            if self.config.voice_mode == "ptt":
                self.audio.set_capture_enabled(False)
            with self._rec_lock:
                self._rec_buf.clear()
            self._push_feed("sys", "按键时间过短（请按住说话，说完再松开）")
            self._set_status("ready", self._ready_status_text())
            return {"ok": False, "reason": "too_short"}

        self._set_status("thinking", "极速识别中...", orb_caption="识别中...")

        # Keep recording for a brief 140ms trailing tail so releasing the hotkey early never clips the last syllable
        def _finish_capture() -> None:
            time.sleep(0.14)
            self._ptt_active = False
            if self.config.voice_mode == "ptt":
                self.audio.set_capture_enabled(False)
            with self._rec_lock:
                pcm = bytes(self._rec_buf)
                max_rms = self._rec_max_rms
                self._rec_buf.clear()

            if len(pcm) < 3200:
                self._push_feed("sys", "录音过短（请按住说话，说完再松开）")
                self._set_status("ready", self._ready_status_text())
                return

            if max_rms < 0.0015:
                self._push_feed("sys", "未检测到麦克风声音（请检查麦克风开关或在设置切换输入设备）")
                self._set_status("ready", "未检测到声音 · 请检查麦克风")
                return

            self._process_recorded_audio(pcm)

        threading.Thread(target=_finish_capture, daemon=True, name="SkyDivePTTFinish").start()
        return {"ok": True, "processing": True}

    def _process_recorded_audio(self, pcm_16k: bytes) -> None:
        t0 = time.perf_counter()
        raw_text, stt_ms = self.stt.transcribe_sync(pcm_16k)
        if not raw_text:
            self._push_feed("sys", f"未识别出清晰语音 ({stt_ms}ms)，请靠近麦克风重试")
            self._set_status("ready", self._ready_status_text())
            return
        normalized = normalize_chinese_speech(raw_text) or raw_text
        self.handle_command(normalized, stt_ms=stt_ms, total_t0=t0, queue_for_ui=True)

    def _capture_desktop_context(self) -> str:
        """Capture lightweight foreground & open-window context (<5ms) so AI knows what's on screen."""
        try:
            active = get_active_window_info()
            wins = list_windows()[:8]
            parts: list[str] = []
            if active and active.title:
                parts.append(f"前台窗口: {active.title[:48]} ({active.process})")
            others = [
                f"{w.title[:28]}({w.process.removesuffix('.exe')})"
                for w in wins
                if not active or w.hwnd != active.hwnd
            ][:5]
            if others:
                parts.append("其他打开窗口: " + "、".join(others))
            return " | ".join(parts)
        except Exception:
            return ""

    def _should_speak_reflex(self, rfx: Any) -> bool:
        if self.config.tts_muted or self.config.reply_policy == "silent":
            return False
        if self.config.reply_policy == "always":
            return True
        # "smart" mode: speak ONLY for questions/answers or failures; execute actions quietly!
        return bool(rfx.needs_speech or not rfx.ok)

    def handle_command(
        self,
        text: str,
        stt_ms: int = 0,
        total_t0: Optional[float] = None,
        queue_for_ui: bool = True,
        can_send_message: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Route command: Tier-0/0.5 local reflex -> Antigravity AI (Aux Pane or ConversationService)."""
        self.ensure_started()
        t0 = total_t0 or time.perf_counter()
        cleaned = (text or "").strip()
        if not cleaned:
            self._set_status("ready", self._ready_status_text())
            return {"ok": False, "route": "empty"}

        self._push_feed("user", cleaned, f"{self.stt.backend_name} {stt_ms}ms" if stt_ms else "文字输入")

        # 1. Try ultra-fast local Tier-0 / Tier-0.5 reflex router (<25ms desktop / ~90ms weather, 0 quota!)
        if self.config.local_reflex_enabled:
            rfx = self.reflex.try_execute(cleaned)
            if rfx.matched:
                total_ms = int((time.perf_counter() - t0) * 1000)
                badge = f"本地直达 {rfx.elapsed_ms}ms" + (f" (总 {total_ms}ms)" if stt_ms else "")
                if self._should_speak_reflex(rfx):
                    self._push_feed("reflex", f"{rfx.summary} -> {rfx.spoken_reply}", badge)
                    self._set_status("speaking", f"已完成：{rfx.summary}", latency=badge, orb_caption=f"› {rfx.summary}")
                    self.speak(rfx.spoken_reply)
                else:
                    self._push_feed("reflex", f"✓ {rfx.summary}（静默完成）", badge)
                    self._set_status("ready", self._ready_status_text(), latency=badge)
                    self.orb.show_tool_caption(f"✓ {rfx.summary}", duration_s=1.2)
                return {
                    "ok": rfx.ok,
                    "route": "local_reflex",
                    "summary": rfx.summary,
                    "reply": rfx.spoken_reply,
                    "elapsed_ms": rfx.elapsed_ms,
                }

        # 2. Route exclusively to Antigravity built-in AI with live active-desktop context!
        ctx = self._capture_desktop_context()
        ctx_line = f"\n[当前桌面上下文] {ctx}" if ctx else ""
        if self.config.tts_muted or self.config.reply_policy == "silent":
            voice_rule = "静默完成操作即可，不要调用 speak_reply，文字极简回复“✓”。"
        elif self.config.reply_policy == "always":
            voice_rule = "完成后用一句简短自然的中文回复，并调用 speak_reply 朗读给我听。"
        else:
            voice_rule = (
                "像身边懂电脑的朋友一样干脆利落：如果是打开网页/应用/点击/输入等一眼能看到结果的操作，直接静默做完，不要调用 speak_reply、文字只回“✓”；"
                "只有在回答提问、解释信息、操作失败或需确认时才调用 speak_reply 简短开口。"
            )
        prompt = f"[SkyDive 语音指令] {cleaned}{ctx_line}\n（请立即调用 skydive 桌面工具完成操作。{voice_rule}）"
        ui_bound = self.is_ui_bound() if can_send_message is None else bool(can_send_message)
        bridge_ok = is_bridge_available()

        # 2a. If UI is NOT bound to a conversation (Global view / left sidebar), use Antigravity ConversationService directly if available!
        if not ui_bound and bridge_ok:
            res = dispatch_to_antigravity_conversation(
                prompt=prompt,
                title=f"SkyDive: {cleaned[:24]}",
                model="flash",
            )
            if res.get("ok"):
                self._push_feed("ag", "已直连 Antigravity Flash 执行中...", "AG Flash")
                self._set_status("tool", "Antigravity Flash 执行中...", latency="AG Flash", orb_caption="Antigravity 执行中...")
                return {"ok": True, "route": "antigravity_bridge", "conversation_id": res.get("conversation_id", "")}

        # 2b. If neither Aux Pane nor ConversationService bridge is available, NEVER drop silently!
        if not ui_bound:
            msg = "当前在左侧全局视图（未绑定对话），复杂 AI 指令请点击对话右上角/右侧栏「+」→ 选择「SkyDive 语音」打开后使用。"
            self._push_feed("sys", msg, "需绑定对话")
            self._set_status("ready", self._ready_status_text())
            self.speak("复杂任务请从对话右侧栏加号打开语音面板")
            return {"ok": False, "route": "unbound_global", "error": msg}

        # 2c. Bound Aux Pane conversation: dispatch via iframe app.sendMessage
        dispatch = {
            "id": uuid.uuid4().hex[:10],
            "text": cleaned,
            "prompt": prompt,
            "stt_ms": stt_ms,
            "created_at": time.time(),
        }
        if queue_for_ui:
            with self._lock:
                self._pending_dispatches.append(dispatch)
        self._push_feed("ag", "已交给 Antigravity AI 执行...", f"识别 {stt_ms}ms" if stt_ms else "Antigravity")
        self._set_status("tool", "Antigravity AI 执行中...", latency=f"STT {stt_ms}ms" if stt_ms else "Antigravity", orb_caption="Antigravity 执行中...")
        return {"ok": True, "route": "antigravity", "dispatch": dispatch}

    def ack_dispatch(self, dispatch_id: str, reset_status: bool = False) -> dict[str, Any]:
        with self._lock:
            kept = [d for d in self._pending_dispatches if d["id"] != dispatch_id]
            self._pending_dispatches = collections.deque(kept, maxlen=8)
        if reset_status and not self._ptt_active:
            lbl = "自由对话中 · 直接开口说话" if self.config.voice_mode == "handsfree" else "就绪 · 请在对话右侧栏「+」打开以直连反重力"
            self._set_status("ready", lbl)
        return {"ok": True}

    def report_ui_binding(self, can_send_message: bool, view_id: str = "") -> None:
        """Track bound conversation views with a lease so unbound Global views never clobber Aux Panes."""
        now = time.monotonic()
        lease_sec = 20.0
        vid = (view_id or "").strip()
        with self._lock:
            # Prune stale bound views (closed tabs)
            stale = [k for k, ts in self._bound_views.items() if (now - ts) > lease_sec]
            for k in stale:
                del self._bound_views[k]
            if can_send_message:
                self._bound_views[vid or "__default_bound__"] = now
            elif vid:
                self._bound_views.pop(vid, None)
            self._ui_can_send_message = bool(self._bound_views)

    def is_ui_bound(self) -> bool:
        now = time.monotonic()
        lease_sec = 20.0
        with self._lock:
            stale = [k for k, ts in self._bound_views.items() if (now - ts) > lease_sec]
            for k in stale:
                del self._bound_views[k]
            if self._bound_views:
                self._ui_can_send_message = True
                return True
            self._ui_can_send_message = False
            return False

    def speak(self, text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            return

        def _on_start() -> None:
            self._set_status("speaking", f"播报：{cleaned[:20]}", orb_caption=cleaned[:22])

        def _on_done() -> None:
            # Wait briefly for audio buffer to finish draining, then return to ready
            def _wait_drain() -> None:
                deadline = time.monotonic() + 8.0
                while self.audio.is_playing and time.monotonic() < deadline:
                    time.sleep(0.08)
                if not self._ptt_active:
                    self._set_status("ready", self._ready_status_text())
            threading.Thread(target=_wait_drain, daemon=True).start()

        self.speaker.speak_async(
            cleaned,
            voice_id=self.config.tts_voice,
            rate=self.config.tts_rate,
            on_start=_on_start,
            on_done=_on_done,
        )

    def stop_speaking(self) -> dict[str, Any]:
        self.speaker.stop_speaking()
        if not self._ptt_active:
            self._set_status("ready", self._ready_status_text())
        return {"ok": True}

    def preview_voice(self, voice_id: str) -> dict[str, Any]:
        self.ensure_started()
        vid = normalize_voice_id(voice_id)

        def _cb(msg: str) -> None:
            with self._lock:
                self._preview_status = msg
            if "正在试听" in msg:
                short = vid.split("-")[-1].replace("Neural", "") if "-" in vid else "本地音色"
                self.orb.set_state("speaking", caption=f"试听 {short}")
            elif "已播放" in msg or "失败" in msg:
                threading.Timer(1.8, lambda: self.orb.set_state("ready")).start()

        self.speaker.preview_async(vid, on_state=_cb)
        return {"ok": True, "voice_id": vid}

    def capture_ptt_key(self, timeout_sec: float = 6.0) -> dict[str, Any]:
        self.ensure_started()
        with self._lock:
            self._hotkey_capture_status = "请按下想要的按键、组合键或鼠标侧键（Esc 取消）..."
        captured = self.hotkeys.capture_next_hotkey(timeout_sec=timeout_sec)
        if not captured:
            with self._lock:
                self._hotkey_capture_status = "已取消录入（保留原热键）"
            snap = self.get_state_snapshot(include_devices=False)
            snap["captured"] = None
            return snap
        norm = self.hotkeys.set_ptt_keys([captured])
        self.config.ptt_keys = norm
        self.config.save()
        pretty = format_ptt_keys(norm)
        with self._lock:
            self._hotkey_capture_status = f"✓ 已绑定热键：{pretty}"
        self._push_feed("sys", f"按住说话热键已修改为：{pretty}")
        self._set_status("ready", self._ready_status_text())
        snap = self.get_state_snapshot(include_devices=False)
        snap["captured"] = captured
        return snap

    def toggle_voice_mode(self) -> dict[str, Any]:
        nxt = "handsfree" if self.config.voice_mode == "ptt" else "ptt"
        return self.update_settings({"voice_mode": nxt})

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        self.ensure_started()
        old_in = self.config.input_device
        old_out = self.config.output_device

        # Enforce Antigravity-only AI engine always!
        self.config.ai_engine = ANTIGRAVITY_AI_ENGINE_ID

        if "local_reflex_enabled" in patch:
            self.config.local_reflex_enabled = bool(patch["local_reflex_enabled"])
        if "tts_voice" in patch and patch["tts_voice"]:
            self.config.tts_voice = normalize_voice_id(str(patch["tts_voice"]))
        if "ptt_keys" in patch and patch["ptt_keys"]:
            norm_keys = self.hotkeys.set_ptt_keys(patch["ptt_keys"])
            self.config.ptt_keys = norm_keys
            pretty = format_ptt_keys(norm_keys)
            with self._lock:
                self._hotkey_capture_status = f"✓ 当前热键：{pretty}"
            self._push_feed("sys", f"按住说话热键已切换为：{pretty}")
        if "tts_rate" in patch and patch["tts_rate"]:
            self.config.tts_rate = str(patch["tts_rate"])
        if "tts_muted" in patch:
            self.config.tts_muted = bool(patch["tts_muted"])
            self.audio.set_output_muted(self.config.tts_muted)
            if self.config.tts_muted:
                self.config.reply_policy = "silent"
            elif self.config.reply_policy == "silent":
                self.config.reply_policy = "smart"
        if "reply_policy" in patch and patch["reply_policy"] in ("smart", "always", "silent"):
            self.config.reply_policy = str(patch["reply_policy"])
            self.config.tts_muted = self.config.reply_policy == "silent"
            self.audio.set_output_muted(self.config.tts_muted)
        if "voice_mode" in patch and patch["voice_mode"] in ("ptt", "handsfree"):
            self.config.voice_mode = str(patch["voice_mode"])
            self._ptt_active = False
            self._hf_speaking = False
            self.audio.set_capture_enabled(self.config.voice_mode == "handsfree")
        if "gemini_orb_mode" in patch and patch["gemini_orb_mode"] in ("always", "active", "off"):
            self.config.gemini_orb_mode = str(patch["gemini_orb_mode"])
            self.orb.set_mode(self.config.gemini_orb_mode)
            if self.config.gemini_orb_mode == "always":
                self.orb.show_tool_caption("Gemini 流光 · 常驻开启", 2.0)
            elif self.config.gemini_orb_mode == "active":
                self.orb.show_tool_caption("Gemini 流光 · 交互浮现", 2.0)
        if "show_visual_overlay" in patch:
            self.config.show_visual_overlay = bool(patch["show_visual_overlay"])
        if "allow_shell" in patch:
            self.config.allow_shell = bool(patch["allow_shell"])
        if "input_device" in patch:
            val = patch["input_device"]
            self.config.input_device = None if val in (None, "", "default") else int(val)
        if "output_device" in patch:
            val = patch["output_device"]
            self.config.output_device = None if val in (None, "", "default") else int(val)

        if self.config.input_device != old_in or self.config.output_device != old_out:
            self.audio.input_device = self.config.input_device
            self.audio.output_device = self.config.output_device
            try:
                self.audio.start()
                self.audio.set_capture_enabled(self.config.voice_mode == "handsfree")
            except Exception as e:
                self._push_feed("sys", f"切换音频设备失败：{e}")

        self.config.save()
        self._set_status("ready", self._ready_status_text())
        return self.get_state_snapshot(include_devices=True)

    def get_state_snapshot(self, include_devices: bool = False) -> dict[str, Any]:
        self.ensure_started()
        with self._lock:
            snap: dict[str, Any] = {
                "ai_engine": {
                    "id": ANTIGRAVITY_AI_ENGINE_ID,
                    "label": ANTIGRAVITY_AI_ENGINE_LABEL,
                    "locked": True,
                },
                "connected": True,
                "ag_bridge_available": is_bridge_available(),
                "uptime_sec": int(max(0.0, time.monotonic() - self._started_at)),
                "orb_visible": bool(self.orb.is_visible),
                "status": self._status,
                "status_text": self._status_text,
                "last_latency": self._last_latency,
                "preview_status": self._preview_status,
                "hotkey_capture_status": self._hotkey_capture_status,
                "ptt_label": format_ptt_keys(self.config.ptt_keys),
                "hotkey_presets": PTT_HOTKEY_PRESETS,
                "mic_level": round(float(self.audio.mic_level), 3),
                "out_level": round(float(self.audio.out_level), 3),
                "is_playing": bool(self.audio.is_playing),
                "listening": bool(self._ptt_active or self._hf_speaking),
                "config": {
                    "ai_engine": ANTIGRAVITY_AI_ENGINE_ID,
                    "local_reflex_enabled": self.config.local_reflex_enabled,
                    "tts_voice": self.config.tts_voice,
                    "tts_rate": self.config.tts_rate,
                    "tts_muted": self.config.tts_muted,
                    "reply_policy": self.config.reply_policy,
                    "voice_mode": self.config.voice_mode,
                    "gemini_orb_mode": self.config.gemini_orb_mode,
                    "show_visual_overlay": self.config.show_visual_overlay,
                    "allow_shell": self.config.allow_shell,
                    "input_device": self.config.input_device,
                    "output_device": self.config.output_device,
                    "ptt_keys": self.config.ptt_keys,
                },
                "feed": list(self._feed)[-24:],
                "pending_dispatches": list(self._pending_dispatches),
                "voices": [{"id": vid, "label": lbl} for vid, lbl in EDGE_TTS_VOICES],
            }
        if include_devices:
            ins, outs = list_audio_devices()
            snap["devices"] = {
                "inputs": [{"id": None, "name": "默认麦克风"}] + [{"id": i, "name": n} for i, n in ins],
                "outputs": [{"id": None, "name": "默认扬声器/耳机"}] + [{"id": i, "name": n} for i, n in outs],
            }
        return snap


# ---- Instantiate MCP Server ----
mcp = MCPServer("skydive")
runtime = SkyDiveRuntime()

PANE_META = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "SkyDive 语音", "hideFloatingComposer": True},
            {"type": "global", "title": "SkyDive 语音"},
        ]
    },
}
APP_ONLY_META = {"ui": {"visibility": ["app"]}}


@mcp.resource(
    APP_URI,
    name="SkyDive Antigravity Voice App",
    mime_type="text/html;profile=mcp-app",
    meta={"ui": {"prefersBorder": False}},
)
def skydive_app_html() -> str:
    html_path = Path(os.environ.get("SKYDIVE_APP_HTML", str(DEFAULT_HTML_PATH)))
    if not html_path.exists():
        return "<html><body><h3>SkyDive UI bundle missing</h3></body></html>"
    return html_path.read_text(encoding="utf-8")


# ==== Entrypoint Tool (Opens SkyDive inside Antigravity Side Pane / Sidebar) ====

@mcp.tool(
    name="open_skydive",
    title="SkyDive 语音助手",
    description="在 Antigravity 侧栏或全页中打开 SkyDive 极速语音桌面控制面板（仅使用 Antigravity 内置 AI，无需外部 API Key）。",
    meta=PANE_META,
    structured_output=False,
)
def open_skydive(action_note: str = "") -> types.CallToolResult:
    if action_note:
        runtime._push_feed("ai", action_note, "Antigravity")
    snap = runtime.get_state_snapshot(include_devices=True)
    bridge_note = "（全局直连可用）" if is_bridge_available() else "（对话右侧栏直连反重力）"
    return _tool_result(
        f"已打开 SkyDive 语音控制面板（反重力专属内置 AI 模式{bridge_note}）。",
        structured=snap,
    )


# ==== Model-Callable Fast Windows Desktop Tools (Driven by Antigravity AI) ====

@mcp.tool(
    name="speak_reply",
    description="用 SkyDive 选定的中文神经音色大声朗读简短回复给用户，并触发屏幕上方 Gemini 流光动效。处理完 [SkyDive 语音指令] 后务必调用。",
    structured_output=False,
)
def speak_reply(text: str) -> types.CallToolResult:
    runtime.ensure_started()
    runtime._push_feed("ai", text, "Antigravity 语音播报")
    runtime.speak(text)
    return _tool_result(json.dumps({"ok": True, "spoken": text}, ensure_ascii=False))


@mcp.tool(
    name="desktop_open_app",
    description="毫秒级打开或切换 Windows 应用（微信、QQ、浏览器、记事本、计算器、终端、设置、VS Code、网易云音乐、WPS、B站等）。",
    structured_output=False,
)
def desktop_open_app(name: str, focus_if_running: bool = True) -> types.CallToolResult:
    t0 = time.perf_counter()
    res = runtime.apps.open_app(name, focus_if_running=focus_if_running)
    ms = int((time.perf_counter() - t0) * 1000)
    runtime._push_feed("ag", f"open_app({name})", f"{ms}ms")
    runtime.orb.show_tool_caption(f"› 打开 {name} ({ms}ms)")
    return _tool_result(json.dumps(res, ensure_ascii=False))


@mcp.tool(
    name="desktop_open_url",
    description="在默认浏览器中快速打开网址或搜索关键词（bing/baidu/google/bilibili/youtube/github/zhihu）。",
    structured_output=False,
)
def desktop_open_url(query: str, is_search: bool = False, engine: str = "bing") -> types.CallToolResult:
    t0 = time.perf_counter()
    res = open_url_or_search(query, engine=engine, is_search=is_search)
    ms = int((time.perf_counter() - t0) * 1000)
    runtime._push_feed("ag", f"open_url({query[:24]})", f"{ms}ms")
    return _tool_result(json.dumps(res, ensure_ascii=False))


@mcp.tool(
    name="desktop_volume_media",
    description="瞬间控制 Windows 系统音量和媒体播放：get/set/up/down/mute/unmute/toggle_mute/play_pause/next/prev/stop。",
    structured_output=False,
)
def desktop_volume_media(action: str, level: Optional[int] = None) -> types.CallToolResult:
    t0 = time.perf_counter()
    res = control_media_or_volume(action, level=level)
    ms = int((time.perf_counter() - t0) * 1000)
    runtime._push_feed("ag", f"volume({action})", f"{ms}ms")
    return _tool_result(json.dumps(res, ensure_ascii=False))


@mcp.tool(
    name="desktop_window_control",
    description="管理 Windows 窗口：list/active/focus/minimize/maximize/restore/close/snap_left/snap_right/show_desktop。",
    structured_output=False,
)
def desktop_window_control(action: str, target: str = "") -> types.CallToolResult:
    t0 = time.perf_counter()
    res = control_window(action, target)
    ms = int((time.perf_counter() - t0) * 1000)
    runtime._push_feed("ag", f"window({action} {target})", f"{ms}ms")
    return _tool_result(json.dumps(res, ensure_ascii=False))


@mcp.tool(
    name="desktop_type_text",
    description="向当前光标位置瞬间输入任意中文、英文或长文本（无损保留原剪贴板），可选输入后自动回车。",
    structured_output=False,
)
def desktop_type_text(text: str, press_enter: bool = False) -> types.CallToolResult:
    t0 = time.perf_counter()
    res = type_text_fast(text, press_enter=press_enter)
    ms = int((time.perf_counter() - t0) * 1000)
    runtime._push_feed("ag", f"type_text({text[:18]})", f"{ms}ms")
    return _tool_result(json.dumps(res, ensure_ascii=False))


@mcp.tool(
    name="desktop_press_hotkey",
    description="按下 Windows 按键或快捷键组合，例如 ctrl+c、ctrl+v、ctrl+s、alt+f4、enter、escape、win+d。",
    structured_output=False,
)
def desktop_press_hotkey(combo: str) -> types.CallToolResult:
    res = press_hotkey(combo)
    runtime._push_feed("ag", f"hotkey({combo})")
    return _tool_result(json.dumps(res, ensure_ascii=False))


@mcp.tool(
    name="desktop_clipboard",
    description="读取(read)或写入(write) Windows 剪贴板文本。",
    structured_output=False,
)
def desktop_clipboard(action: str, text: str = "") -> types.CallToolResult:
    res = clipboard_control(action, text)
    return _tool_result(json.dumps(res, ensure_ascii=False))


@mcp.tool(
    name="desktop_inspect_window",
    description="【Tier 1 快通道 ~80ms】通过 Windows UI Automation 读取当前活动窗口的可交互按钮/输入框/菜单及编号与归一化坐标，点击软件控件优先用它。",
    structured_output=False,
)
def desktop_inspect_window(max_elements: int = 55) -> types.CallToolResult:
    res = runtime.uia.inspect_active_window(max_elements=max_elements)
    runtime._push_feed("ag", f"inspect_window({res.get('count', 0)}控件)", f"{res.get('elapsed_ms', 0)}ms")
    return _tool_result(json.dumps(res, ensure_ascii=False))


@mcp.tool(
    name="desktop_click_element",
    description="【Tier 1 快通道】按名称关键词或 desktop_inspect_window 返回的 element_id 精准点击当前窗口控件，可选点击后直接输入文字并回车。",
    structured_output=False,
)
def desktop_click_element(
    query: str = "",
    element_id: Optional[int] = None,
    double_click: bool = False,
    right_click: bool = False,
    type_after: str = "",
    press_enter: bool = False,
) -> types.CallToolResult:
    res = runtime.uia.click_element(
        query=query,
        element_id=element_id,
        double_click=double_click,
        right_click=right_click,
        type_after=type_after,
        press_enter=press_enter,
    )
    runtime._push_feed("ag", f"click_element({query or element_id})")
    return _tool_result(json.dumps(res, ensure_ascii=False))


@mcp.tool(
    name="desktop_look_at_screen",
    description="【Tier 2 视觉通道 ~70ms】抓取当前屏幕画面（full 或 active_window）直接返回图像给你查看，画面边缘附带 0-1000 坐标刻度方便精准点击。",
    structured_output=False,
)
def desktop_look_at_screen(region: str = "full") -> types.CallToolResult:
    frame = capture_screen_frame(
        region=region,
        max_width=runtime.config.vision_max_width,
        quality=runtime.config.vision_jpeg_quality,
        draw_grid=True,
    )
    runtime._push_feed("ag", f"look_at_screen({region})", f"{frame.elapsed_ms}ms")
    info = json.dumps(
        {
            "ok": True,
            "region": region,
            "active_window": frame.active_window,
            "resolution": f"{frame.bounds.width}x{frame.bounds.height}",
            "capture_ms": frame.elapsed_ms,
        },
        ensure_ascii=False,
    )
    return types.CallToolResult(
        content=[
            types.TextContent(type="text", text=info),
            types.ImageContent(type="image", data=frame.b64_jpeg, mime_type="image/jpeg"),
        ]
    )


@mcp.tool(
    name="desktop_mouse_action",
    description="使用归一化坐标 (0-1000，左上角 0,0，右下角 1000,1000) 执行鼠标点击/双击/右键/移动/滚轮/拖拽。",
    structured_output=False,
)
def desktop_mouse_action(
    action: str,
    x: Optional[float] = None,
    y: Optional[float] = None,
    x2: Optional[float] = None,
    y2: Optional[float] = None,
    scroll_amount: int = -4,
) -> types.CallToolResult:
    res = mouse_action(
        action=action,
        x=x,
        y=y,
        x2=x2,
        y2=y2,
        normalized=True,
        scroll_amount=scroll_amount,
    )
    runtime._push_feed("ag", f"mouse({action} {x},{y})")
    return _tool_result(json.dumps(res, ensure_ascii=False))


@mcp.tool(
    name="desktop_system_action",
    description="获取时间与系统状态(status_and_time)、锁屏(lock_screen)、区域截屏(screenshot_clipboard)。",
    structured_output=False,
)
def desktop_system_action(action: str = "status_and_time") -> types.CallToolResult:
    act = (action or "").strip().lower()
    if act == "status_and_time":
        import psutil
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S %A")
        win = get_active_window_info()
        batt = psutil.sensors_battery()
        res = {
            "ok": True,
            "time": now,
            "cpu_percent": psutil.cpu_percent(interval=0.05),
            "memory_percent": psutil.virtual_memory().percent,
            "battery": f"{batt.percent}% ({'充电中' if batt.power_plugged else '电池'})" if batt else "台式机",
            "active_window": f"{win.title} ({win.process})" if win else "",
        }
        return _tool_result(json.dumps(res, ensure_ascii=False))
    if act == "lock_screen":
        import ctypes
        ctypes.windll.user32.LockWorkStation()
        return _tool_result(json.dumps({"ok": True, "action": "lock_screen"}))
    if act == "screenshot_clipboard":
        return _tool_result(json.dumps(press_hotkey("win+shift+s"), ensure_ascii=False))
    chk = check_system_action(act)
    return _tool_result(json.dumps({"ok": False, "error": chk.reason or f"不支持的系统操作: {action}"}, ensure_ascii=False))


# ==== App-Only Tools (Visible ONLY to our Antigravity UI Panel, hidden from AI model) ====

@mcp.tool(name="app_get_state", meta=APP_ONLY_META, structured_output=False)
def app_get_state(
    include_devices: bool = False,
    can_send_message: Optional[bool] = None,
    view_id: str = "",
) -> types.CallToolResult:
    if can_send_message is not None:
        runtime.report_ui_binding(bool(can_send_message), view_id=view_id)
    snap = runtime.get_state_snapshot(include_devices=include_devices)
    return _tool_result("ok", structured=snap)


@mcp.tool(name="app_ptt_start", meta=APP_ONLY_META, structured_output=False)
def app_ptt_start() -> types.CallToolResult:
    res = runtime.ptt_start()
    return _tool_result("listening", structured=res)


@mcp.tool(name="app_ptt_stop", meta=APP_ONLY_META, structured_output=False)
def app_ptt_stop() -> types.CallToolResult:
    res = runtime.ptt_stop()
    return _tool_result("stopped", structured=res)


@mcp.tool(name="app_submit_command", meta=APP_ONLY_META, structured_output=False)
def app_submit_command(text: str, can_send_message: Optional[bool] = None) -> types.CallToolResult:
    res = runtime.handle_command(text, stt_ms=0, queue_for_ui=False, can_send_message=can_send_message)
    return _tool_result("dispatched", structured=res)


@mcp.tool(name="app_ack_dispatch", meta=APP_ONLY_META, structured_output=False)
def app_ack_dispatch(dispatch_id: str, reset_status: bool = False) -> types.CallToolResult:
    return _tool_result("acked", structured=runtime.ack_dispatch(dispatch_id, reset_status=reset_status))


@mcp.tool(name="app_stop_speaking", meta=APP_ONLY_META, structured_output=False)
def app_stop_speaking() -> types.CallToolResult:
    return _tool_result("stopped", structured=runtime.stop_speaking())


@mcp.tool(name="app_preview_voice", meta=APP_ONLY_META, structured_output=False)
def app_preview_voice(voice_id: str) -> types.CallToolResult:
    return _tool_result("previewing", structured=runtime.preview_voice(voice_id))


@mcp.tool(name="app_capture_ptt_key", meta=APP_ONLY_META, structured_output=False)
def app_capture_ptt_key(timeout_sec: float = 6.0) -> types.CallToolResult:
    return _tool_result("captured", structured=runtime.capture_ptt_key(timeout_sec=timeout_sec))


@mcp.tool(name="app_update_settings", meta=APP_ONLY_META, structured_output=False)
def app_update_settings(
    local_reflex_enabled: Optional[bool] = None,
    tts_voice: Optional[str] = None,
    tts_rate: Optional[str] = None,
    tts_muted: Optional[bool] = None,
    reply_policy: Optional[str] = None,
    voice_mode: Optional[str] = None,
    ptt_keys: Optional[list[str]] = None,
    gemini_orb_mode: Optional[str] = None,
    show_visual_overlay: Optional[bool] = None,
    allow_shell: Optional[bool] = None,
    input_device: Optional[str] = None,
    output_device: Optional[str] = None,
) -> types.CallToolResult:
    patch: dict[str, Any] = {}
    for k, v in (
        ("local_reflex_enabled", local_reflex_enabled),
        ("tts_voice", tts_voice),
        ("tts_rate", tts_rate),
        ("tts_muted", tts_muted),
        ("reply_policy", reply_policy),
        ("voice_mode", voice_mode),
        ("ptt_keys", ptt_keys),
        ("gemini_orb_mode", gemini_orb_mode),
        ("show_visual_overlay", show_visual_overlay),
        ("allow_shell", allow_shell),
        ("input_device", input_device),
        ("output_device", output_device),
    ):
        if v is not None:
            patch[k] = v
    snap = runtime.update_settings(patch)
    return _tool_result("saved", structured=snap)


def main() -> None:
    # Pre-warm voice engine, orb, and hotkeys immediately so SkyDive is always live with zero cold start
    threading.Thread(target=runtime.ensure_started, daemon=True, name="SkyDiveBoot").start()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
