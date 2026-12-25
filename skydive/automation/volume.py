"""Instant Windows Core Audio volume & media key control (<15ms) on a dedicated STA COM thread."""

from __future__ import annotations

import ctypes
import queue
import threading
from concurrent.futures import Future
from ctypes import POINTER, c_float, c_int, c_uint, c_void_p, cast
from typing import Any, Callable, Optional

import comtypes
from comtypes import CLSCTX_ALL, COMMETHOD, GUID, IUnknown

# Virtual-Key codes for media & volume fallback
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x0002

CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")


class IAudioEndpointVolume(IUnknown):
    _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
    _methods_ = [
        COMMETHOD([], ctypes.HRESULT, "RegisterControlChangeNotify", (["in"], c_void_p, "pNotify")),
        COMMETHOD([], ctypes.HRESULT, "UnregisterControlChangeNotify", (["in"], c_void_p, "pNotify")),
        COMMETHOD([], ctypes.HRESULT, "GetChannelCount", (["out"], POINTER(c_uint), "pnChannelCount")),
        COMMETHOD([], ctypes.HRESULT, "SetMasterVolumeLevel", (["in"], c_float, "fLevelDB"), (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], ctypes.HRESULT, "SetMasterVolumeLevelScalar", (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], ctypes.HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float), "pfLevelDB")),
        COMMETHOD([], ctypes.HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float), "pfLevel")),
        COMMETHOD([], ctypes.HRESULT, "SetChannelVolumeLevel", (["in"], c_uint, "nChannel"), (["in"], c_float, "fLevelDB"), (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], ctypes.HRESULT, "SetChannelVolumeLevelScalar", (["in"], c_uint, "nChannel"), (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], ctypes.HRESULT, "GetChannelVolumeLevel", (["out"], POINTER(c_float), "pfLevelDB")),
        COMMETHOD([], ctypes.HRESULT, "GetChannelVolumeLevelScalar", (["out"], POINTER(c_float), "pfLevel")),
        COMMETHOD([], ctypes.HRESULT, "SetMute", (["in"], c_int, "bMute"), (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], ctypes.HRESULT, "GetMute", (["out"], POINTER(c_int), "pbMute")),
    ]


class IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = [
        COMMETHOD(
            [],
            ctypes.HRESULT,
            "Activate",
            (["in"], POINTER(GUID), "iid"),
            (["in"], ctypes.c_ulong, "dwClsCtx"),
            (["in"], c_void_p, "pActivationParams"),
            (["out"], POINTER(POINTER(IUnknown)), "ppInterface"),
        ),
    ]


class IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = [
        COMMETHOD([], ctypes.HRESULT, "EnumAudioEndpoints", (["in"], c_int, "dataFlow"), (["in"], ctypes.c_ulong, "dwStateMask"), (["out"], POINTER(c_void_p), "ppDevices")),
        COMMETHOD([], ctypes.HRESULT, "GetDefaultAudioEndpoint", (["in"], c_int, "dataFlow"), (["in"], c_int, "role"), (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
    ]


class _CoreAudioSTAWorker:
    """Keeps all COM pointers confined to one STA thread to prevent cross-thread GC Release crashes."""

    def __init__(self) -> None:
        self._q: queue.Queue[tuple[Callable[[Any], Any], Future[Any]]] = queue.Queue()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="CoreAudio-STA")
        self._thread.start()

    def _loop(self) -> None:
        comtypes.CoInitialize()
        enumerator = None
        try:
            enumerator = comtypes.CoCreateInstance(
                CLSID_MMDeviceEnumerator,
                interface=IMMDeviceEnumerator,
                clsctx=CLSCTX_ALL,
            )
            while True:
                fn, fut = self._q.get()
                device = None
                iface = None
                vol = None
                try:
                    # Fetch fresh default render endpoint on every call so switching headphones/speakers works seamlessly
                    device = enumerator.GetDefaultAudioEndpoint(0, 0)
                    iface = device.Activate(ctypes.byref(IAudioEndpointVolume._iid_), CLSCTX_ALL, None)
                    vol = iface.QueryInterface(IAudioEndpointVolume)
                    res = fn(vol)
                    if not fut.done():
                        fut.set_result(res)
                except Exception as exc:
                    if not fut.done():
                        fut.set_exception(exc)
                finally:
                    # Release COM references strictly on this STA thread (note: vol is a ctypes cast view over iface)
                    vol = None
                    iface = None
                    device = None
        except Exception:
            pass
        finally:
            enumerator = None
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass

    def call(self, fn: Callable[[Any], Any], timeout: float = 2.0) -> Any:
        fut: Future[Any] = Future()
        self._q.put((fn, fut))
        return fut.result(timeout=timeout)


_AUDIO_WORKER: Optional[_CoreAudioSTAWorker] = None
_WORKER_LOCK = threading.Lock()


def _get_worker() -> _CoreAudioSTAWorker:
    global _AUDIO_WORKER
    if _AUDIO_WORKER is None:
        with _WORKER_LOCK:
            if _AUDIO_WORKER is None:
                _AUDIO_WORKER = _CoreAudioSTAWorker()
    return _AUDIO_WORKER


def _tap_vk(vk: int, times: int = 1) -> None:
    user32 = ctypes.windll.user32
    for _ in range(max(1, times)):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)


