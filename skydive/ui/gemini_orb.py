"""Silky 45fps per-pixel alpha flowing Gemini Logo overlay in the upper-middle of the screen.

Uses Win32 UpdateLayeredWindow (ULW_ALPHA + AC_SRC_ALPHA) with a reusable 32-bit DIBSection
and vectorized NumPy shader math for retina-sharp anti-aliasing, zero hard edges, true
translucent nebula glow, flowing Gemini iridescent gradients, and 100% click-through behavior.
"""

from __future__ import annotations

import ctypes
import math
import re
import threading
import time
from ctypes import POINTER, Structure, byref, c_byte, c_int, c_long, c_uint, c_void_p, sizeof
from typing import Callable, Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from ..automation.win_dpi import enable_dpi_awareness, get_primary_screen_bounds

# ---- Win32 Structures & Constants ----
WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

HWND_TOPMOST = -1
SW_SHOWNOACTIVATE = 4
SW_HIDE = 0
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
DIB_RGB_COLORS = 0
BI_RGB = 0
PM_REMOVE = 0x0001

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, c_void_p, c_uint, ctypes.c_size_t, ctypes.c_ssize_t)


class POINT(Structure):
    _fields_ = [("x", c_long), ("y", c_long)]


class SIZE(Structure):
    _fields_ = [("cx", c_long), ("cy", c_long)]


class BLENDFUNCTION(Structure):
    _fields_ = [
        ("BlendOp", c_byte),
        ("BlendFlags", c_byte),
        ("SourceConstantAlpha", c_byte),
        ("AlphaFormat", c_byte),
    ]


