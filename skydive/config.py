"""Antigravity-exclusive configuration for SkyDive Voice Plugin."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"
VOICE_CACHE_DIR = Path(r"D:\cache\skydive\voice_previews")
PHRASE_CACHE_DIR = Path(r"D:\cache\skydive\phrase_cache")
STT_MODEL_DIR = Path(r"D:\cache\skydive\models")

# Locked single AI engine: Antigravity only (no external API keys!)
ANTIGRAVITY_AI_ENGINE_ID = "antigravity"
ANTIGRAVITY_AI_ENGINE_LABEL = "Antigravity（反重力内置 AI · 唯一引擎，免外部 API Key）"


@dataclass
class AppConfig:
    # Locked strictly to Antigravity built-in AI
    ai_engine: str = ANTIGRAVITY_AI_ENGINE_ID

    # Speed optimization: execute simple single-step desktop commands locally in <30ms
    # before escalating complex/visual/multi-step requests to Antigravity AI
    local_reflex_enabled: bool = True

    # Voice output (100% free Edge-TTS neural Chinese voices, zero API key)
    tts_voice: str = "zh-CN-XiaoxiaoNeural"
    tts_rate: str = "+12%"
    tts_muted: bool = False
    # "smart" (do actions silently, only speak answers/errors) | "always" | "silent"
    reply_policy: str = "smart"

    # Interaction modes ("ptt" | "handsfree")
    voice_mode: str = "ptt"

    # Global hotkeys (Win32 VK names)
    ptt_keys: list[str] = field(default_factory=lambda: ["RALT", "F8"])
    toggle_handsfree_key: str = "F9"
    interrupt_key: str = "ESCAPE"

    # Audio devices (None = Windows system default)
    input_device: Optional[int] = None
    output_device: Optional[int] = None
    input_sample_rate: int = 16000
    output_sample_rate: int = 24000
    audio_chunk_ms: int = 20
    echo_suppression_in_handsfree: bool = True

    # Vision capture parameters (used when Antigravity calls look_at_screen)
    vision_max_width: int = 1280
    vision_jpeg_quality: int = 76

    # Execution & visual effects
    allow_shell: bool = True
    require_confirm_destructive: bool = True
    show_visual_overlay: bool = True

    # Upper-center flowing Gemini logo overlay ("always" | "active" | "off")
    gemini_orb_mode: str = "always"
    gemini_orb_y_ratio: float = 0.08

    def save(self, path: Path = DEFAULT_CONFIG_PATH) -> None:
        self.ai_engine = ANTIGRAVITY_AI_ENGINE_ID  # Enforce Antigravity-only
        path.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: Path = DEFAULT_CONFIG_PATH) -> "AppConfig":
        if not path.exists():
            cfg = cls()
            try:
                cfg.save(path)
            except OSError:
                pass
            return cfg
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            valid = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
            valid["ai_engine"] = ANTIGRAVITY_AI_ENGINE_ID
            legacy_map = {
                "zh-CN-XiaochenNeural": "zh-CN-XiaoxiaoNeural",
                "zh-CN-XiaohanNeural": "zh-TW-HsiaoChenNeural",
                "zh-CN-YunzeNeural": "zh-CN-YunjianNeural",
            }
            if valid.get("tts_voice") in legacy_map:
                valid["tts_voice"] = legacy_map[valid["tts_voice"]]
            return cls(**valid)
        except Exception:
            return cls()
