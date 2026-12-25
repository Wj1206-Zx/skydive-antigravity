"""Fast screen capture and JPEG compression for Gemini Live vision (<45ms)."""

from __future__ import annotations

import base64
import io
import time
from dataclasses import dataclass
from typing import Optional

import mss
from PIL import Image, ImageDraw

from .win_dpi import ScreenBounds, enable_dpi_awareness, get_primary_screen_bounds
from .windows import get_active_window_info


@dataclass
class CapturedFrame:
    jpeg_bytes: bytes
    b64_jpeg: str
    width: int
    height: int
    bounds: ScreenBounds
    elapsed_ms: int
    active_window: str


def capture_screen_frame(
    region: str = "full",
    max_width: int = 1024,
    quality: int = 70,
    draw_grid: bool = False,
) -> CapturedFrame:
    """Grab primary screen or active window via mss and encode as compact JPEG (<45KB)."""
    enable_dpi_awareness()
    t0 = time.perf_counter()

    primary = get_primary_screen_bounds()
    active_win = get_active_window_info()
    active_title = f"{active_win.title} ({active_win.process})" if active_win else ""

    grab_bounds = primary
    if region == "active_window" and active_win:
        l, t, r, b = active_win.rect
        l = max(primary.left, l)
        t = max(primary.top, t)
        r = min(primary.right, r)
        b = min(primary.bottom, b)
        if (r - l) >= 120 and (b - t) >= 100:
            grab_bounds = ScreenBounds(left=l, top=t, width=r - l, height=b - t)

    monitor = {
        "left": grab_bounds.left,
        "top": grab_bounds.top,
        "width": grab_bounds.width,
        "height": grab_bounds.height,
    }

    with mss.MSS() as sct:
        raw = sct.grab(monitor)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    if img.width > max_width:
        ratio = max_width / float(img.width)
        new_h = max(1, int(round(img.height * ratio)))
        img = img.resize((max_width, new_h), Image.Resampling.BILINEAR)

    if draw_grid:
        _draw_subtle_coord_ticks(img)

    buf = io.BytesIO()
    q = quality
    img.save(buf, format="JPEG", quality=q, optimize=False)
    jpeg_bytes = buf.getvalue()

    # Keep payload lean for ultra-fast WebSocket streaming
    if len(jpeg_bytes) > 60_000 and q > 48:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=50, optimize=False)
        jpeg_bytes = buf.getvalue()

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return CapturedFrame(
        jpeg_bytes=jpeg_bytes,
        b64_jpeg=base64.b64encode(jpeg_bytes).decode("ascii"),
        width=img.width,
        height=img.height,
        bounds=grab_bounds,
        elapsed_ms=elapsed_ms,
        active_window=active_title,
    )


def _draw_subtle_coord_ticks(img: Image.Image) -> None:
    """Draw faint 0..1000 ruler ticks on screen edges to improve coordinate precision."""
    draw = ImageDraw.Draw(img)
    w, h = img.size
    for step in range(100, 1000, 100):
        x = int(w * step / 1000)
        y = int(h * step / 1000)
        draw.line([(x, 0), (x, 12)], fill=(0, 220, 255), width=1)
        draw.line([(0, y), (12, y)], fill=(0, 220, 255), width=1)
