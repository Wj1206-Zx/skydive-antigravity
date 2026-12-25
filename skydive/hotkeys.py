"""Global Windows hotkey listener using zero-hook Win32 GetAsyncKeyState polling.

Supports dynamic hot-reloading of PTT keys, key combos (e.g. CTRL+SPACE, ALT+SPACE),
mouse side buttons (XBUTTON1/XBUTTON2), and interactive Win32 key capture.
"""

from __future__ import annotations

import ctypes
import threading
import time
from typing import Callable, Optional

_user32 = ctypes.windll.user32

# Single physical virtual-key codes
HOTKEY_VKS: dict[str, int] = {
    "MBUTTON": 0x04,
    "XBUTTON1": 0x05,
    "XBUTTON2": 0x06,
    "TAB": 0x09,
    "PAUSE": 0x13,
    "CAPSLOCK": 0x14,
    "ESCAPE": 0x1B,
    "SPACE": 0x20,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "END": 0x23,
    "HOME": 0x24,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "SCROLLLOCK": 0x91,
    "LSHIFT": 0xA0,
    "RSHIFT": 0xA1,
    "LCTRL": 0xA2,
    "RCTRL": 0xA3,
    "LALT": 0xA4,
    "RALT": 0xA5,
    "BACKQUOTE": 0xC0,
}
for _i in range(1, 13):
    HOTKEY_VKS[f"F{_i}"] = 0x6F + _i
for _c in range(ord("A"), ord("Z") + 1):
    HOTKEY_VKS[chr(_c)] = _c
for _d in range(ord("0"), ord("9") + 1):
    HOTKEY_VKS[chr(_d)] = _d

# Generic modifier aliases for combo chords (match either left or right key)
_GENERIC_MOD_VKS: dict[str, tuple[int, ...]] = {
    "CTRL": (0xA2, 0xA3),
    "ALT": (0xA4, 0xA5),
    "SHIFT": (0xA0, 0xA1),
}

_KEY_LABELS: dict[str, str] = {
    "RALT": "右Alt",
    "LALT": "左Alt",
    "RCTRL": "右Ctrl",
    "LCTRL": "左Ctrl",
    "RSHIFT": "右Shift",
    "LSHIFT": "左Shift",
    "CTRL": "Ctrl",
    "ALT": "Alt",
    "SHIFT": "Shift",
    "CAPSLOCK": "CapsLock",
    "BACKQUOTE": "~ 波浪键",
    "SPACE": "空格",
    "TAB": "Tab",
    "INSERT": "Insert",
    "PAUSE": "Pause",
    "SCROLLLOCK": "ScrollLock",
    "ESCAPE": "Esc",
    "MBUTTON": "鼠标中键",
    "XBUTTON1": "鼠标侧键(后退)",
    "XBUTTON2": "鼠标侧键(前进)",
}

# Curated preset options shown in the Settings dropdown
PTT_HOTKEY_PRESETS: list[dict[str, object]] = [
    {"id": "RALT,F8", "keys": ["RALT", "F8"], "label": "右Alt 或 F8（默认推荐）"},
    {"id": "RALT", "keys": ["RALT"], "label": "仅 右Alt"},
    {"id": "RCTRL", "keys": ["RCTRL"], "label": "仅 右Ctrl"},
    {"id": "LALT", "keys": ["LALT"], "label": "仅 左Alt"},
    {"id": "CAPSLOCK", "keys": ["CAPSLOCK"], "label": "CapsLock（大写锁定键）"},
    {"id": "BACKQUOTE", "keys": ["BACKQUOTE"], "label": "~ 键（Esc 下方波浪键）"},
    {"id": "F2", "keys": ["F2"], "label": "F2"},
    {"id": "F4", "keys": ["F4"], "label": "F4"},
    {"id": "F8", "keys": ["F8"], "label": "F8"},
    {"id": "XBUTTON2", "keys": ["XBUTTON2"], "label": "鼠标侧键 · 前进 (XBUTTON2)"},
    {"id": "XBUTTON1", "keys": ["XBUTTON1"], "label": "鼠标侧键 · 后退 (XBUTTON1)"},
    {"id": "CTRL+SPACE", "keys": ["CTRL+SPACE"], "label": "Ctrl + 空格"},
    {"id": "ALT+SPACE", "keys": ["ALT+SPACE"], "label": "Alt + 空格"},
]