def get_volume_state() -> dict:
    try:
        def _read(vol: Any) -> dict:
            scalar = float(vol.GetMasterVolumeLevelScalar())
            muted = bool(vol.GetMute())
            return {"ok": True, "volume": int(round(scalar * 100)), "muted": muted}
        return _get_worker().call(_read)
    except Exception as e:
        return {"ok": False, "error": str(e)}


def control_media_or_volume(action: str, level: Optional[int] = None) -> dict:
    """Fast system volume and media playback controller."""
    act = (action or "").strip().lower()
    try:
        if act == "get":
            return get_volume_state()

        if act == "set":
            if level is None:
                return {"ok": False, "error": "level (0-100) is required for set"}
            target = max(0, min(100, int(level)))
            def _set(vol: Any) -> dict:
                vol.SetMute(0, None)
                vol.SetMasterVolumeLevelScalar(target / 100.0, None)
                return {"ok": True, "action": "set", "volume": target, "muted": False}
            return _get_worker().call(_set)

        if act in ("up", "increase"):
            step = max(2, min(50, int(level))) if level is not None else 10
            try:
                def _up(vol: Any) -> dict:
                    cur = int(round(float(vol.GetMasterVolumeLevelScalar()) * 100))
                    nxt = min(100, cur + step)
                    vol.SetMute(0, None)
                    vol.SetMasterVolumeLevelScalar(nxt / 100.0, None)
                    return {"ok": True, "action": "up", "volume": nxt}
                return _get_worker().call(_up)
            except Exception:
                _tap_vk(VK_VOLUME_UP, max(1, step // 2))
                return {"ok": True, "action": "up"}

        if act in ("down", "decrease"):
            step = max(2, min(50, int(level))) if level is not None else 10
            try:
                def _down(vol: Any) -> dict:
                    cur = int(round(float(vol.GetMasterVolumeLevelScalar()) * 100))
                    nxt = max(0, cur - step)
                    vol.SetMasterVolumeLevelScalar(nxt / 100.0, None)
                    return {"ok": True, "action": "down", "volume": nxt}
                return _get_worker().call(_down)
            except Exception:
                _tap_vk(VK_VOLUME_DOWN, max(1, step // 2))
                return {"ok": True, "action": "down"}

        if act == "mute":
            try:
                def _mute(vol: Any) -> dict:
                    vol.SetMute(1, None)
                    return {"ok": True, "action": "mute", "muted": True}
                return _get_worker().call(_mute)
            except Exception:
                _tap_vk(VK_VOLUME_MUTE)
                return {"ok": True, "action": "mute"}

        if act == "unmute":
            try:
                def _unmute(vol: Any) -> dict:
                    vol.SetMute(0, None)
                    cur = int(round(float(vol.GetMasterVolumeLevelScalar()) * 100))
                    return {"ok": True, "action": "unmute", "muted": False, "volume": cur}
                return _get_worker().call(_unmute)
            except Exception:
                _tap_vk(VK_VOLUME_MUTE)
                return {"ok": True, "action": "unmute"}

        if act == "toggle_mute":
            try:
                def _toggle(vol: Any) -> dict:
                    cur_m = bool(vol.GetMute())
                    vol.SetMute(0 if cur_m else 1, None)
                    return {"ok": True, "action": "toggle_mute", "muted": not cur_m}
                return _get_worker().call(_toggle)
            except Exception:
                _tap_vk(VK_VOLUME_MUTE)
                return {"ok": True, "action": "toggle_mute"}

        media_map = {
            "play_pause": VK_MEDIA_PLAY_PAUSE,
            "play": VK_MEDIA_PLAY_PAUSE,
            "pause": VK_MEDIA_PLAY_PAUSE,
            "next": VK_MEDIA_NEXT_TRACK,
            "previous": VK_MEDIA_PREV_TRACK,
            "prev": VK_MEDIA_PREV_TRACK,
            "stop": VK_MEDIA_STOP,
        }
        if act in media_map:
            _tap_vk(media_map[act])
            return {"ok": True, "action": act}

        return {"ok": False, "error": f"Unknown media/volume action: {action}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}
