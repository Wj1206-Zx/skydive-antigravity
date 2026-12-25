"""Free neural Chinese voice catalog, instant D-drive cached preview, and ultra-fast TTS with offline fallback."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable, Optional

import edge_tts
import miniaudio

from .audio_io import LowLatencyAudioIO
from .config import PHRASE_CACHE_DIR, VOICE_CACHE_DIR

log = logging.getLogger("skydive.voice")

LOCAL_OFFLINE_VOICE_ID = "local:zh-CN"

# 100% live-verified Microsoft Edge Neural Chinese voices + zero-latency local Windows offline voice
EDGE_TTS_VOICES: list[tuple[str, str]] = [
    ("zh-CN-XiaoxiaoNeural", "晓晓 · 温柔自然女声 (推荐)"),
    ("zh-CN-YunxiNeural", "云希 · 阳光青年男声"),
    ("zh-CN-XiaoyiNeural", "晓伊 · 活泼俏皮女声"),
    ("zh-CN-YunjianNeural", "云健 · 沉稳大气男声"),
    ("zh-CN-YunyangNeural", "云扬 · 专业新闻播音"),
    ("zh-CN-YunxiaNeural", "云夏 · 清亮少年男声"),
    ("zh-CN-shaanxi-XiaoniNeural", "晓妮 · 陕西亲切女声"),
    ("zh-CN-liaoning-XiaobeiNeural", "晓北 · 东北风趣女声"),
    ("zh-TW-HsiaoChenNeural", "晓臻 · 台湾甜美女声"),
    (LOCAL_OFFLINE_VOICE_ID, "⚡ 慧慧 · 本地离线极速女声 (<80ms)"),
]

# Gracefully migrate discontinued Microsoft Edge voice IDs from older configs
LEGACY_VOICE_MIGRATION: dict[str, str] = {
    "zh-CN-XiaochenNeural": "zh-CN-XiaoxiaoNeural",
    "zh-CN-XiaohanNeural": "zh-TW-HsiaoChenNeural",
    "zh-CN-YunzeNeural": "zh-CN-YunjianNeural",
}

PREVIEW_SENTENCE = "你好，我是反重力内置语音助手，随时听候你的指令。"


def normalize_voice_id(voice_id: str) -> str:
    vid = LEGACY_VOICE_MIGRATION.get(voice_id, voice_id)
    valid = {v for v, _ in EDGE_TTS_VOICES}
    return vid if vid in valid else EDGE_TTS_VOICES[0][0]


def _strip_markdown(text: str) -> str:
    s = re.sub(r"[`*_#>\[\]]+", "", text or "")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _preview_cache_path(voice_id: str) -> Path:
    VOICE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in voice_id)
    return VOICE_CACHE_DIR / f"edge_{safe}.pcm24k"


def _phrase_cache_path(voice_id: str, rate: str, text: str) -> Path:
    PHRASE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.md5(f"{voice_id}|{rate}|{text}".encode("utf-8")).hexdigest()[:16]
    return PHRASE_CACHE_DIR / f"p_{digest}.pcm24k"


# Persistent warm Windows local SAPI zh-CN TTS worker: synthesizes 24kHz mono int16 PCM in RAM (~40-80ms!)
_WARM_TTS_PS_SCRIPT = r"""
[Console]::InputEncoding  = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
foreach ($v in $synth.GetInstalledVoices()) {
    if ($v.VoiceInfo.Culture.Name -like 'zh*') {
        try { $synth.SelectVoice($v.VoiceInfo.Name); break } catch {}
    }
}
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    24000,
    [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono
)
[Console]::Out.WriteLine('READY')
[Console]::Out.Flush()
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq '__EXIT__') { break }
    $sep = $line.IndexOf('|')
    if ($sep -lt 0) {
        [Console]::Out.WriteLine('PCM:')
        [Console]::Out.Flush()
        continue
    }
    $rateStr = $line.Substring(0, $sep)
    $text = $line.Substring($sep + 1).Trim()
    if (-not $text) {
        [Console]::Out.WriteLine('PCM:')
        [Console]::Out.Flush()
        continue
    }
    try {
        $r = 1
        if ([int]::TryParse($rateStr, [ref]$r)) {
            $synth.Rate = [Math]::Max(-5, [Math]::Min(6, $r))
        }
        $ms = New-Object System.IO.MemoryStream
        $synth.SetOutputToAudioStream($ms, $fmt)
        $synth.Speak($text)
        $synth.SetOutputToNull()
        $b64 = [Convert]::ToBase64String($ms.ToArray())
        $ms.Dispose()
        [Console]::Out.WriteLine("PCM:$b64")
        [Console]::Out.Flush()
    } catch {
        try { $synth.SetOutputToNull() } catch {}
        [Console]::Out.WriteLine('PCM:')
        [Console]::Out.Flush()
    }
}
$synth.Dispose()
"""


def _edge_rate_to_sapi_rate(rate: str) -> int:
    try:
        pct = int(str(rate).replace("%", "").replace("+", "").strip())
    except ValueError:
        return 1
    if pct >= 20:
        return 3
    if pct >= 8:
        return 2
    if pct <= -10:
        return -1
    return 1


class WarmLocalOfflineTTS:
    """Zero-network-latency Windows zh-CN offline synthesizer (~40-80ms) & resilient fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._ready = False

    def warmup_async(self) -> None:
        threading.Thread(target=self._ensure_started, daemon=True, name="LocalTTS-Warmup").start()

    def _ensure_started(self) -> bool:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._ready:
                return True
            self._close_locked()
            try:
                proc = subprocess.Popen(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", _WARM_TTS_PS_SCRIPT],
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
                log.warning("Warm local TTS startup failed: %s", e)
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

    def synthesize_pcm24k(self, text: str, rate: str = "+12%") -> bytes:
        cleaned = _strip_markdown(text).replace("\r", " ").replace("\n", " ")
        if not cleaned:
            return b""
        if not self._ensure_started():
            return b""
        sapi_rate = _edge_rate_to_sapi_rate(rate)
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or proc.stdin is None or proc.stdout is None:
                self._ready = False
                return b""
            try:
                proc.stdin.write(f"{sapi_rate}|{cleaned}\n")
                proc.stdin.flush()
                line = proc.stdout.readline().strip()
                if not line.startswith("PCM:"):
                    self._close_locked()
                    return b""
                b64 = line[4:]
                return base64.b64decode(b64) if b64 else b""
            except Exception as e:
                log.warning("Local offline TTS error: %s", e)
                self._close_locked()
                return b""


_LOCAL_TTS = WarmLocalOfflineTTS()


async def _fetch_edge_mp3(
    cleaned: str,
    voice: str,
    rate: str,
    timeout_s: float = 4.5,
    proxy: Optional[str] = None,
) -> bytes:
    async def _run() -> bytes:
        comm = edge_tts.Communicate(cleaned, voice=voice, rate=rate, proxy=proxy)
        mp3 = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio":
                mp3.extend(chunk["data"])
        return bytes(mp3)

    return await asyncio.wait_for(_run(), timeout=timeout_s)


def _get_system_http_proxy() -> Optional[str]:
    try:
        proxies = urllib.request.getproxies()
        return proxies.get("https") or proxies.get("http")
    except Exception:
        return None


_EDGE_TTS_PREFER_PROXY: Optional[bool] = None


async def synthesize_edge_tts_pcm24k(
    text: str,
    voice: str = "zh-CN-XiaoxiaoNeural",
    rate: str = "+12%",
    use_phrase_cache: bool = True,
    allow_local_fallback: bool = True,
) -> bytes:
    """Synthesize Chinese speech and decode to 24kHz mono 16-bit PCM with cache & offline fallback."""
    global _EDGE_TTS_PREFER_PROXY
    cleaned = _strip_markdown(text)
    if not cleaned:
        return b""

    voice = normalize_voice_id(voice)

    # Ultra-fast offline voice path (~15-60ms, zero network)
    if voice == LOCAL_OFFLINE_VOICE_ID:
        return await asyncio.to_thread(_LOCAL_TTS.synthesize_pcm24k, cleaned, rate)

    cpath: Optional[Path] = None
    if use_phrase_cache and len(cleaned) <= 28:
        cpath = _phrase_cache_path(voice, rate, cleaned)
        if cpath.exists() and cpath.stat().st_size > 1200:
            return cpath.read_bytes()

    mp3 = b""
    last_err: Optional[Exception] = None
    sys_proxy = _get_system_http_proxy()
    if sys_proxy:
        if _EDGE_TTS_PREFER_PROXY is False:
            attempts: list[tuple[Optional[str], float]] = [(None, 3.5), (sys_proxy, 5.5)]
        else:
            # Prefer active Windows system proxy first so Edge-TTS does not stall 4.5s on blocked direct connections
            attempts = [(sys_proxy, 4.5), (None, 4.5)]
    else:
        attempts = [(None, 4.5), (None, 6.0)]

    for idx, (proxy_url, t_lim) in enumerate(attempts):
        try:
            mp3 = await _fetch_edge_mp3(cleaned, voice=voice, rate=rate, timeout_s=t_lim, proxy=proxy_url)
            if mp3:
                _EDGE_TTS_PREFER_PROXY = bool(proxy_url)
                break
        except Exception as e:
            last_err = e
            log.warning("Edge-TTS attempt %d (proxy=%s) failed (%s): %s", idx + 1, bool(proxy_url), voice, e)
            await asyncio.sleep(0.1)

    if not mp3:
        if allow_local_fallback:
            log.info("Falling back to local offline TTS for %r", cleaned[:20])
            return await asyncio.to_thread(_LOCAL_TTS.synthesize_pcm24k, cleaned, rate)
        if last_err:
            raise last_err
        return b""

    decoded = miniaudio.decode(
        mp3,
        output_format=miniaudio.SampleFormat.SIGNED16,
        nchannels=1,
        sample_rate=24000,
    )
    pcm = bytes(decoded.samples)
    if cpath is not None and pcm:
        try:
            cpath.write_bytes(pcm)
        except OSError:
            pass
    return pcm


class VoiceSpeaker:
    """Thread-safe neural Chinese voice speaker & previewer backed by D-drive PCM cache."""

    def __init__(self, audio: LowLatencyAudioIO) -> None:
        self._audio = audio
        self._lock = threading.Lock()
        self._speaking_generation = 0
        self._synthesizing = False

    @property
    def is_busy(self) -> bool:
        """Return True while TTS is either synthesizing or actively playing audio."""
        return self._synthesizing or self._audio.is_playing

    def warmup_local_tts(self) -> None:
        _LOCAL_TTS.warmup_async()

    def stop_local_tts(self) -> None:
        _LOCAL_TTS.stop()

    def stop_speaking(self) -> None:
        with self._lock:
            self._speaking_generation += 1
            self._synthesizing = False
        self._audio.flush_output()

    def _play_pcm(self, pcm: bytes, gen: int) -> None:
        if not pcm or self._audio._muted_output:
            return
        with self._lock:
            if gen != self._speaking_generation:
                return
        self._audio.flush_output()
        self._audio.reset_turn_audio()
        chunk_size = 9600  # 200ms @ 24kHz int16
        for i in range(0, len(pcm), chunk_size):
            with self._lock:
                if gen != self._speaking_generation:
                    self._audio.flush_output()
                    return
            self._audio.push_output_pcm(pcm[i : i + chunk_size])

    def speak_async(
        self,
        text: str,
        voice_id: str,
        rate: str = "+12%",
        on_start: Optional[Callable[[], None]] = None,
        on_done: Optional[Callable[[], None]] = None,
    ) -> None:
        cleaned = _strip_markdown(text)
        if not cleaned or self._audio._muted_output:
            if on_done:
                on_done()
            return

        vid = normalize_voice_id(voice_id)
        with self._lock:
            self._speaking_generation += 1
            gen = self._speaking_generation
            self._synthesizing = True

        def _worker() -> None:
            try:
                pcm = asyncio.run(
                    synthesize_edge_tts_pcm24k(
                        cleaned,
                        voice=vid,
                        rate=rate,
                        use_phrase_cache=True,
                        allow_local_fallback=True,
                    )
                )
                if not pcm:
                    return
                if on_start:
                    on_start()
                self._play_pcm(pcm, gen)
            except Exception as e:
                log.warning("Speak failed: %s", e)
            finally:
                with self._lock:
                    if gen == self._speaking_generation:
                        self._synthesizing = False
                if on_done:
                    on_done()

        threading.Thread(target=_worker, daemon=True, name="SkyDiveTTS").start()

    def preview_async(
        self,
        voice_id: str,
        on_state: Optional[Callable[[str], None]] = None,
    ) -> None:
        vid = normalize_voice_id(voice_id)
        with self._lock:
            self._speaking_generation += 1
            gen = self._speaking_generation

        label_map = dict(EDGE_TTS_VOICES)
        short_name = label_map.get(vid, vid).split("·")[0].strip()

        def _worker() -> None:
            t0 = time.perf_counter()
            try:
                cpath = _preview_cache_path(vid)
                if cpath.exists() and cpath.stat().st_size > 2000:
                    pcm = cpath.read_bytes()
                    if on_state:
                        on_state(f"正在试听 {short_name}（缓存秒播）...")
                else:
                    if on_state:
                        on_state(f"正在合成 {short_name} 试听...")
                    pcm = asyncio.run(
                        synthesize_edge_tts_pcm24k(
                            PREVIEW_SENTENCE,
                            voice=vid,
                            rate="+6%",
                            use_phrase_cache=False,
                            allow_local_fallback=(vid == LOCAL_OFFLINE_VOICE_ID),
                        )
                    )
                    if not pcm:
                        raise RuntimeError("合成音频为空，请检查网络或切换本地离线音色")
                    try:
                        cpath.write_bytes(pcm)
                    except OSError:
                        pass
                    ms = int((time.perf_counter() - t0) * 1000)
                    if on_state:
                        on_state(f"正在试听 {short_name} ({ms}ms)...")
                self._play_pcm(pcm, gen)
                if on_state:
                    on_state(f"✓ 已播放 {short_name} 试听")
            except Exception as e:
                log.warning("Voice preview failed (%s): %s", vid, e)
                if on_state:
                    on_state(f"试听失败({short_name}): {str(e)[:60]}")

        threading.Thread(target=_worker, daemon=True, name="VoicePreview").start()