# Keys allowed during interactive Win32 capture (excludes left/right mouse clicks & Win keys)
_CAPTURABLE_SINGLE_KEYS: list[str] = [
    "RALT", "LALT", "RCTRL", "LCTRL", "RSHIFT", "LSHIFT",
    "CAPSLOCK", "BACKQUOTE", "INSERT", "PAUSE", "SCROLLLOCK",
    "XBUTTON1", "XBUTTON2", "MBUTTON",
    "HOME", "END", "PAGEUP", "PAGEDOWN", "DELETE", "TAB", "SPACE",
] + [f"F{i}" for i in range(1, 13)] + [chr(c) for c in range(ord("A"), ord("Z") + 1)] + [str(d) for d in range(10)]

_MODIFIER_NAMES = {"RALT", "LALT", "RCTRL", "LCTRL", "RSHIFT", "LSHIFT"}


def _is_vk_down(vk: int) -> bool:
    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)


def normalize_ptt_keys(keys: list[str] | str) -> list[str]:
    """Validate and normalize PTT key list (supports single keys & '+' combos)."""
    if isinstance(keys, str):
        raw_list = [x.strip() for x in keys.split(",") if x.strip()]
    else:
        raw_list = [str(x).strip() for x in (keys or []) if str(x).strip()]

    cleaned: list[str] = []
    for entry in raw_list:
        parts = [p.strip().upper() for p in entry.split("+") if p.strip()]
        if not parts:
            continue
        valid_parts: list[str] = []
        ok = True
        for p in parts:
            if p in HOTKEY_VKS or p in _GENERIC_MOD_VKS:
                if p not in valid_parts:
                    valid_parts.append(p)
            else:
                ok = False
                break
        if ok and valid_parts:
            spec = "+".join(valid_parts)
            if spec not in cleaned:
                cleaned.append(spec)
    return cleaned or ["RALT", "F8"]


def format_hotkey_spec(spec: str) -> str:
    parts = [p.strip().upper() for p in spec.split("+") if p.strip()]
    return "+".join(_KEY_LABELS.get(p, p) for p in parts)


def format_ptt_keys(keys: list[str]) -> str:
    norm = normalize_ptt_keys(keys)
    return " / ".join(format_hotkey_spec(k) for k in norm)


def _compile_chords(keys: list[str]) -> list[list[tuple[int, ...]]]:
    """Compile normalized key specs into chords: list of AND-groups of OR-VK tuples."""
    chords: list[list[tuple[int, ...]]] = []
    for spec in normalize_ptt_keys(keys):
        chord: list[tuple[int, ...]] = []
        for tok in spec.split("+"):
            if tok in _GENERIC_MOD_VKS:
                chord.append(_GENERIC_MOD_VKS[tok])
            elif tok in HOTKEY_VKS:
                chord.append((HOTKEY_VKS[tok],))
        if chord:
            chords.append(chord)
    return chords


def _is_chord_down(chord: list[tuple[int, ...]]) -> bool:
    return all(any(_is_vk_down(vk) for vk in vk_group) for vk_group in chord)


