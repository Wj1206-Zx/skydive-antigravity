"""Fast Win32 keyboard, Unicode typing, clipboard, and precision mouse input."""

from __future__ import annotations

import ctypes
import time
from typing import Callable, Optional

import pyperclip
import win32api
import win32con

from .win_dpi import enable_dpi_awareness, get_primary_screen_bounds, norm_to_screen

_user32 = ctypes.windll.user32

# Key name -> Win32 Virtual-Key code
VK_MAP: dict[str, int] = {
    "ctrl": 0x11, "control": 0x11, "lctrl": 0xA2, "rctrl": 0xA3,
    "alt": 0x12, "menu": 0x12, "lalt": 0xA4, "ralt": 0xA5,
    "shift": 0x10, "lshift": 0xA0, "rshift": 0xA1,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "super": 0x5B, "cmd": 0x5B,
    "enter": 0x0D, "return": 0x0D,
    "esc": 0x1B, "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08, "bs": 0x08,
    "delete": 0x2E, "del": 0x2E,
    "insert": 0x2D, "ins": 0x2D,
    "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pgup": 0x21,
    "pagedown": 0x22, "pgdn": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "capslock": 0x14, "printscreen": 0x2C, "prtsc": 0x2C,
    "minus": 0xBD, "-": 0xBD, "plus": 0xBB, "=": 0xBB,
    "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE,
    ",": 0xBC, ".": 0xBE, "/": 0xBF, "\\": 0xDC, "`": 0xC0,
}
for _i in range(1, 13):
    VK_MAP[f"f{_i}"] = 0x6F + _i
for _ch in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_ch] = ord(_ch.upper())
for _d in "0123456789":
    VK_MAP[_d] = ord(_d)

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_EXTENDEDKEY = 0x0001
_EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0xA3, 0xA5}


def _key_down(vk: int) -> None:
    flags = KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0
    _user32.keybd_event(vk, 0, flags, 0)


def _key_up(vk: int) -> None:
    flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0)
    _user32.keybd_event(vk, 0, flags, 0)


def press_hotkey(combo: str) -> dict:
    """Press a key or key combination like 'ctrl+c', 'alt+tab', 'enter', 'ctrl+shift+t'."""
    raw = (combo or "").strip().lower()
    if not raw:
        return {"ok": False, "error": "快捷键不能为空"}
    parts = [p.strip() for p in raw.replace("-", "+").split("+") if p.strip()]
    vks: list[int] = []
    for p in parts:
        vk = VK_MAP.get(p)
        if vk is None:
            return {"ok": False, "error": f"不支持的按键名称: {p}"}
        vks.append(vk)

    for vk in vks:
        _key_down(vk)
        time.sleep(0.008)
    for vk in reversed(vks):
        _key_up(vk)
        time.sleep(0.006)
    return {"ok": True, "hotkey": combo}


def type_text_fast(text: str, press_enter: bool = False) -> dict:
    """Type any Unicode/Chinese text instantly via clipboard paste with clipboard restore."""
    if text is None:
        return {"ok": False, "error": "text is None"}
    prev_clip: Optional[str] = None
    try:
        prev_clip = pyperclip.paste()
    except Exception:
        prev_clip = None

    try:
        pyperclip.copy(text)
        time.sleep(0.015)
        press_hotkey("ctrl+v")
        time.sleep(0.03)
        if press_enter:
            press_hotkey("enter")
    finally:
        if prev_clip is not None:
            try:
                time.sleep(0.05)
                pyperclip.copy(prev_clip)
            except Exception:
                pass
    return {"ok": True, "typed_len": len(text), "pressed_enter": press_enter}


def clipboard_control(action: str, text: str = "") -> dict:
    act = (action or "").strip().lower()
    if act in ("read", "get"):
        try:
            content = pyperclip.paste()
            return {"ok": True, "text": content[:2000], "length": len(content)}
        except Exception as e:
            return {"ok": False, "error": str(e)}
    if act in ("write", "set", "copy"):
        try:
            pyperclip.copy(text)
            return {"ok": True, "length": len(text)}
        except Exception as e:
            return {"ok": False, "error": str(e)}
    return {"ok": False, "error": f"未知剪贴板操作: {action}"}


def _move_cursor(px: int, py: int) -> None:
    enable_dpi_awareness()
    win32api.SetCursorPos((int(px), int(py)))


def mouse_action(
    action: str,
    x: Optional[float] = None,
    y: Optional[float] = None,
    x2: Optional[float] = None,
    y2: Optional[float] = None,
    normalized: bool = True,
    scroll_amount: int = -3,
    on_visual_cue: Optional[Callable[[int, int, str], None]] = None,
) -> dict:
    """Fast precision mouse actions using normalized 0..1000 or physical pixel coordinates."""
    enable_dpi_awareness()
    act = (action or "").strip().lower()
    bounds = get_primary_screen_bounds()

    def _to_px(vx: Optional[float], vy: Optional[float]) -> Optional[tuple[int, int]]:
        if vx is None or vy is None:
            return None
        if normalized:
            return norm_to_screen(vx, vy, bounds)
        return int(round(vx)), int(round(vy))

    pt = _to_px(x, y)
    if pt is not None:
        _move_cursor(pt[0], pt[1])
        time.sleep(0.015)

    cur_x, cur_y = win32api.GetCursorPos()

    if act == "move":
        if on_visual_cue:
            on_visual_cue(cur_x, cur_y, "move")
        return {"ok": True, "action": "move", "px": [cur_x, cur_y]}

    if act == "click":
        if on_visual_cue:
            on_visual_cue(cur_x, cur_y, "click")
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        time.sleep(0.015)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        return {"ok": True, "action": "click", "px": [cur_x, cur_y]}

    if act == "double_click":
        if on_visual_cue:
            on_visual_cue(cur_x, cur_y, "double_click")
        for _ in range(2):
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
            time.sleep(0.012)
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            time.sleep(0.035)
        return {"ok": True, "action": "double_click", "px": [cur_x, cur_y]}

    if act == "right_click":
        if on_visual_cue:
            on_visual_cue(cur_x, cur_y, "right_click")
        win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
        time.sleep(0.015)
        win32api.mouse_event(win32con.MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
        return {"ok": True, "action": "right_click", "px": [cur_x, cur_y]}

    if act == "scroll":
        # Positive = scroll up, negative = scroll down (in wheel clicks)
        delta = int(scroll_amount) * 120
        win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, delta, 0)
        return {"ok": True, "action": "scroll", "amount": scroll_amount, "px": [cur_x, cur_y]}

    if act == "drag":
        pt2 = _to_px(x2, y2)
        if pt is None or pt2 is None:
            return {"ok": False, "error": "drag 需要提供起点 (x,y) 和终点 (x2,y2)"}
        if on_visual_cue:
            on_visual_cue(pt[0], pt[1], "drag_start")
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        steps = 12
        for i in range(1, steps + 1):
            ix = int(round(pt[0] + (pt2[0] - pt[0]) * (i / steps)))
            iy = int(round(pt[1] + (pt2[1] - pt[1]) * (i / steps)))
            _move_cursor(ix, iy)
            time.sleep(0.012)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        if on_visual_cue:
            on_visual_cue(pt2[0], pt2[1], "drag_end")
        return {"ok": True, "action": "drag", "from": list(pt), "to": list(pt2)}

    return {"ok": False, "error": f"未知鼠标操作: {action}"}