class BITMAPINFOHEADER(Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class BITMAPINFO(Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", ctypes.c_uint32 * 3)]


class WNDCLASSEXW(Structure):
    _fields_ = [
        ("cbSize", c_uint),
        ("style", c_uint),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", c_int),
        ("cbWndExtra", c_int),
        ("hInstance", c_void_p),
        ("hIcon", c_void_p),
        ("hCursor", c_void_p),
        ("hbrBackground", c_void_p),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
        ("hIconSm", c_void_p),
    ]


class MSG(Structure):
    _fields_ = [
        ("hwnd", c_void_p),
        ("message", c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint32),
        ("pt", POINT),
    ]


_user32 = ctypes.windll.user32
_gdi32 = ctypes.windll.gdi32
_kernel32 = ctypes.windll.kernel32

_user32.DefWindowProcW.argtypes = [c_void_p, c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.CreateWindowExW.argtypes = [
    ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32,
    c_int, c_int, c_int, c_int, c_void_p, c_void_p, c_void_p, c_void_p,
]
_user32.CreateWindowExW.restype = c_void_p
_user32.UpdateLayeredWindow.argtypes = [
    c_void_p, c_void_p, POINTER(POINT), POINTER(SIZE),
    c_void_p, POINTER(POINT), ctypes.c_uint32, POINTER(BLENDFUNCTION), ctypes.c_uint32,
]
_user32.UpdateLayeredWindow.restype = ctypes.c_int
_user32.GetDC.argtypes = [c_void_p]
_user32.GetDC.restype = c_void_p
_user32.ReleaseDC.argtypes = [c_void_p, c_void_p]
_gdi32.CreateCompatibleDC.argtypes = [c_void_p]
_gdi32.CreateCompatibleDC.restype = c_void_p
_gdi32.CreateDIBSection.argtypes = [c_void_p, POINTER(BITMAPINFO), c_uint, POINTER(c_void_p), c_void_p, ctypes.c_uint32]
_gdi32.CreateDIBSection.restype = c_void_p
_gdi32.SelectObject.argtypes = [c_void_p, c_void_p]
_gdi32.SelectObject.restype = c_void_p
_gdi32.DeleteObject.argtypes = [c_void_p]
_gdi32.DeleteDC.argtypes = [c_void_p]
_kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
_kernel32.GetModuleHandleW.restype = c_void_p

# Official Gemini signature iridescent palette (rich, saturated RGB in 0..1)
# Google Blue -> Vivid Sky Cyan -> Deep Gemini Indigo -> Rose/Orchid Coral -> Sapphire Blue
_PALETTE = np.array(
    [
        [0.220, 0.502, 0.985],  # #3880FB Google Blue
        [0.080, 0.720, 0.985],  # #14B8FB Electric Sky Cyan
        [0.440, 0.360, 0.985],  # #705CFB Gemini Indigo-Violet
        [0.855, 0.360, 0.690],  # #DA5CB0 Gemini Orchid-Rose
        [0.540, 0.380, 0.960],  # #8A61F5 Amethyst
        [0.220, 0.502, 0.985],  # seamless wrap
    ],
    dtype=np.float32,
)

# Clean out unsupported emoji characters that cause tofu boxes in Microsoft YaHei
_EMOJI_CLEAN_RE = re.compile(r"[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F]")


def _sanitize_caption(text: str) -> str:
    s = (text or "").replace("⚡", "› ").replace("✦", "• ").replace("⚠", "! ")
    s = _EMOJI_CLEAN_RE.sub("", s)
    return " ".join(s.split()).strip()


def _sample_gemini_gradient(phase: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Smooth cyclic interpolation across the official Gemini iridescent palette."""
    u = np.mod(phase, 1.0) * (len(_PALETTE) - 1)
    idx = np.floor(u).astype(np.int32)
    frac = u - idx
    frac = frac * frac * (3.0 - 2.0 * frac)
    c0 = _PALETTE[idx]
    c1 = _PALETTE[idx + 1]
    rgb = c0 + (c1 - c0) * frac[..., None]
    return rgb[..., 0], rgb[..., 1], rgb[..., 2]


def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


class GeminiOrbRenderer:
    """Fast vectorized shader generating premultiplied BGRA frames of a flowing Gemini Logo."""

    def __init__(self, width: int = 340, height: int = 252) -> None:
        self.width = width
        self.height = height
        # Compute shader only in tight 212x212 star ROI (2.5x faster!), composite caption pill below
        self._roi = 212
        self._roi_x0 = (width - self._roi) // 2
        self._roi_y0 = 0
        half = self._roi / 2.0
        self._half_scale = 86.0

        yy, xx = np.mgrid[0:self._roi, 0:self._roi].astype(np.float32)
        self._x = (xx - half) / self._half_scale
        self._y = (yy - half) / self._half_scale
        self._r2 = self._x * self._x + self._y * self._y
        self._r = np.sqrt(self._r2) + 1e-6
        self._ang = np.arctan2(self._y, self._x)

        # Classic iconic Gemini 4-point concave sparkle SDF: p = 0.61 gives smooth, full, unmistakable Gemini curves
        p = 0.61
        self._star_unit = np.power(
            np.power(np.abs(self._x) + 1e-6, p) + np.power(np.abs(self._y) + 1e-6, p),
            1.0 / p,
        ).astype(np.float32)

        # Companion Gemini micro-sparkle gracefully positioned upper-right
        sx2 = self._x - 0.56
        sy2 = self._y + 0.48
        self._mini_unit = np.power(
            np.power(np.abs(sx2) + 1e-6, 0.60) + np.power(np.abs(sy2) + 1e-6, 0.60),
            1.0 / 0.60,
        ).astype(np.float32)

        # Second tiny sparkle lower-left (appears gently when active/thinking)
        sx3 = self._x + 0.58
        sy3 = self._y - 0.42
        self._mini2_unit = np.power(
            np.power(np.abs(sx3) + 1e-6, 0.60) + np.power(np.abs(sy3) + 1e-6, 0.60),
            1.0 / 0.60,
        ).astype(np.float32)

        # Soft radial edge fade so glow never touches the ROI border
        dx_edge = np.abs((xx - half) / half)
        dy_edge = np.abs((yy - half) / half)
        self._canvas_fade = (1.0 - _smoothstep(0.62, 0.98, np.maximum(dx_edge, dy_edge))).astype(np.float32)

        # Spatial wave bases for silky diagonal fluid color motion
        self._diag_a = self._x * 0.62 - self._y * 0.52
        self._diag_b = self._x * 2.1 + self._y * 1.8
        self._diag_c = self._x * 2.6 - self._y * 2.3

        # Cached caption pill RGBA strip (bottom 48px of canvas)
        self._cap_h = 48
        self._cap_y0 = height - self._cap_h
        self._caption_text = ""
        self._caption_bgra: Optional[np.ndarray] = None
        self._bgra_buf = np.zeros((height, width, 4), dtype=np.uint8)

        # Smoothed animation envelope variables
        self._smooth_energy = 0.0
        self._smooth_flow_speed = 0.45
        self._smooth_ring = 0.25
        self._smooth_opacity = 1.0
        self._spin_phase = 0.0
        self._flow_phase = 0.0
        self._last_t = time.perf_counter()

    @staticmethod
    def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        for path in (
            r"C:\Windows\Fonts\msyhbd.ttc",
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\segoeui.ttf",
        ):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
        return ImageFont.load_default()

    def _get_caption_strip(self, text: str) -> Optional[np.ndarray]:
        cleaned = _sanitize_caption(text)
        if not cleaned:
            self._caption_text = ""
            self._caption_bgra = None
            return None
        if cleaned == self._caption_text and self._caption_bgra is not None:
            return self._caption_bgra

        # 2x supersampled frosted dark-glass caption pill strip (bottom 48px only)
        scale = 2
        img = Image.new("RGBA", (self.width * scale, self._cap_h * scale), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        font2x = self._load_font(13 * scale)
        label = cleaned[:22] + ("..." if len(cleaned) > 22 else "")
        bbox = draw.textbbox((0, 0), label, font=font2x)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        pad_x = 16 * scale
        pad_y = 7 * scale
        pill_w = min(self.width * scale - 20, tw + pad_x * 2)
        pill_h = th + pad_y * 2
        cx = (self.width * scale) // 2
        cy = (self._cap_h * scale) // 2
        x1, y1 = cx - pill_w // 2, cy - pill_h // 2
        x2, y2 = cx + pill_w // 2, cy + pill_h // 2
        radius = pill_h // 2

        draw.rounded_rectangle(
            [x1, y1, x2, y2],
            radius=radius,
            fill=(13, 18, 30, 212),
            outline=(96, 165, 250, 135),
            width=scale,
        )
        tx = cx - tw // 2 - bbox[0]
        ty = cy - th // 2 - bbox[1]
        draw.text((tx, ty), label, font=font2x, fill=(241, 246, 255, 250))

        down = img.resize((self.width, self._cap_h), Image.Resampling.LANCZOS)
        rgba = np.asarray(down, dtype=np.float32) / 255.0
        a = rgba[..., 3:4]
        bgra = np.empty((self._cap_h, self.width, 4), dtype=np.uint8)
        bgra[..., 0] = np.clip(rgba[..., 2] * a[..., 0] * 255.0, 0, 255).astype(np.uint8)
        bgra[..., 1] = np.clip(rgba[..., 1] * a[..., 0] * 255.0, 0, 255).astype(np.uint8)
        bgra[..., 2] = np.clip(rgba[..., 0] * a[..., 0] * 255.0, 0, 255).astype(np.uint8)
        bgra[..., 3] = np.clip(a[..., 0] * 255.0, 0, 255).astype(np.uint8)
        self._caption_text = cleaned
        self._caption_bgra = bgra
        return bgra

    def render_bgra(
        self,
        t: float,
        state: str,
        mic_level: float,
        out_level: float,
        caption: str = "",
        target_opacity: float = 1.0,
    ) -> np.ndarray:
        """Render one premultiplied BGRA uint8 frame (H, W, 4)."""
        dt = max(0.001, min(0.08, t - self._last_t))
        self._last_t = t

        if state == "listening":
            target_energy = 0.52 + min(0.68, mic_level * 1.15)
            target_flow = 1.25 + mic_level * 1.35
            target_ring = 0.85
            hue_shift = -0.05
        elif state in ("thinking", "tool"):
            target_energy = 0.72
            target_flow = 2.05
            target_ring = 1.05
            hue_shift = 0.12
        elif state == "speaking":
            target_energy = 0.45 + min(0.75, out_level * 1.25)
            target_flow = 1.45 + out_level * 1.15
            target_ring = 0.78
            hue_shift = 0.04
        elif state == "connecting":
            target_energy = 0.30
            target_flow = 0.95
            target_ring = 0.55
            hue_shift = 0.0
        elif state == "error":
            target_energy = 0.25
            target_flow = 0.65
            target_ring = 0.35
            hue_shift = 0.52
        else:  # ready / handsfree_idle
            target_energy = 0.14
            target_flow = 0.46
            target_ring = 0.32
            hue_shift = 0.0

        k = min(1.0, dt * 8.0)
        self._smooth_energy += (target_energy - self._smooth_energy) * k
        self._smooth_flow_speed += (target_flow - self._smooth_flow_speed) * k
        self._smooth_ring += (target_ring - self._smooth_ring) * k
        self._smooth_opacity += (target_opacity - self._smooth_opacity) * min(1.0, dt * 6.5)

        self._flow_phase += dt * self._smooth_flow_speed
        self._spin_phase += dt * (0.45 + self._smooth_flow_speed * 1.05)

        e = self._smooth_energy
        fp = self._flow_phase
        sp = self._spin_phase
        rg = self._smooth_ring

        # ---- 1. Sculpted Iconic Gemini 4-Point Sparkle ----
        breathe = 0.022 * math.sin(t * 2.5) + 0.012 * math.sin(t * 4.1)
        star_radius = 0.43 + 0.095 * e + breathe
        d_star = self._star_unit / star_radius

        # Crisp vector-like anti-aliased edge
        star_fill = 1.0 - _smoothstep(0.955, 1.025, d_star)
        # Delicate pearlescent specular highlight along top-left bevel + subtle inner sheen
        inner_sheen = np.exp(-((self._x + 0.06) ** 2 + (self._y + 0.06) ** 2) * 10.5) * (0.28 + 0.16 * e) * star_fill
        # Hairline luminous rim tracing the Gemini star silhouette
        star_rim = np.exp(-((d_star - 0.99) ** 2) * 55.0) * (0.36 + 0.26 * e)

        # ---- 2. Companion Floating Micro-Sparkles ----
        m1_pulse = 0.55 + 0.45 * math.sin(t * 2.9 + 0.6)
        m1_r = (0.105 + 0.032 * e) * (0.82 + 0.18 * m1_pulse)
        d_m1 = self._mini_unit / max(0.05, m1_r)
        m1_fill = (1.0 - _smoothstep(0.90, 1.06, d_m1)) * (0.68 + 0.32 * m1_pulse)
        m1_glow = np.exp(-np.maximum(0.0, d_m1 - 0.85) * 3.8) * (0.20 + 0.18 * e) * m1_pulse

        m2_pulse = 0.50 + 0.50 * math.sin(t * 3.4 + 2.7)
        m2_vis = max(0.0, min(1.0, (e - 0.18) * 2.0))
        m2_r = (0.08 + 0.025 * e) * (0.78 + 0.22 * m2_pulse)
        d_m2 = self._mini2_unit / max(0.04, m2_r)
        m2_fill = (1.0 - _smoothstep(0.88, 1.06, d_m2)) * m2_vis * (0.55 + 0.45 * m2_pulse)

        # ---- 3. Feather-Soft Infinite-Fade Aura & Flowing Luminous Comet Ribbons ----
        # Pure Gaussian falloff -> ZERO hard circular edge!
        aura_star = np.exp(-np.maximum(0.0, d_star - 0.88) * (4.0 - 0.9 * e)) * (0.36 + 0.30 * e)
        aura_nebula = np.exp(-self._r2 * (4.8 - 1.1 * e)) * (0.18 + 0.22 * e)

        # Silky thin dual-ribbon plasma filaments orbiting gracefully around the Gemini star
        wobble = 0.038 * np.sin(self._ang * 2.0 - sp * 1.3) + 0.020 * np.cos(self._ang * 3.0 + sp * 0.9)
        ring_r = 0.54 + 0.085 * e + wobble
        # Thin, refined light filament (sharp radial Gaussian)
        ribbon_band = np.exp(-((self._r - ring_r) ** 2) * (95.0 - 22.0 * e))
        comet_a = np.power(0.5 + 0.5 * np.cos(self._ang - sp * 1.9), 3.6)
        comet_b = np.power(0.5 + 0.5 * np.cos(self._ang - sp * 1.9 + math.pi * 0.92), 4.5)
        ribbon_glow = ribbon_band * (0.06 + 0.78 * comet_a + 0.52 * comet_b) * rg * (0.45 + 0.55 * e)
        # Soft halo right around the ribbon
        ribbon_halo = np.exp(-((self._r - ring_r) ** 2) * 24.0) * (0.22 * comet_a + 0.14 * comet_b) * rg * (0.35 + 0.45 * e)

        # Subtle outward voice ripple ring during listening / speaking
        ripple = 0.0
        if state in ("listening", "speaking") and e > 0.32:
            rip_r = 0.34 + ((t * 0.78) % 0.56)
            rip_fade = max(0.0, 1.0 - (rip_r - 0.34) / 0.56)
            rip_fade = rip_fade * rip_fade
            ripple = np.exp(-((self._r - rip_r) ** 2) * 80.0) * rip_fade * (0.36 * e)

        # ---- 4. Flowing Liquid Gemini Color Shader ----
        # Diagonal wave + organic silk ripples flowing continuously across the star
        swirl = (
            self._diag_a * 0.90
            - fp * 0.38
            + 0.19 * np.sin(self._diag_b - fp * 1.55)
            + 0.13 * np.cos(self._diag_c + fp * 1.20)
            + 0.09 * np.sin(self._ang * 2.0 - sp * 1.0)
            + hue_shift
        )
        cr, cg, cb = _sample_gemini_gradient(swirl)

        # Complementary iridescent hue for the flowing orbiting comet filaments
        cr2, cg2, cb2 = _sample_gemini_gradient(swirl + 0.32 + 0.10 * np.cos(self._ang - sp))

        # Keep star body richly saturated; only touch center bevel & rim with soft pearl gloss
        gloss = np.clip(inner_sheen + star_rim * 0.55 + m1_fill * 0.30, 0.0, 0.62)
        r_col = cr * (1.0 - gloss) + 1.0 * gloss
        g_col = cg * (1.0 - gloss) + 1.0 * gloss
        b_col = cb * (1.0 - gloss) + 1.0 * gloss

        # Tint orbiting filaments smoothly with secondary iridescent color
        rib_w = np.clip((ribbon_glow + ribbon_halo) * 1.4, 0.0, 0.88)
        r_col = r_col * (1.0 - rib_w) + cr2 * rib_w
        g_col = g_col * (1.0 - rib_w) + cg2 * rib_w
        b_col = b_col * (1.0 - rib_w) + cb2 * rib_w

        # Pure silky alpha with guaranteed 0% border fade
        ambient = (aura_star + aura_nebula + ribbon_glow + ribbon_halo + m1_glow + ripple) * self._canvas_fade
        solid_shapes = np.maximum(star_fill, np.maximum(m1_fill, m2_fill))
        alpha = np.clip(np.maximum(solid_shapes, ambient), 0.0, 1.0) * self._smooth_opacity

        # Write premultiplied BGRA directly into reusable full-canvas buffer
        self._bgra_buf.fill(0)
        x0, y0, s = self._roi_x0, self._roi_y0, self._roi
        roi_slice = self._bgra_buf[y0 : y0 + s, x0 : x0 + s]
        a255 = alpha * 255.0
        roi_slice[..., 0] = np.clip(b_col * a255, 0.0, 255.0).astype(np.uint8)
        roi_slice[..., 1] = np.clip(g_col * a255, 0.0, 255.0).astype(np.uint8)
        roi_slice[..., 2] = np.clip(r_col * a255, 0.0, 255.0).astype(np.uint8)
        roi_slice[..., 3] = np.clip(a255, 0.0, 255.0).astype(np.uint8)

        # ---- 5. Blit Cached Frosted Glass Caption Pill underneath ----
        cap_bgra = self._get_caption_strip(caption)
        if cap_bgra is not None and self._smooth_opacity > 0.05:
            if self._smooth_opacity >= 0.98:
                self._bgra_buf[self._cap_y0 : self.height, :] = cap_bgra
            else:
                self._bgra_buf[self._cap_y0 : self.height, :] = (
                    cap_bgra.astype(np.float32) * self._smooth_opacity
                ).astype(np.uint8)
        return self._bgra_buf


class GeminiFlowOrb:
    """Floating, click-through, per-pixel alpha Gemini Logo animation in the upper-middle screen."""

    def __init__(
        self,
        get_mic_level: Callable[[], float],
        get_out_level: Callable[[], float],
        mode: str = "always",
        y_ratio: float = 0.08,
        fps: int = 45,
    ) -> None:
        self._get_mic_level = get_mic_level
        self._get_out_level = get_out_level
        self._mode = mode  # "always" | "active" | "off"
        self._y_ratio = max(0.01, min(0.40, float(y_ratio)))
        self._fps = max(20, min(60, int(fps)))

        self._lock = threading.Lock()
        self._state = "ready"
        self._caption = ""
        self._caption_until = 0.0
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._renderer = GeminiOrbRenderer(width=340, height=252)
        self._hwnd: Optional[int] = None
        self._visible: bool = False

    @property
    def is_visible(self) -> bool:
        return self._visible

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._wake_event.set()
        self._thread = threading.Thread(target=self._run_win32_loop, daemon=True, name="GeminiFlowOrb")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()

    def set_mode(self, mode: str) -> None:
        if mode in ("always", "active", "off"):
            with self._lock:
                self._mode = mode
            self._wake_event.set()

    def set_state(self, state: str, caption: Optional[str] = None, caption_sec: float = 2.6) -> None:
        with self._lock:
            self._state = state
            if caption is not None:
                self._caption = caption
                self._caption_until = time.monotonic() + caption_sec if caption else 0.0
            elif state in ("ready", "handsfree_idle"):
                self._caption = ""
                self._caption_until = 0.0
            elif state == "listening":
                self._caption = "正在聆听..."
                self._caption_until = time.monotonic() + 30.0
            elif state == "thinking":
                self._caption = "思考中..."
                self._caption_until = time.monotonic() + 15.0
        self._wake_event.set()

    def show_tool_caption(self, text: str, duration_sec: float = 2.8) -> None:
        with self._lock:
            self._caption = text
            self._caption_until = time.monotonic() + duration_sec
        self._wake_event.set()

    def _run_win32_loop(self) -> None:
        enable_dpi_awareness()
        bounds = get_primary_screen_bounds()
        w = self._renderer.width
        h = self._renderer.height
        win_x = bounds.left + (bounds.width - w) // 2
        win_y = bounds.top + int(bounds.height * self._y_ratio)

        hinst = _kernel32.GetModuleHandleW(None)
        class_name = f"SkyDiveGeminiOrb_{id(self)}"

        @WNDPROC
        def _wnd_proc(hwnd: c_void_p, msg: int, wparam: int, lparam: int) -> int:
            return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        wc = WNDCLASSEXW()
        wc.cbSize = sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = _wnd_proc
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        _user32.RegisterClassExW(byref(wc))

        ex_style = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        hwnd = _user32.CreateWindowExW(
            ex_style, class_name, "SkyDiveGeminiOrb", WS_POPUP,
            win_x, win_y, w, h, None, None, hinst, None,
        )
        if not hwnd:
            return

        screen_dc = _user32.GetDC(None)
        mem_dc = _gdi32.CreateCompatibleDC(screen_dc)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bits_ptr = c_void_p()
        hbmp = _gdi32.CreateDIBSection(mem_dc, byref(bmi), DIB_RGB_COLORS, byref(bits_ptr), None, 0)
        old_bmp = _gdi32.SelectObject(mem_dc, hbmp)

        pt_dst = POINT(win_x, win_y)
        pt_src = POINT(0, 0)
        sz = SIZE(w, h)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        byte_count = w * h * 4

        visible = False
        self._hwnd = int(hwnd)
        self._visible = False
        last_topmost_ts = 0.0
        msg = MSG()
        frame_dt = 1.0 / self._fps
        t0 = time.perf_counter()

        try:
            while not self._stop_event.is_set():
                loop_start = time.perf_counter()
                while _user32.PeekMessageW(byref(msg), hwnd, 0, 0, PM_REMOVE):
                    _user32.TranslateMessage(byref(msg))
                    _user32.DispatchMessageW(byref(msg))

                now_mono = time.monotonic()
                with self._lock:
                    mode = self._mode
                    state = self._state
                    caption = self._caption if now_mono < self._caption_until else ""

                is_active_state = state in ("listening", "thinking", "tool", "speaking", "connecting")
                if mode == "off":
                    target_op = 0.0
                elif mode == "active":
                    target_op = 1.0 if (is_active_state or bool(caption)) else 0.0
                else:  # "always"
                    target_op = 1.0 if is_active_state else 0.92

                if target_op == 0.0 and self._renderer._smooth_opacity < 0.015:
                    if visible:
                        _user32.ShowWindow(hwnd, SW_HIDE)
                        visible = False
                        self._visible = False
                    self._wake_event.clear()
                    self._wake_event.wait(0.06)
                    continue

                if not visible:
                    _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                    _user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
                    visible = True
                    self._visible = True
                    last_topmost_ts = now_mono
                elif now_mono - last_topmost_ts >= 2.0:
                    _user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
                    last_topmost_ts = now_mono

                mic = float(self._get_mic_level())
                out = float(self._get_out_level())
                bgra = self._renderer.render_bgra(
                    t=loop_start - t0,
                    state=state,
                    mic_level=mic,
                    out_level=out,
                    caption=caption,
                    target_opacity=target_op,
                )

                ctypes.memmove(bits_ptr, bgra.ctypes.data, byte_count)
                _user32.UpdateLayeredWindow(
                    hwnd, screen_dc, byref(pt_dst), byref(sz),
                    mem_dc, byref(pt_src), 0, byref(blend), ULW_ALPHA,
                )

                spent = time.perf_counter() - loop_start
                sleep_s = frame_dt - spent
                if sleep_s > 0.001:
                    time.sleep(sleep_s)
        finally:
            try:
                _gdi32.SelectObject(mem_dc, old_bmp)
                _gdi32.DeleteObject(hbmp)
                _gdi32.DeleteDC(mem_dc)
                _user32.ReleaseDC(None, screen_dc)
                _user32.DestroyWindow(hwnd)
                _user32.UnregisterClassW(class_name, hinst)
            except Exception:
                pass