class GlobalHotkeyMonitor:
    """Monitors PTT hold/release and toggle hotkeys reliably across all Windows apps."""

    def __init__(
        self,
        ptt_keys: list[str],
        toggle_handsfree_key: str = "F9",
        toggle_vision_key: str = "PAUSE",
        interrupt_key: str = "ESCAPE",
        on_ptt_down: Optional[Callable[[], None]] = None,
        on_ptt_up: Optional[Callable[[], None]] = None,
        on_toggle_handsfree: Optional[Callable[[], None]] = None,
        on_toggle_vision: Optional[Callable[[], None]] = None,
        on_interrupt: Optional[Callable[[], None]] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._ptt_keys = normalize_ptt_keys(ptt_keys)
        self._ptt_chords = _compile_chords(self._ptt_keys)
        self._hf_vk = HOTKEY_VKS.get(toggle_handsfree_key.upper(), HOTKEY_VKS["F9"])
        self._vis_vk = HOTKEY_VKS.get(toggle_vision_key.upper(), HOTKEY_VKS["PAUSE"])
        self._int_vk = HOTKEY_VKS.get(interrupt_key.upper(), HOTKEY_VKS["ESCAPE"])

        self.on_ptt_down = on_ptt_down
        self.on_ptt_up = on_ptt_up
        self.on_toggle_handsfree = on_toggle_handsfree
        self.on_toggle_vision = on_toggle_vision
        self.on_interrupt = on_interrupt

        self._capturing = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def set_ptt_keys(self, ptt_keys: list[str]) -> list[str]:
        norm = normalize_ptt_keys(ptt_keys)
        with self._lock:
            self._ptt_keys = norm
            self._ptt_chords = _compile_chords(norm)
        return norm

    def capture_next_hotkey(self, timeout_sec: float = 6.0) -> Optional[str]:
        """Wait for the user to press a physical key, combo, or mouse side button (Esc cancels)."""
        self._capturing = True
        try:
            # Wait briefly so the click/release on the UI button finishes first
            time.sleep(0.18)
            baseline = {k for k in _CAPTURABLE_SINGLE_KEYS if _is_vk_down(HOTKEY_VKS[k])}
            deadline = time.monotonic() + max(1.0, float(timeout_sec))
            held_mod: Optional[str] = None
            held_mod_since = 0.0

            while time.monotonic() < deadline and not self._stop.is_set():
                if _is_vk_down(HOTKEY_VKS["ESCAPE"]):
                    return None

                down_now = [k for k in _CAPTURABLE_SINGLE_KEYS if _is_vk_down(HOTKEY_VKS[k]) and k not in baseline]
                # Refresh baseline as initially held keys are released
                baseline = {k for k in baseline if _is_vk_down(HOTKEY_VKS[k])}

                non_mods = [k for k in down_now if k not in _MODIFIER_NAMES]
                mods = [k for k in down_now if k in _MODIFIER_NAMES]

                if non_mods:
                    primary = non_mods[0]
                    # Build combo if user held Ctrl/Alt/Shift + a regular key (e.g. CTRL+SPACE)
                    if mods:
                        combo_mods: list[str] = []
                        if any(m in ("LCTRL", "RCTRL") for m in mods):
                            combo_mods.append("CTRL")
                        if any(m in ("LALT", "RALT") for m in mods):
                            combo_mods.append("ALT")
                        if any(m in ("LSHIFT", "RSHIFT") for m in mods):
                            combo_mods.append("SHIFT")
                        return "+".join(combo_mods + [primary])
                    return primary

                if mods:
                    if held_mod != mods[0]:
                        held_mod = mods[0]
                        held_mod_since = time.monotonic()
                    elif (time.monotonic() - held_mod_since) >= 0.45:
                        # User held a single modifier like RightAlt / RightCtrl cleanly
                        return held_mod
                elif held_mod is not None:
                    # User tapped & released a single modifier like RightAlt / RightCtrl
                    return held_mod

                time.sleep(0.015)
            return None
        finally:
            # Wait for the captured key to be released so it doesn't immediately fire PTT
            wait_rel = time.monotonic() + 0.8
            while time.monotonic() < wait_rel:
                if not any(_is_vk_down(HOTKEY_VKS[k]) for k in _CAPTURABLE_SINGLE_KEYS):
                    break
                time.sleep(0.02)
            self._capturing = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="Hotkeys")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        ptt_active = False
        hf_down = False
        vis_down = False
        int_down = False

        while not self._stop.is_set():
            try:
                if self._capturing:
                    if ptt_active:
                        ptt_active = False
                        if self.on_ptt_up:
                            self.on_ptt_up()
                    time.sleep(0.02)
                    continue

                with self._lock:
                    chords = list(self._ptt_chords)

                now_ptt = any(_is_chord_down(c) for c in chords)
                if now_ptt and not ptt_active:
                    ptt_active = True
                    if self.on_ptt_down:
                        self.on_ptt_down()
                elif not now_ptt and ptt_active:
                    ptt_active = False
                    if self.on_ptt_up:
                        self.on_ptt_up()

                now_hf = _is_vk_down(self._hf_vk)
                if now_hf and not hf_down:
                    hf_down = True
                    if self.on_toggle_handsfree:
                        self.on_toggle_handsfree()
                elif not now_hf:
                    hf_down = False

                now_vis = _is_vk_down(self._vis_vk)
                if now_vis and not vis_down:
                    vis_down = True
                    if self.on_toggle_vision:
                        self.on_toggle_vision()
                elif not now_vis:
                    vis_down = False

                now_int = _is_vk_down(self._int_vk)
                if now_int and not int_down:
                    int_down = True
                    if self.on_interrupt:
                        self.on_interrupt()
                elif not now_int:
                    int_down = False
            except Exception:
                pass
            time.sleep(0.015)
