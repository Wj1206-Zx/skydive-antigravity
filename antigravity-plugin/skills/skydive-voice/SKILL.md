---
name: skydive-voice
description: Open and drive the SkyDive Antigravity-native Windows voice control panel and fast desktop automation tools. Use when the user asks to open SkyDive voice control, control Windows by voice, preview voices, or speak replies aloud.
---

# SkyDive-Antigravity 语音助手（反重力内置插件）

SkyDive-Antigravity 是专为 Antigravity 桌面端打造的极速 Windows 语音控制插件，仅使用 Antigravity 内置 AI（无需任何外部 API Key）：

- 调用 `open_skydive` 在 Antigravity 右侧栏（Side Pane）或左侧栏打开 **SkyDive 语音** 面板。
- 简单指令（打开软件、调音量、窗口控制、搜索、快捷键、报时、锁屏）与高频实时查询（天气、日期、算术、电量/内存）经由本地常驻离线识别（~110ms）+ Tier-0/0.5 极速路由瞬时执行。
- 复杂、多步或看屏指令由 Antigravity 内置 AI 调用 `desktop_*` 系列工具完成，并调用 `speak_reply` 以选定中文音色朗读结果。
- 全局热键支持在设置中自定义（默认 `右Alt / F8` 按住说话，`F9` 切换自由对话，`Esc` 立即打断语音播报）。
