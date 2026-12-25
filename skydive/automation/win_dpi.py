"""Windows Per-Monitor DPI awareness and normalized coordinate mapping."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass

_DPI_INITIALIZED = False


def enable_dpi_awareness() -> None:
    """Ensure identical physical pixel coordinates across mss, Win32, SendInput, and UIA."""
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED:
        return
    _DPI_INITIALIZED = True
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


@dataclass(frozen=True)
class ScreenBounds:
    left: int
    top: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height


def get_primary_screen_bounds() -> ScreenBounds:
    enable_dpi_awareness()
    user32 = ctypes.windll.user32
    return ScreenBounds(
        left=0,
        top=0,
        width=int(user32.GetSystemMetrics(0)),
        height=int(user32.GetSystemMetrics(1)),
    )


def get_virtual_screen_bounds() -> ScreenBounds:
    enable_dpi_awareness()
    user32 = ctypes.windll.user32
    return ScreenBounds(
        left=int(user32.GetSystemMetrics(76)),   # SM_XVIRTUALSCREEN
        top=int(user32.GetSystemMetrics(77)),    # SM_YVIRTUALSCREEN
        width=int(user32.GetSystemMetrics(78)),  # SM_CXVIRTUALSCREEN
        height=int(user32.GetSystemMetrics(79)), # SM_CYVIRTUALSCREEN
    )


def norm_to_screen(
    nx: float, ny: float, bounds: ScreenBounds | None = None
) -> tuple[int, int]:
    """Convert Gemini-style normalized [0..1000] coords into physical screen pixels."""
    b = bounds or get_primary_screen_bounds()
    clamped_x = max(0.0, min(1000.0, float(nx)))
    clamped_y = max(0.0, min(1000.0, float(ny)))
    px = int(round(b.left + (clamped_x / 1000.0) * (b.width - 1)))
    py = int(round(b.top + (clamped_y / 1000.0) * (b.height - 1)))
    return px, py


def screen_to_norm(
    px: int, py: int, bounds: ScreenBounds | None = None
) -> tuple[int, int]:
    """Convert physical screen pixels into normalized [0..1000] coords."""
    b = bounds or get_primary_screen_bounds()
    if b.width <= 1 or b.height <= 1:
        return 0, 0
    nx = int(round(((px - b.left) / (b.width - 1)) * 1000.0))
    ny = int(round(((py - b.top) / (b.height - 1)) * 1000.0))
    return max(0, min(1000, nx)), max(0, min(1000, ny))
