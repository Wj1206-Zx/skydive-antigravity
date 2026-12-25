"""Fast Win32 window listing, focusing, snapping, and control (<20ms)."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from typing import Optional

import psutil
import win32con
import win32gui
import win32process

from .win_dpi import enable_dpi_awareness, get_primary_screen_bounds

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    process: str
    pid: int
    rect: tuple[int, int, int, int]  # left, top, right, bottom
    is_minimized: bool


def _get_process_name(pid: int) -> str:
    try:
        return psutil.Process(pid).name()
    except Exception:
        return ""


def get_active_window_info() -> Optional[WindowInfo]:
    enable_dpi_awareness()
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return None
    try:
        title = win32gui.GetWindowText(hwnd) or ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        rect = win32gui.GetWindowRect(hwnd)
        is_min = bool(win32gui.IsIconic(hwnd))
        return WindowInfo(
            hwnd=hwnd,
            title=title,
            process=_get_process_name(pid),
            pid=pid,
            rect=rect,
            is_minimized=is_min,
        )
    except Exception:
        return None


def list_windows(exclude_titles: tuple[str, ...] = ("SkyDive",)) -> list[WindowInfo]:
    """List visible top-level application windows quickly."""
    enable_dpi_awareness()
    results: list[WindowInfo] = []

    def _enum_cb(hwnd: int, _extra: object) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title:
            return True
        if any(ex.lower() in title.lower() for ex in exclude_titles):
            return True
        ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        if ex_style & win32con.WS_EX_TOOLWINDOW:
            return True
        try:
            rect = win32gui.GetWindowRect(hwnd)
            w = rect[2] - rect[0]
            h = rect[3] - rect[1]
            if w < 60 or h < 40:
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            results.append(
                WindowInfo(
                    hwnd=hwnd,
                    title=title,
                    process=_get_process_name(pid),
                    pid=pid,
                    rect=rect,
                    is_minimized=bool(win32gui.IsIconic(hwnd)),
                )
            )
        except Exception:
            pass
        return True

    win32gui.EnumWindows(_enum_cb, None)
    return results


def find_window(query: str) -> Optional[WindowInfo]:
    """Fuzzy match a visible window by title or process name."""
    q = (query or "").strip().lower()
    if not q:
        return get_active_window_info()
    wins = list_windows()
    # 1. Exact/prefix match on process stem or title
    best: Optional[WindowInfo] = None
    best_score = 0
    for w in wins:
        proc_stem = w.process.lower().removesuffix(".exe")
        title_l = w.title.lower()
        score = 0
        if q == proc_stem or q == title_l:
            score = 100
        elif proc_stem and (q in proc_stem or proc_stem in q):
            score = 85
        elif q in title_l:
            score = 75
        else:
            # Token overlap
            tokens = [t for t in q.split() if t]
            if tokens and all(t in title_l or t in proc_stem for t in tokens):
                score = 60
        if score > best_score:
            best_score = score
            best = w
    return best


def focus_hwnd(hwnd: int) -> bool:
    """Reliably bring a window to the foreground on Windows 10/11."""
    if not hwnd or not win32gui.IsWindow(hwnd):
        return False
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        else:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)

        fg = win32gui.GetForegroundWindow()
        if fg == hwnd:
            return True

        fg_tid = _user32.GetWindowThreadProcessId(fg, None) if fg else 0
        cur_tid = _kernel32.GetCurrentThreadId()
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(_user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            _user32.BringWindowToTop(hwnd)
            if not win32gui.SetForegroundWindow(hwnd):
                # Fallback: send Alt press to unlock foreground lock
                _user32.keybd_event(0x12, 0, 0, 0)
                _user32.keybd_event(0x12, 0, 0x0002, 0)
                win32gui.SetForegroundWindow(hwnd)
        finally:
            if attached:
                _user32.AttachThreadInput(cur_tid, fg_tid, False)
        return True
    except Exception:
        try:
            win32gui.SetForegroundWindow(hwnd)
            return True
        except Exception:
            return False


def control_window(action: str, target: str = "") -> dict:
    """Execute fast window operations: list, focus, minimize, maximize, restore, close, snap_left, snap_right, show_desktop."""
    act = (action or "").strip().lower()
    if act == "list":
        wins = list_windows()
        return {
            "ok": True,
            "count": len(wins),
            "windows": [
                {"title": w.title[:80], "process": w.process, "minimized": w.is_minimized}
                for w in wins[:20]
            ],
        }

    if act == "active":
        w = get_active_window_info()
        if not w:
            return {"ok": False, "error": "No active window"}
        return {"ok": True, "title": w.title, "process": w.process, "rect": list(w.rect)}

    if act == "show_desktop":
        _user32.keybd_event(0x5B, 0, 0, 0)  # LWIN
        _user32.keybd_event(0x44, 0, 0, 0)  # D
        _user32.keybd_event(0x44, 0, 0x0002, 0)
        _user32.keybd_event(0x5B, 0, 0x0002, 0)
        return {"ok": True, "action": "show_desktop"}

    win = find_window(target)
    if not win:
        return {"ok": False, "error": f"找不到窗口: {target or '当前活动窗口'}"}

    hwnd = win.hwnd
    if act in ("focus", "switch", "activate"):
        ok = focus_hwnd(hwnd)
        return {"ok": ok, "action": "focus", "title": win.title, "process": win.process}

    if act == "minimize":
        win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
        return {"ok": True, "action": "minimize", "title": win.title}

    if act == "maximize":
        focus_hwnd(hwnd)
        win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
        return {"ok": True, "action": "maximize", "title": win.title}

    if act == "restore":
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        focus_hwnd(hwnd)
        return {"ok": True, "action": "restore", "title": win.title}

    if act == "close":
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        return {"ok": True, "action": "close", "title": win.title}

    if act in ("snap_left", "snap_right"):
        b = get_primary_screen_bounds()
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        focus_hwnd(hwnd)
        half_w = b.width // 2
        x = b.left if act == "snap_left" else b.left + half_w
        win32gui.MoveWindow(hwnd, x, b.top, half_w, b.height - 48, True)
        return {"ok": True, "action": act, "title": win.title}

    return {"ok": False, "error": f"未知窗口操作: {action}"}
