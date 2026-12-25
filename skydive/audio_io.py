"""Ultra-low-latency 16kHz mic input & 24kHz speaker output with instant barge-in flush."""

from __future__ import annotations

import collections
import threading
import time
from typing import Callable, Optional

import numpy as np
import sounddevice as sd


def list_audio_devices() -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """Return (input_devices, output_devices) as lists of (index, display_name)."""
    inputs: list[tuple[int, str]] = []
    outputs: list[tuple[int, str]] = []
    try:
        for i, dev in enumerate(sd.query_devices()):
            name = str(dev.get("name", f"Device {i}"))
            if dev.get("max_input_channels", 0) > 0:
                inputs.append((i, name))
            if dev.get("max_output_channels", 0) > 0:
                outputs.append((i, name))
    except Exception:
        pass
    return inputs, outputs


def _resample_int16(samples: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate or samples.size == 0:
        return samples
    # Anti-aliased integer decimation (e.g. 48kHz -> 16kHz = exact 3x boxcar average)
    if src_rate > dst_rate and src_rate % dst_rate == 0:
        factor = src_rate // dst_rate
        n = (samples.size // factor) * factor
        if n >= factor:
            dec = samples[:n].astype(np.float32).reshape(-1, factor).mean(axis=1)
            return np.clip(np.round(dec), -32768, 32767).astype(np.int16)
    out_len = max(1, int(round(samples.size * (dst_rate / float(src_rate)))))
    x_old = np.linspace(0.0, 1.0, samples.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, out_len, endpoint=False)
    resampled = np.interp(x_new, x_old, samples.astype(np.float32))
    return np.clip(np.round(resampled), -32768, 32767).astype(np.int16)


class LowLatencyAudioIO:
    """Manages simultaneous 16kHz PCM capture and 24kHz PCM playback with <20ms flush."""

    def __init__(
        self,
        input_device: Optional[int] = None,
        output_device: Optional[int] = None,
        target_in_rate: int = 16000,
        target_out_rate: int = 24000,
        chunk_ms: int = 20,
        on_mic_pcm: Optional[Callable[[bytes, float], None]] = None,
    ) -> None:
        self.input_device = input_device
        self.output_device = output_device
        self.target_in_rate = target_in_rate
        self.target_out_rate = target_out_rate
        self.chunk_ms = chunk_ms
        self.on_mic_pcm = on_mic_pcm

        self._actual_in_rate = target_in_rate
        self._actual_out_rate = target_out_rate

        self._in_stream: Optional[sd.InputStream] = None
        self._out_stream: Optional[sd.OutputStream] = None

        self._out_lock = threading.Lock()
        self._out_queue: collections.deque[np.ndarray] = collections.deque()
        self._out_partial = np.empty(0, dtype=np.int16)
        self._muted_output = False
        self._last_playback_ts = 0.0
        self._mic_level = 0.0
        self._out_level = 0.0
        self._capture_enabled = False
        self._leading_audio_seen = False

    @property
    def mic_level(self) -> float:
        return self._mic_level

    @property
    def out_level(self) -> float:
        return self._out_level

    @property
    def is_playing(self) -> bool:
        with self._out_lock:
            has_data = bool(self._out_queue) or self._out_partial.size > 0
        return has_data or (time.monotonic() - self._last_playback_ts) < 0.12

    def set_capture_enabled(self, enabled: bool) -> None:
        self._capture_enabled = bool(enabled)
        if not enabled:
            self._mic_level = 0.0

    def set_output_muted(self, muted: bool) -> None:
        self._muted_output = bool(muted)
        if muted:
            self.flush_output()

    def _pick_supported_rate(self, device: Optional[int], desired: int, is_input: bool) -> int:
        check = sd.check_input_settings if is_input else sd.check_output_settings
        try:
            check(device=device, samplerate=desired, channels=1, dtype="int16")
            return desired
        except Exception:
            try:
                info = sd.query_devices(device, "input" if is_input else "output")
                return int(round(float(info["default_samplerate"])))
            except Exception:
                return 44100

    def start(self) -> None:
        self.stop()
        # Open input and output streams independently with automatic fallback to Windows default
        # so a disconnected Bluetooth headset or microphone NEVER crashes or freezes the other stream.
        in_dev = self.input_device
        for candidate in ([in_dev, None] if in_dev is not None else [None]):
            try:
                rate = self._pick_supported_rate(candidate, self.target_in_rate, is_input=True)
                in_block = max(160, int(round(rate * self.chunk_ms / 1000.0)))
                st = sd.InputStream(
                    device=candidate,
                    samplerate=rate,
                    channels=1,
                    dtype="int16",
                    blocksize=in_block,
                    latency="low",
                    callback=self._input_callback,
                )
                st.start()
                self._actual_in_rate = rate
                self._in_stream = st
                break
            except Exception:
                continue

        out_dev = self.output_device
        for candidate in ([out_dev, None] if out_dev is not None else [None]):
            try:
                rate = self._pick_supported_rate(candidate, self.target_out_rate, is_input=False)
                out_block = max(240, int(round(rate * self.chunk_ms / 1000.0)))
                st = sd.OutputStream(
                    device=candidate,
                    samplerate=rate,
                    channels=1,
                    dtype="int16",
                    blocksize=out_block,
                    latency="low",
                    callback=self._output_callback,
                )
                st.start()
                self._actual_out_rate = rate
                self._out_stream = st
                break
            except Exception:
                continue

    def is_healthy(self) -> bool:
        """Return True if both input and output PortAudio streams are active."""
        try:
            in_ok = self._in_stream is not None and bool(self._in_stream.active)
            out_ok = self._out_stream is not None and bool(self._out_stream.active)
            return in_ok and out_ok
        except Exception:
            return False

    def stop(self) -> None:
        self._capture_enabled = False
        self.flush_output()
        for stream_attr in ("_in_stream", "_out_stream"):
            st = getattr(self, stream_attr, None)
            setattr(self, stream_attr, None)
            if st is not None:
                try:
                    st.stop()
                    st.close()
                except Exception:
                    pass

    def _input_callback(self, indata: np.ndarray, _frames: int, _time_info: object, _status: object) -> None:
        if not self._capture_enabled:
            self._mic_level *= 0.6
            return
        mono = indata[:, 0].copy()
        rms = float(np.sqrt(np.mean(mono.astype(np.float32) ** 2))) / 32768.0
        # Amplify slightly for crisp UI level visualization
        norm_level = min(1.0, rms * 6.0)
        self._mic_level = 0.65 * self._mic_level + 0.35 * norm_level

        if self._actual_in_rate != self.target_in_rate:
            mono = _resample_int16(mono, self._actual_in_rate, self.target_in_rate)
        if self.on_mic_pcm is not None:
            self.on_mic_pcm(mono.tobytes(), rms)

    def _output_callback(self, outdata: np.ndarray, frames: int, _time_info: object, _status: object) -> None:
        if self._muted_output:
            outdata.fill(0)
            return

        written = 0
        with self._out_lock:
            while written < frames:
                if self._out_partial.size == 0:
                    if not self._out_queue:
                        break
                    self._out_partial = self._out_queue.popleft()
                take = min(frames - written, self._out_partial.size)
                outdata[written : written + take, 0] = self._out_partial[:take]
                self._out_partial = self._out_partial[take:]
                written += take

        if written > 0:
            self._last_playback_ts = time.monotonic()
            played = outdata[:written, 0].astype(np.float32)
            rms = float(np.sqrt(np.mean(played * played))) / 32768.0
            self._out_level = 0.62 * self._out_level + 0.38 * min(1.0, rms * 5.5)
        else:
            self._out_level *= 0.72
        if written < frames:
            outdata[written:, 0] = 0

    def reset_turn_audio(self) -> None:
        """Reset leading zero-byte filter at start of a new model audio stream."""
        self._leading_audio_seen = False

    def push_output_pcm(self, pcm_24k_bytes: bytes) -> None:
        """Enqueue 24kHz mono 16-bit LE PCM audio from Gemini Live."""
        if not pcm_24k_bytes or self._muted_output:
            return
        # Best practice: filter tiny leading <=4-byte all-zero chunks
        if not self._leading_audio_seen:
            if len(pcm_24k_bytes) <= 4 and all(b == 0 for b in pcm_24k_bytes):
                return
            self._leading_audio_seen = True

        # Ensure even byte count for int16
        if len(pcm_24k_bytes) % 2 == 1:
            pcm_24k_bytes = pcm_24k_bytes[:-1]
        if not pcm_24k_bytes:
            return

        samples = np.frombuffer(pcm_24k_bytes, dtype=np.int16).copy()
        if self._actual_out_rate != self.target_out_rate:
            samples = _resample_int16(samples, self.target_out_rate, self._actual_out_rate)
        with self._out_lock:
            self._out_queue.append(samples)

    def flush_output(self) -> None:
        """Immediately silence and clear queued AI speech (for <20ms barge-in)."""
        with self._out_lock:
            self._out_queue.clear()
            self._out_partial = np.empty(0, dtype=np.int16)
        self._leading_audio_seen = False
        self._out_level = 0.0
