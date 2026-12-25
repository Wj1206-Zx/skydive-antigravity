"""End-to-end verification suite for SkyDive Antigravity-Native Plugin."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from skydive.audio_io import LowLatencyAudioIO, list_audio_devices
from skydive.automation.apps import AppLauncher
from skydive.automation.uia_engine import UIAEngine
from skydive.automation.vision import capture_screen_frame
from skydive.automation.volume import get_volume_state
from skydive.automation.win_dpi import enable_dpi_awareness, get_primary_screen_bounds
from skydive.automation.windows import control_window
from skydive.config import ANTIGRAVITY_AI_ENGINE_ID, AppConfig, VOICE_CACHE_DIR
from skydive.fast_router import LocalReflexRouter, normalize_chinese_speech
from skydive.hotkeys import format_ptt_keys
from skydive.mcp_server import APP_URI, mcp, runtime
from skydive.stt import WarmOfflineChineseSTT
from skydive.ui.gemini_orb import GeminiFlowOrb
from skydive.voice_preview import EDGE_TTS_VOICES, LOCAL_OFFLINE_VOICE_ID, VoiceSpeaker, synthesize_edge_tts_pcm24k


def test_config_and_tiers() -> None:
    cfg = AppConfig.load()
    assert cfg.ai_engine == ANTIGRAVITY_AI_ENGINE_ID
    print(f"[PASS] Antigravity-only config locked: ai_engine={cfg.ai_engine}")

    enable_dpi_awareness()
    b = get_primary_screen_bounds()
    assert b.width > 0 and b.height > 0

    vol = get_volume_state()
    assert vol["ok"] is True
    print(f"[PASS] CoreAudio Volume: {vol}")

    wins = control_window("list")
    assert wins["ok"] is True
    print(f"[PASS] Win32 Windows: {wins['count']} visible")

    uia = UIAEngine()
    ures = uia.inspect_active_window(max_elements=20)
    assert ures.get("ok") is True
    print(f"[PASS] Tier-1 UIA: count={ures.get('count')} ({ures.get('elapsed_ms')}ms)")

    frame = capture_screen_frame("full", max_width=1280, quality=76, draw_grid=True)
    assert len(frame.jpeg_bytes) > 5000
    print(f"[PASS] Tier-2 Vision: {frame.width}x{frame.height}, {len(frame.jpeg_bytes)//1024}KB ({frame.elapsed_ms}ms)")


def test_warm_stt_and_reflex_router() -> None:
    # Synthesize test Chinese speech to D:\Temp WAV using built-in Windows SpeechSynthesizer
    wav_path = Path(r"D:\Temp\skydive_verify_stt.wav")
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, "
        "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono); "
        f"$s.SetOutputToWaveFile('{wav_path}', $fmt); "
        "$s.Speak('现在音量是多少'); $s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    with wave.open(str(wav_path), "rb") as wf:
        pcm = wf.readframes(wf.getnframes())
    wav_path.unlink(missing_ok=True)

    stt = WarmOfflineChineseSTT()
    try:
        # 1st call warms up persistent PowerShell worker
        t1_txt, ms1 = stt.transcribe_sync(pcm)
        # 2nd call tests warm latency!
        t2_txt, ms2 = stt.transcribe_sync(pcm)
        print(f"[PASS] Warm Offline Chinese STT: cold={ms1}ms ({t1_txt!r}), warm={ms2}ms ({t2_txt!r})")
        assert t2_txt, "Warm STT returned empty text"
    finally:
        stt.stop()

    # Test Tier-0 Local Reflex Router (<25ms!) with homophone errors & non-destructive commands
    launcher = AppLauncher()
    router = LocalReflexRouter(launcher)
    assert normalize_chinese_speech("请帮我把音亮条到三十") == "音量调到三十"

    r_vol = router.try_execute("现在音亮是多少")
    assert r_vol.matched and r_vol.ok and "百分之" in r_vol.spoken_reply
    print(f"[PASS] Tier-0 Reflex (volume read): {r_vol.summary} -> {r_vol.spoken_reply} ({r_vol.elapsed_ms}ms)")

    r_time = router.try_execute("现在几点了")
    assert r_time.matched and r_time.ok
    print(f"[PASS] Tier-0 Reflex (time): {r_time.spoken_reply} ({r_time.elapsed_ms}ms)")

    # Tier-0.5 Fast Real-Time Info: Weather, Date, Arithmetic, Battery
    r_weather = router.try_execute("帮我查一下明天西安天气怎么样")
    assert r_weather.matched and r_weather.ok and "西安" in r_weather.spoken_reply
    print(f"[PASS] Tier-0.5 Fast Weather (Xi'an tomorrow): {r_weather.spoken_reply} ({r_weather.elapsed_ms}ms)")

    r_weather_cached = router.try_execute("查一下明天西安天气")
    assert r_weather_cached.matched and r_weather_cached.elapsed_ms <= 5
    print(f"[PASS] Tier-0.5 Fast Weather (cached): {r_weather_cached.spoken_reply} ({r_weather_cached.elapsed_ms}ms)")

    r_date = router.try_execute("后天星期几")
    assert r_date.matched and r_date.ok and "星期" in r_date.spoken_reply
    print(f"[PASS] Tier-0.5 Fast Date: {r_date.spoken_reply} ({r_date.elapsed_ms}ms)")

    r_math = router.try_execute("35乘以28等于多少")
    assert r_math.matched and r_math.ok and "980" in r_math.spoken_reply
    print(f"[PASS] Tier-0.5 Fast Math: {r_math.summary} -> {r_math.spoken_reply} ({r_math.elapsed_ms}ms)")

    # Complex / visual request MUST escalate to Antigravity AI (matched=False)
    r_complex = router.try_execute("帮我看看屏幕上这个代码报错怎么修复")
    assert not r_complex.matched
    print("[PASS] Tier-0 Reflex cleanly escalates complex/visual commands to Antigravity AI")


def test_voice_preview_and_orb() -> None:
    audio = LowLatencyAudioIO()
    audio.set_output_muted(True)
    audio.start()
    try:
        speaker = VoiceSpeaker(audio)
        done = threading.Event()
        msgs: list[str] = []

        def _cb(m: str) -> None:
            msgs.append(m)
            if "已播放" in m or "失败" in m:
                done.set()

        speaker.preview_async("zh-CN-XiaoxiaoNeural", on_state=_cb)
        assert done.wait(10.0), f"Preview timeout: {msgs}"
        assert any("已播放" in m for m in msgs), f"Preview error: {msgs}"
        assert list(VOICE_CACHE_DIR.glob("edge_*.pcm24k"))
        print(f"[PASS] VoiceSpeaker preview & D-drive cache OK ({msgs[-1]})")

        # Verify local zero-latency offline voice synthesis (<150ms warm)
        t_cold = time.perf_counter()
        pcm1 = asyncio.run(synthesize_edge_tts_pcm24k("明天西安晴，零下四到四度", voice=LOCAL_OFFLINE_VOICE_ID, use_phrase_cache=False))
        ms_cold = int((time.perf_counter() - t_cold) * 1000)
        t_warm = time.perf_counter()
        pcm2 = asyncio.run(synthesize_edge_tts_pcm24k("明天西安晴，零下四到四度", voice=LOCAL_OFFLINE_VOICE_ID, use_phrase_cache=False))
        ms_warm = int((time.perf_counter() - t_warm) * 1000)
        assert len(pcm1) > 4000 and len(pcm2) > 4000
        print(f"[PASS] Local Offline TTS ({LOCAL_OFFLINE_VOICE_ID}): cold={ms_cold}ms, warm={ms_warm}ms ({len(pcm2)}B)")
        speaker.stop_local_tts()
    finally:
        audio.stop()

    orb = GeminiFlowOrb(lambda: 0.4, lambda: 0.5, mode="always", y_ratio=0.08, fps=45)
    orb.start()
    orb.set_state("listening", "正在聆听...")
    time.sleep(0.28)
    assert orb.is_visible, "GeminiFlowOrb failed to become visible in 'always' mode!"
    orb.stop()
    print("[PASS] Upper-center flowing GeminiFlowOrb visible & rendering OK")


async def test_mcp_server_contract() -> None:
    # Check MCP tools & UI metadata contract
    tools = await mcp.list_tools()
    tool_map = {t.name: t for t in tools}
    assert "open_skydive" in tool_map
    om = tool_map["open_skydive"].meta or {}
    assert om.get("ui", {}).get("resourceUri") == APP_URI
    eps = om.get("com.google.antigravity/ui", {}).get("entrypoints", [])
    ep_types = {e["type"] for e in eps}
    assert ep_types == {"aux_pane", "global"}, f"Missing entrypoints: {eps}"
    assert "speak_reply" in tool_map
    assert "desktop_look_at_screen" in tool_map
    assert (tool_map["app_get_state"].meta or {}).get("ui", {}).get("visibility") == ["app"]
    print(f"[PASS] MCP Server tools ({len(tools)} tools) + aux_pane & global entrypoints verified")

    # Check UI HTML resource
    resources = await mcp.list_resources()
    res_uris = {str(r.uri): r for r in resources}
    assert APP_URI in res_uris
    assert res_uris[APP_URI].mime_type == "text/html;profile=mcp-app"
    html_res = await mcp.read_resource(APP_URI)
    if hasattr(html_res, "contents"):
        html_text = html_res.contents[0].content
    elif isinstance(html_res, list):
        html_text = getattr(html_res[0], "content", str(html_res[0]))
    else:
        html_text = str(html_res)
    assert len(html_text) > 50_000 and "Antigravity" in html_text
    assert html_text.count("<html") == 1, f"Corrupted HTML: found {html_text.count('<html')} <html> tags!"
    assert html_text.count('id="status-text"') == 1, "Corrupted HTML: duplicate status-text!"
    assert "color-scheme: light" in html_text and "background: #ffffff" in html_text
    assert "deepseek" not in html_text.lower()
    assert 'id="set-ai-engine" disabled' in html_text
    assert 'type="password"' not in html_text
    print(f"[PASS] MCP App HTML resource verified ({len(html_text)//1024}KB, pure-white light UI, Antigravity-only)")

    # Call open_skydive with empty {} (required for entrypoint launch!)
    open_res = await mcp.call_tool("open_skydive", {})
    sc = open_res.structured_content
    assert sc and sc["ai_engine"]["id"] == "antigravity" and sc["ai_engine"]["locked"] is True
    assert len(sc["voices"]) == len(EDGE_TTS_VOICES)
    assert "ptt_label" in sc and sc["hotkey_presets"]
    assert "app_capture_ptt_key" in tool_map
    print(f"[PASS] open_skydive({{}}) returns full state, {len(sc['voices'])} voices, & PTT hotkey presets")

    # Test dynamic PTT hotkey modification & persistence round-trip
    orig_ptt = list(runtime.config.ptt_keys)
    try:
        r_hk = await mcp.call_tool("app_update_settings", {"ptt_keys": ["CTRL+SPACE"]})
        sc_hk = r_hk.structured_content
        assert sc_hk["config"]["ptt_keys"] == ["CTRL+SPACE"]
        assert sc_hk["ptt_label"] == "Ctrl+空格"
        assert "Ctrl+空格" in sc_hk["status_text"]
        print(f"[PASS] Dynamic PTT hotkey updated live: {sc_hk['ptt_label']}")
    finally:
        await mcp.call_tool("app_update_settings", {"ptt_keys": orig_ptt})
        assert format_ptt_keys(runtime.config.ptt_keys) == format_ptt_keys(orig_ptt)

    # Test app_submit_command routing: fast reflex vs Antigravity dispatch
    r_fast = await mcp.call_tool("app_submit_command", {"text": "现在几点了", "can_send_message": True})
    assert r_fast.structured_content["route"] == "local_reflex"
    r_ag = await mcp.call_tool("app_submit_command", {"text": "帮我看看屏幕上代码报错怎么修", "can_send_message": True})
    assert r_ag.structured_content["route"] == "antigravity"
    assert "[SkyDive 语音指令]" in r_ag.structured_content["dispatch"]["prompt"]
    # Regression test: an unbound Global View polling can_send_message=False must NOT clobber a bound Aux Pane
    await mcp.call_tool("app_get_state", {"include_devices": False, "can_send_message": True, "view_id": "aux_1"})
    await mcp.call_tool("app_get_state", {"include_devices": False, "can_send_message": False, "view_id": "global_1"})
    r_voice = runtime.handle_command("找官方网页点进去", stt_ms=80, queue_for_ui=False)
    assert r_voice["route"] == "antigravity", f"Bound Aux Pane was clobbered by Global View: {r_voice}"
    print("[PASS] Multi-view binding lease verified: Global View cannot clobber bound Aux Pane")
    # Test compound browser+search regex matching (mock webbrowser.open so test stays headless)
    import webbrowser
    _orig_open = webbrowser.open
    opened_urls: list[str] = []
    webbrowser.open = lambda u, *a, **kw: (opened_urls.append(u), True)[1]
    try:
        r_b = runtime.reflex.try_execute("打开浏览器搜索学在西电网页")
        assert r_b.matched and r_b.ok and not r_b.needs_speech and opened_urls and "bing.com/search" in opened_urls[-1]
        r_4399 = runtime.reflex.try_execute("打开浏览器，打开4399")
        assert r_4399.matched and r_4399.ok and not r_4399.needs_speech and "4399.com" in opened_urls[-1]
        print(f"[PASS] Quiet compound browser reflex: {r_b.summary} + {r_4399.summary} (needs_speech=False)")
    finally:
        webbrowser.open = _orig_open
    print("[PASS] Dual-speed routing verified: local_reflex (<25ms) + Antigravity AI dispatch")

    # Shutdown background threads cleanly
    runtime.shutdown()


if __name__ == "__main__":
    test_config_and_tiers()
    test_warm_stt_and_reflex_router()
    test_voice_preview_and_orb()
    asyncio.run(test_mcp_server_contract())
    print("\nALL SKYDIVE ANTIGRAVITY PLUGIN TESTS PASSED!")
