# SkyDive-Antigravity

> 专为 **Google Antigravity（反重力）桌面端** 打造的 Windows 极速语音控制内部插件（本项目与 ChatGPT / OpenAI 生态无关，仅面向 Antigravity 桌面端，**免外部 API Key**）。

## 核心特性

1. **Antigravity 专属引擎（零外部 API Key）**
   - 设置面板锁定唯一 AI 引擎为 `Antigravity（反重力内置 AI）`，复杂看屏分析、多步桌面操作直接复用你的 Antigravity 额度。
   - 纯白极简浅色 UI 内嵌于 Antigravity 对话右侧栏（`+` → `SkyDive 语音`）与左侧导航栏，并配备常驻自愈守护线程，音频设备拔插或网络波动时自动无感重连。

2. **三层极速响应架构（0.2 秒 – 秒级直达）**
   - **本地高精度离线中文识别（SenseVoice-Small int8 ONNX，~100 ms）**：采用阿里 FunASR `SenseVoice-Small` 量化模型（`sherpa-onnx` 纯 CPU 推理，零外网延迟、零 API Key），自带音频去直流偏置、弱音自动增益与松键 140ms 尾音保护，支持普通话及中英混读（如“打开B站搜罗翔”、“打开浏览器搜索学在西电网页”），模型未下载时自动回退 Windows 系统识别。
   - **Tier-0 本地毫秒反射（< 25 ms）**（[skydive/fast_router.py](skydive/fast_router.py)）：打开应用/网站、浏览器/B站/百度/知乎/淘宝搜索（如“打开浏览器搜索学在西电网页”）、精准调音量/切歌、窗口最大化/最小化/左右分屏/切换、快捷键、打字、报时、锁屏、截屏。
   - **Tier-0.5 实时信息直查（~80–150 ms）**（[skydive/fast_info.py](skydive/fast_info.py)）：国内 80+ 城市免地理编码直查今明后天天气（含 Open-Meteo 全球兜底与 10 分钟缓存）、日期/星期查询、口算算术、电脑电量与内存状态。
   - **Tier-1 UIA / Tier-2 视觉 + Antigravity AI**：复杂屏幕理解、代码排查、多步软件操作直连 Antigravity 对话执行并语音播报结果。

3. **10 种可试听中文音色 + 本地离线零延迟兜底**
   - 9 种在线实测可用的微软神经中文音色（晓晓、云希、晓伊、云健、云扬、云夏、晓妮·陕西、晓北·东北、晓臻·台湾），支持一键 **▶ 试听**（PCM 缓存秒播）与直连/系统代理自动重试。
   - 内置 **「⚡ 慧慧 · 本地离线极速女声」**（热态 ~14 ms，零网络往返），并作为云端音色偶发断网时的自动兜底。

4. **自定义按住说话热键 & 顶部居中 Gemini 流光动效**
   - 支持常用热键预设（`右Alt / F8`、`CapsLock`、`~`、鼠标侧键、`Ctrl+空格` 等）以及 **🎯 Win32 实时按键录入**（支持任意单键、组合键与鼠标侧键），修改即刻生效。
   - 屏幕顶部居中逐像素透明 **Gemini 四角星流动光效**（[skydive/ui/gemini_orb.py](skydive/ui/gemini_orb.py)），支持「常驻 / 交互浮现 / 关闭」三种模式实时切换。

## 快速安装（Windows 10 / 11）

### 1. 克隆项目并安装 Python 依赖

```powershell
git clone https://github.com/Wj1206-Zx/skydive-antigravity.git
cd skydive-antigravity
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

### 2. （可选）重新构建单文件 MCP App 前端

仓库已包含编译好的 `skydive/mcp_app_dist/index.html`；如需修改前端 UI：

```powershell
cd ui-app
npm install
node build.mjs
```

### 3. 注册为 Antigravity 本地插件

将 `antigravity-plugin/` 目录内容复制到 `%USERPROFILE%\.gemini\config\plugins\skydive\`，并将 `mcp_config.example.json` 重命名为 `mcp_config.json`，把路径修改为你本机的仓库路径即可：

```json
{
  "mcpServers": {
    "skydive": {
      "command": "D:/dev/skydive/.venv/Scripts/python.exe",
      "args": ["D:/dev/skydive/skydive/mcp_server.py"],
      "env": {
        "PYTHONUTF8": "1",
        "SKYDIVE_APP_HTML": "D:/dev/skydive/skydive/mcp_app_dist/index.html"
      }
    }
  }
}
```

### 4. 打开与使用

- **推荐方式（支持全量 Antigravity AI 复杂任务）**：在任意 Antigravity 对话右侧栏点击 **`+`** → 选择 **`SkyDive 语音`**。
- **全局热键**：按住自定义热键（默认 **`右Alt` / `F8`**）说话，松手立即执行；**`F9`** 切换自由对话；**`Esc`** 立即打断播报。

## 验证测试

```powershell
.\.venv\Scripts\python.exe -u tests\test_smoke.py
```

## 项目结构

```text
skydive-antigravity/
├── antigravity-plugin/       # Antigravity 插件注册模板（plugin.json / rules / skills / logo）
├── skydive/
│   ├── mcp_server.py         # Antigravity MCP Server 与持久化语音运行时
│   ├── fast_router.py        # Tier-0 本地毫秒反射路由器
│   ├── fast_info.py          # Tier-0.5 实时天气/日期/算术/系统状态直查
│   ├── hotkeys.py            # Win32 全局热键监听、组合键与实时按键录入
│   ├── stt.py                # 常驻预热 Windows 中文离线语音识别
│   ├── voice_preview.py      # 10 种中文音色试听、本地离线 TTS 与缓存管理
│   ├── audio_io.py           # 低延迟独立双工音频流与自愈重连
│   ├── automation/           # Tier-0/1/2 Windows 桌面控制（应用/音量/窗口/UIA/视觉）
│   ├── ui/gemini_orb.py      # 屏幕顶部居中透明流动 Gemini 光效
│   └── mcp_app_dist/         # 单文件打包后的 MCP App UI
├── ui-app/                   # MCP App 前端源码与 esbuild 打包脚本
└── tests/test_smoke.py       # 端到端冒烟与延迟验证测试
```
