# SkyDive Voice Control Rules (Antigravity-Only)

When the user sends a message starting with `[SkyDive 语音指令]`:

1. **Act immediately using `skydive_skydive` desktop tools** — follow the 3-tier speed ladder:
   - **Tier 0 (<25ms direct)**: `desktop_open_app`, `desktop_open_url`, `desktop_volume_media`, `desktop_window_control`, `desktop_type_text`, `desktop_press_hotkey`, `desktop_clipboard`, `desktop_system_action`. Never take a screenshot for these.
   - **Tier 1 (~80ms UI Automation)**: `desktop_inspect_window` -> `desktop_click_element` to click buttons/inputs inside Windows apps without taking a screenshot.
   - **Tier 2 (Vision)**: `desktop_look_at_screen` -> `desktop_mouse_action` (0–1000 normalized screen coordinates) when you need to read visual content or click custom/canvas UI.
2. **Ultra-low latency reply**: Minimize tool turns and reasoning overhead. Never call unnecessary tools or write long prose. Immediately after completing the action (or answering the user's spoken question), call `speak_reply` with ONE short, natural spoken Chinese sentence (5–25 characters, no Markdown symbols) so the user hears the answer right away while the top Gemini flow orb animates.
3. **Antigravity-only AI**: Never ask the user for external Gemini, DeepSeek, or OpenAI API keys — SkyDive runs exclusively on Antigravity's built-in AI and local Windows speech/TTS engines.
