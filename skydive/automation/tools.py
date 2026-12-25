"""Unified tool declarations and fast execution dispatcher for Gemini Live."""

from __future__ import annotations

import ctypes
import datetime
import json
import os
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from ..config import AppConfig
from ..safety import ConfirmationGate, check_shell_command, check_system_action
from .apps import AppLauncher, open_url_or_search
from .input_ctrl import clipboard_control, mouse_action, press_hotkey, type_text_fast
from .uia_engine import UIAEngine
from .vision import CapturedFrame, capture_screen_frame
from .volume import control_media_or_volume
from .win_dpi import get_primary_screen_bounds, norm_to_screen
from .windows import control_window, get_active_window_info


@dataclass
class ToolEvent:
    name: str
    args: dict[str, Any]
    ok: bool
    elapsed_ms: int
    summary: str


class DesktopToolSuite:
    """Fast tiered desktop tool suite exposed to Gemini Live."""

    def __init__(
        self,
        config: AppConfig,
        confirm_gate: Optional[ConfirmationGate] = None,
        on_visual_cue: Optional[Callable[[int, int, str], None]] = None,
        on_annotate: Optional[Callable[[dict[str, Any]], None]] = None,
        on_tool_event: Optional[Callable[[ToolEvent], None]] = None,
    ) -> None:
        self.config = config
        self.confirm_gate = confirm_gate or ConfirmationGate()
        self.on_visual_cue = on_visual_cue
        self.on_annotate = on_annotate
        self.on_tool_event = on_tool_event

        self.apps = AppLauncher()
        self.uia = UIAEngine()
        self._send_frame_cb: Optional[Callable[[CapturedFrame], Awaitable[None]]] = None

    def set_frame_sender(
        self, cb: Callable[[CapturedFrame], Awaitable[None]]
    ) -> None:
        """Hook invoked by look_at_screen to push a live JPEG frame into the Gemini session."""
        self._send_frame_cb = cb

    def get_tool_declarations(self) -> list[dict[str, Any]]:
        """Return Gemini Live Interactions function tool definitions."""
        tools: list[dict[str, Any]] = [
            {
                "type": "function",
                "name": "open_app",
                "description": (
                    "快速打开或切换到 Windows 应用（毫秒级，优先使用）。支持中英文名如：微信、QQ、浏览器、Edge、Chrome、"
                    "记事本、计算器、终端、资源管理器、设置、任务管理器、VS Code、网易云音乐、飞书、钉钉、WPS、B站等。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "应用名称、快捷方式名或文件路径"},
                        "focus_if_running": {
                            "type": "boolean",
                            "description": "如果应用已在运行是否直接切换焦点（默认 true）",
                        },
                    },
                    "required": ["name"],
                },
            },
            {
                "type": "function",
                "name": "open_url_or_search",
                "description": "在默认浏览器中快速打开网页或直接搜索关键词（支持 bing/baidu/google/bilibili/youtube/github/zhihu）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "网址、网站别名（如 B站/知乎）或搜索关键词"},
                        "is_search": {"type": "boolean", "description": "true 表示网页搜索，false 表示打开网址"},
                        "engine": {
                            "type": "string",
                            "enum": ["bing", "baidu", "google", "bilibili", "youtube", "github", "zhihu"],
                            "description": "搜索引擎，默认 bing",
                        },
                    },
                    "required": ["query"],
                },
            },
            {
                "type": "function",
                "name": "volume_media",
                "description": "瞬间控制 Windows 音量或媒体播放（<15ms）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["get", "set", "up", "down", "mute", "unmute", "toggle_mute", "play_pause", "next", "prev", "stop"],
                            "description": "操作类型",
                        },
                        "level": {
                            "type": "integer",
                            "description": "set 时为目标音量 0-100；up/down 时为步进幅度（默认 10）",
                        },
                    },
                    "required": ["action"],
                },
            },
            {
                "type": "function",
                "name": "window_control",
                "description": "快速管理 Windows 窗口：列出窗口、切换焦点、最小化、最大化、还原、关闭、左/右分屏、显示桌面。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["list", "active", "focus", "minimize", "maximize", "restore", "close", "snap_left", "snap_right", "show_desktop"],
                        },
                        "target": {"type": "string", "description": "目标窗口标题或进程名关键词；留空表示当前活动窗口"},
                    },
                    "required": ["action"],
                },
            },
            {
                "type": "function",
                "name": "type_text",
                "description": "向当前光标位置瞬间输入任意中文、英文或长文本（支持自动按回车发送）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "要输入的文本内容"},
                        "press_enter": {"type": "boolean", "description": "输入后是否立即按回车键（默认 false）"},
                    },
                    "required": ["text"],
                },
            },
            {
                "type": "function",
                "name": "press_hotkey",
                "description": "按下单个按键或快捷键组合，例如 'ctrl+c'、'ctrl+v'、'ctrl+s'、'ctrl+t'、'ctrl+w'、'alt+f4'、'enter'、'escape'、'win+d'。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "combo": {"type": "string", "description": "按键或组合键"},
                    },
                    "required": ["combo"],
                },
            },
            {
                "type": "function",
                "name": "clipboard",
                "description": "读取或写入 Windows 剪贴板文本。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["read", "write"]},
                        "text": {"type": "string", "description": "action='write' 时要写入的文本"},
                    },
                    "required": ["action"],
                },
            },
            {
                "type": "function",
                "name": "inspect_active_window",
                "description": (
                    "【Tier 1 快通道】通过 Windows UI Automation 在 ~100ms 内读取当前活动窗口的所有可交互按钮/输入框/菜单/链接及编号和归一化坐标。"
                    "当需要点击软件里的按钮或输入框时，优先用此工具，比截图快得多。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "max_elements": {"type": "integer", "description": "最多返回的控件数，默认 55"},
                    },
                },
            },
            {
                "type": "function",
                "name": "click_ui_element",
                "description": "【Tier 1 快通道】按名称或 inspect_active_window 返回的编号精准点击当前窗口内的控件，可选点击后直接输入文字并回车。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "控件名称关键词（如 '发送'、'搜索'、'新建'）"},
                        "element_id": {"type": "integer", "description": "上次 inspect_active_window 返回的编号"},
                        "double_click": {"type": "boolean"},
                        "right_click": {"type": "boolean"},
                        "type_after": {"type": "string", "description": "点击后立即输入的文本"},
                        "press_enter": {"type": "boolean", "description": "输入后是否按回车"},
                    },
                },
            },
            {
                "type": "function",
                "name": "look_at_screen",
                "description": (
                    "【Tier 2 视觉通道】实时抓取当前屏幕画面发送给你查看（<50ms）。"
                    "当你需要看到屏幕上的具体内容、文字、图片、视频，或者 UI Automation 找不到目标控件时调用。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "region": {
                            "type": "string",
                            "enum": ["full", "active_window"],
                            "description": "抓取全屏还是仅当前活动窗口，默认 full",
                        },
                    },
                },
            },
            {
                "type": "function",
                "name": "mouse_action",
                "description": (
                    "使用归一化屏幕坐标 (0-1000，左上角 0,0，右下角 1000,1000) 执行鼠标点击、双击、右键、滚轮或拖拽。"
                    "用于看屏后精准点击没有 UIA 标签的位置。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["click", "double_click", "right_click", "move", "scroll", "drag"],
                        },
                        "x": {"type": "number", "description": "归一化 X 坐标 (0-1000)"},
                        "y": {"type": "number", "description": "归一化 Y 坐标 (0-1000)"},
                        "x2": {"type": "number", "description": "drag 终点归一化 X (0-1000)"},
                        "y2": {"type": "number", "description": "drag 终点归一化 Y (0-1000)"},
                        "scroll_amount": {"type": "integer", "description": "滚轮刻度，正数向上滚，负数向下滚（默认 -4）"},
                    },
                    "required": ["action"],
                },
            },
            {
                "type": "function",
                "name": "annotate_screen",
                "description": (
                    "在用户屏幕上绘制半透明指引标注（圆圈或方框+文字说明，不阻挡鼠标点击，持续数秒后自动淡出），"
                    "用来向用户指示屏幕上某个按钮、区域或教学引导（Skydive 风格标注）。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "x": {"type": "number", "description": "中心或左上角归一化 X (0-1000)"},
                        "y": {"type": "number", "description": "中心或左上角归一化 Y (0-1000)"},
                        "label": {"type": "string", "description": "显示在屏幕上的简短中文提示标签"},
                        "kind": {"type": "string", "enum": ["ring", "box"], "description": "ring 圆形高亮，box 方框高亮"},
                        "width": {"type": "number", "description": "kind='box' 时的归一化宽度 (0-1000)"},
                        "height": {"type": "number", "description": "kind='box' 时的归一化高度 (0-1000)"},
                        "duration_sec": {"type": "number", "description": "显示秒数，默认 3.5"},
                    },
                    "required": ["x", "y", "label"],
                },
            },
            {
                "type": "function",
                "name": "system_action",
                "description": "执行系统级快捷操作：获取时间与系统状态、锁屏、截屏到剪贴板、打开系统设置，以及需确认的睡眠/关机/重启。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["status_and_time", "lock_screen", "screenshot_clipboard", "sleep", "shutdown", "restart"],
                        },
                    },
                    "required": ["action"],
                },
            },
        ]

        if self.config.allow_shell:
            tools.append(
                {
                    "type": "function",
                    "name": "run_shell",
                    "description": (
                        "执行简短的 Windows PowerShell 命令（查询文件、网络、系统信息、进程、创建文件夹等）。"
                        "破坏性操作（删除文件、修改注册表、关机等）会自动弹出确认条请用户批准。"
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {"type": "string", "description": "PowerShell 命令"},
                        },
                        "required": ["command"],
                    },
                }
            )
        return tools

    def _exec_system_action(self, action: str) -> dict[str, Any]:
        act = (action or "").strip().lower()
        if act == "status_and_time":
            import psutil
            now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S %A")
            win = get_active_window_info()
            batt = psutil.sensors_battery()
            return {
                "ok": True,
                "time": now,
                "cpu_percent": psutil.cpu_percent(interval=0.05),
                "memory_percent": psutil.virtual_memory().percent,
                "battery": f"{batt.percent}% ({'充电中' if batt.power_plugged else '电池'})" if batt else "台式机/无电池",
                "active_window": f"{win.title} ({win.process})" if win else "",
            }

        if act == "lock_screen":
            ctypes.windll.user32.LockWorkStation()
            return {"ok": True, "action": "lock_screen"}

        if act == "screenshot_clipboard":
            press_hotkey("win+shift+s")
            return {"ok": True, "action": "screenshot_snipping_tool"}

        check = check_system_action(act)
        if not check.safe and self.config.require_confirm_destructive:
            approved = self.confirm_gate.request_confirmation("高风险系统操作", check.reason)
            if not approved:
                return {"ok": False, "cancelled": True, "error": f"用户取消或超时未确认：{check.reason}"}

        if act == "sleep":
            ctypes.windll.powrprof.SetSuspendState(0, 1, 0)
            return {"ok": True, "action": "sleep"}
        if act == "shutdown":
            subprocess.Popen(["shutdown", "/s", "/t", "5"])
            return {"ok": True, "action": "shutdown_in_5s"}
        if act == "restart":
            subprocess.Popen(["shutdown", "/r", "/t", "5"])
            return {"ok": True, "action": "restart_in_5s"}
        return {"ok": False, "error": f"未知系统操作: {action}"}

    def _exec_run_shell(self, command: str) -> dict[str, Any]:
        if not self.config.allow_shell:
            return {"ok": False, "error": "配置已禁用 Shell 执行"}
        check = check_shell_command(command)
        if not check.safe and self.config.require_confirm_destructive:
            approved = self.confirm_gate.request_confirmation(
                "确认执行高风险命令", f"{check.reason}\n命令: {command}"
            )
            if not approved:
                return {"ok": False, "cancelled": True, "error": f"用户拒绝执行：{check.reason}"}
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                capture_output=True,
                text=True,
                timeout=12,
                encoding="utf-8",
                errors="replace",
                creationflags=0x08000000,  # CREATE_NO_WINDOW
            )
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            return {
                "ok": proc.returncode == 0,
                "returncode": proc.returncode,
                "stdout": out[:1500],
                "stderr": err[:600],
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "命令执行超过 12 秒已超时"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    async def execute(self, name: str, args: dict[str, Any]) -> str:
        """Execute a tool asynchronously without blocking audio loops, returning compact JSON string."""
        import asyncio

        args = args or {}
        t0 = time.perf_counter()
        result: dict[str, Any]

        try:
            if name == "look_at_screen":
                region = str(args.get("region", "full"))
                frame = await asyncio.to_thread(
                    capture_screen_frame,
                    region,
                    self.config.vision_max_width,
                    self.config.vision_jpeg_quality,
                    True,
                )
                if self._send_frame_cb is not None:
                    await self._send_frame_cb(frame)
                result = {
                    "ok": True,
                    "sent_image": True,
                    "region": region,
                    "active_window": frame.active_window,
                    "resolution": f"{frame.bounds.width}x{frame.bounds.height}",
                    "capture_ms": frame.elapsed_ms,
                    "note": "最新屏幕图像已通过视频帧发送，请直接结合画面回答或用归一化 0-1000 坐标操作。",
                }
            elif name == "annotate_screen":
                bounds = get_primary_screen_bounds()
                px, py = norm_to_screen(float(args.get("x", 500)), float(args.get("y", 500)), bounds)
                w_px = int(round((float(args.get("width", 120)) / 1000.0) * bounds.width))
                h_px = int(round((float(args.get("height", 80)) / 1000.0) * bounds.height))
                payload = {
                    "x": px,
                    "y": py,
                    "w": w_px,
                    "h": h_px,
                    "label": str(args.get("label", "")),
                    "kind": str(args.get("kind", "ring")),
                    "duration": float(args.get("duration_sec", 3.5)),
                }
                if self.on_annotate:
                    self.on_annotate(payload)
                result = {"ok": True, "annotated": payload["label"], "px": [px, py]}
            else:
                result = await asyncio.to_thread(self._execute_sync, name, args)
        except Exception as e:
            result = {"ok": False, "error": f"{type(e).__name__}: {e}"}

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        ok = bool(result.get("ok", False))
        summary = self._summarize(name, args, result)
        if self.on_tool_event:
            try:
                self.on_tool_event(ToolEvent(name=name, args=args, ok=ok, elapsed_ms=elapsed_ms, summary=summary))
            except Exception:
                pass
        return json.dumps(result, ensure_ascii=False)

    def _execute_sync(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        cue = self.on_visual_cue if self.config.show_visual_overlay else None
        if name == "open_app":
            return self.apps.open_app(
                str(args.get("name", "")),
                focus_if_running=bool(args.get("focus_if_running", True)),
            )
        if name == "open_url_or_search":
            return open_url_or_search(
                str(args.get("query", "")),
                engine=str(args.get("engine", "bing")),
                is_search=bool(args.get("is_search", False)),
            )
        if name == "volume_media":
            lvl = args.get("level")
            return control_media_or_volume(
                str(args.get("action", "get")),
                level=int(lvl) if lvl is not None else None,
            )
        if name == "window_control":
            return control_window(str(args.get("action", "list")), str(args.get("target", "")))
        if name == "type_text":
            return type_text_fast(str(args.get("text", "")), press_enter=bool(args.get("press_enter", False)))
        if name == "press_hotkey":
            return press_hotkey(str(args.get("combo", "")))
        if name == "clipboard":
            return clipboard_control(str(args.get("action", "read")), str(args.get("text", "")))
        if name == "inspect_active_window":
            return self.uia.inspect_active_window(max_elements=int(args.get("max_elements", 55)))
        if name == "click_ui_element":
            eid = args.get("element_id")
            return self.uia.click_element(
                query=str(args.get("query", "")),
                element_id=int(eid) if eid is not None else None,
                double_click=bool(args.get("double_click", False)),
                right_click=bool(args.get("right_click", False)),
                type_after=str(args.get("type_after", "")),
                press_enter=bool(args.get("press_enter", False)),
                on_visual_cue=cue,
            )
        if name == "mouse_action":
            return mouse_action(
                action=str(args.get("action", "click")),
                x=args.get("x"),
                y=args.get("y"),
                x2=args.get("x2"),
                y2=args.get("y2"),
                normalized=True,
                scroll_amount=int(args.get("scroll_amount", -4)),
                on_visual_cue=cue,
            )
        if name == "system_action":
            return self._exec_system_action(str(args.get("action", "status_and_time")))
        if name == "run_shell":
            return self._exec_run_shell(str(args.get("command", "")))
        return {"ok": False, "error": f"未知工具: {name}"}

    @staticmethod
    def _summarize(name: str, args: dict[str, Any], result: dict[str, Any]) -> str:
        arg_preview = ""
        if args:
            first_v = next(iter(args.values()))
            arg_preview = str(first_v)[:28]
        if not result.get("ok"):
            return f"{name}({arg_preview}) -> 失败: {str(result.get('error', ''))[:40]}"
        return f"{name}({arg_preview})"
