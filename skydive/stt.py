"""Ultra-fast persistent warm Windows offline Chinese STT (~80-150ms, zero API key)."""

from __future__ import annotations

import asyncio
import io
import logging
import subprocess
import threading
import time
import uuid
import wave
from pathlib import Path
from typing import Optional

log = logging.getLogger("skydive.stt")

D_TEMP_DIR = Path(r"D:\Temp")

# Persistent PowerShell worker keeps .NET System.Speech zh-CN engine warm in RAM (~100ms per utterance!)
_WARM_PS_SCRIPT = r"""
[Console]::InputEncoding  = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Speech
$culture = New-Object System.Globalization.CultureInfo('zh-CN')
$rec = New-Object System.Speech.Recognition.SpeechRecognitionEngine($culture)
$rec.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
[Console]::Out.WriteLine('READY')
[Console]::Out.Flush()
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq '__EXIT__') { break }
    $path = $line.Trim()
    if (-not $path -or -not (Test-Path $path)) {
        [Console]::Out.WriteLine('RESULT:')
        [Console]::Out.Flush()
        continue
    }
    try {
        $rec.SetInputToWaveFile($path)
        $res = $rec.Recognize()
        $rec.SetInputToNull()
        $txt = if ($res -and $res.Text) { $res.Text -replace '[\r\n]+', ' ' } else { '' }
        [Console]::Out.WriteLine("RESULT:$txt")
        [Console]::Out.Flush()
    } catch {
        try { $rec.SetInputToNull() } catch {}
        [Console]::Out.WriteLine('RESULT:')
        [Console]::Out.Flush()
    }
}
$rec.Dispose()
"""


def pcm16k_to_wav_bytes(pcm_16k: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(pcm_16k)
    return buf.getvalue()


class WarmOfflineChineseSTT:
    """Keeps Windows built-in zh-CN SpeechRecognitionEngine pre-loaded for ~100ms offline STT."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._ready = False

    def warmup_async(self) -> None:
        threading.Thread(target=self._ensure_started, daemon=True, name="STT-Warmup").start()

    def _ensure_started(self) -> bool:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._ready:
                return True
            self._close_locked()
            try:
                proc = subprocess.Popen(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", _WARM_PS_SCRIPT],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=0x08000000,  # CREATE_NO_WINDOW
                )
                assert proc.stdout is not None
                banner = proc.stdout.readline().strip()
                if banner == "READY":
                    self._proc = proc
                    self._ready = True
                    return True
                proc.kill()
            except Exception as e:
                log.warning("Warm STT startup failed: %s", e)
            return False

    def _close_locked(self) -> None:
        self._ready = False
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.write("__EXIT__\n")
                    self._proc.stdin.flush()
            except Exception:
                pass
            try:
                self._proc.terminate()
            except Exception:
                pass
            self._proc = None

    def stop(self) -> None:
        with self._lock:
            self._close_locked()

    def transcribe_sync(self, pcm_16k: bytes) -> tuple[str, int]:
        """Transcribe 16kHz mono int16 PCM offline -> (text, elapsed_ms)."""
        t0 = time.perf_counter()
        if not pcm_16k:
            return "", 0
        D_TEMP_DIR.mkdir(parents=True, exist_ok=True)
        wav_path = D_TEMP_DIR / f"skydive_stt_{uuid.uuid4().hex[:10]}.wav"
        try:
            wav_path.write_bytes(pcm16k_to_wav_bytes(pcm_16k))
            if not self._ensure_started():
                return "", int((time.perf_counter() - t0) * 1000)

            with self._lock:
                proc = self._proc
                if proc is None or proc.poll() is not None or proc.stdin is None or proc.stdout is None:
                    self._ready = False
                    return "", int((time.perf_counter() - t0) * 1000)
                proc.stdin.write(f"{wav_path}\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    self._close_locked()
                    return "", int((time.perf_counter() - t0) * 1000)
                text = line[7:].strip() if line.startswith("RESULT:") else line.strip()
                return text, int((time.perf_counter() - t0) * 1000)
        except Exception as e:
            log.warning("Offline STT recognize error: %s", e)
            with self._lock:
                self._close_locked()
            return "", int((time.perf_counter() - t0) * 1000)
        finally:
            try:
                wav_path.unlink(missing_ok=True)
            except Exception:
                pass

    async def transcribe(self, pcm_16k: bytes) -> tuple[str, int]:
        return await asyncio.to_thread(self.transcribe_sync, pcm_16k)
