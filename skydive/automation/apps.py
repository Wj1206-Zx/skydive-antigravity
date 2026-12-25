"""Smart Windows app indexer, Chinese/English launcher, and fast web opener."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import urllib.parse
import webbrowser
import winreg
from pathlib import Path
from typing import Optional

from .windows import find_window, focus_hwnd

# Common Chinese & English aliases -> candidate process stems / executables / URIs
APP_ALIASES: dict[str, list[str]] = {
    "微信": ["wechat", "weixin"],
    "wechat": ["wechat", "weixin"],
    "qq": ["qq", "qqnt"],
    "浏览器": ["msedge", "chrome", "firefox", "brave", "arc"],
    "edge": ["msedge"],
    "chrome": ["chrome"],
    "谷歌浏览器": ["chrome"],
    "记事本": ["notepad"],
    "notepad": ["notepad"],
    "计算器": ["calc", "calculator"],
    "calculator": ["calc"],
    "终端": ["wt", "powershell", "cmd"],
    "命令行": ["wt", "cmd"],
    "powershell": ["powershell", "pwsh"],
    "资源管理器": ["explorer"],
    "文件管理器": ["explorer"],
    "我的电脑": ["explorer"],
    "explorer": ["explorer"],
    "设置": ["ms-settings:"],
    "系统设置": ["ms-settings:"],
    "settings": ["ms-settings:"],
    "任务管理器": ["taskmgr"],
    "taskmgr": ["taskmgr"],
    "画图": ["mspaint"],
    "截图": ["ms-screenclip:"],
    "vscode": ["code"],
    "vs code": ["code"],
    "代码编辑器": ["code"],
    "网易云音乐": ["cloudmusic", "netease"],
    "网易云": ["cloudmusic", "netease"],
    "qq音乐": ["qqmusic"],
    "酷狗": ["kugou"],
    "spotify": ["spotify"],
    "飞书": ["feishu", "lark"],
    "钉钉": ["dingtalk"],
    "企业微信": ["wxwork"],
    "剪映": ["jianyingpro", "capcut"],
    "wps": ["wps", "ksolaunch"],
    "word": ["winword", "wps"],
    "excel": ["excel", "et"],
    "ppt": ["powerpnt", "wpp"],
    "powerpoint": ["powerpnt"],
    "obsidian": ["obsidian"],
    "notion": ["notion"],
    "steam": ["steam"],
    "discord": ["discord"],
    "telegram": ["telegram"],
    "控制面板": ["control"],
}

WEBSITE_ALIASES: dict[str, str] = {
    "b站": "https://www.bilibili.com",
    "哔哩哔哩": "https://www.bilibili.com",
    "bilibili": "https://www.bilibili.com",
    "百度": "https://www.baidu.com",
    "谷歌": "https://www.google.com",
    "google": "https://www.google.com",
    "youtube": "https://www.youtube.com",
    "油管": "https://www.youtube.com",
    "github": "https://github.com",
    "知乎": "https://www.zhihu.com",
    "淘宝": "https://www.taobao.com",
    "京东": "https://www.jd.com",
    "小红书": "https://www.xiaohongshu.com",
    "抖音": "https://www.douyin.com",
    "微博": "https://weibo.com",
    "豆瓣": "https://www.douban.com",
    "4399": "https://www.4399.com",
    "4399小游戏": "https://www.4399.com",
    "爱奇艺": "https://www.iqiyi.com",
    "腾讯视频": "https://v.qq.com",
    "优酷": "https://www.youku.com",
    "网易": "https://www.163.com",
    "高德地图": "https://www.amap.com",
}


class AppLauncher:
    """Indexes Start Menu shortcuts & Windows App Paths in background for <30ms launches."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._shortcuts: dict[str, str] = {}  # lowercase name -> full path (.lnk/.exe)
        self._indexed = False
        threading.Thread(target=self.refresh_index, daemon=True).start()

    def refresh_index(self) -> None:
        found: dict[str, str] = {}

        # 1. Start Menu shortcuts (.lnk)
        start_dirs = [
            Path(os.environ.get("ProgramData", r"C:\ProgramData"))
            / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("APPDATA", ""))
            / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        ]
        for root in start_dirs:
            if not root.exists():
                continue
            try:
                for p in root.rglob("*.lnk"):
                    stem = p.stem.lower().strip()
                    if stem and "uninstall" not in stem and "卸载" not in stem:
                        found.setdefault(stem, str(p))
            except Exception:
                pass

        # 2. Windows Registry App Paths
        reg_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, reg_path) as key:
                    i = 0
                    while True:
                        try:
                            sub_name = winreg.EnumKey(key, i)
                            i += 1
                            with winreg.OpenKey(key, sub_name) as sk:
                                exe_path, _ = winreg.QueryValueEx(sk, None)
                                exe_path = str(exe_path).strip().strip('"')
                                if exe_path and os.path.exists(exe_path):
                                    stem = sub_name.lower().removesuffix(".exe")
                                    found.setdefault(stem, exe_path)
                        except OSError:
                            break
            except OSError:
                pass

        # 3. Desktop shortcuts
        desktop = Path.home() / "Desktop"
        if desktop.exists():
            try:
                for p in desktop.glob("*.lnk"):
                    found.setdefault(p.stem.lower().strip(), str(p))
            except Exception:
                pass

        with self._lock:
            self._shortcuts = found
            self._indexed = True

    def _find_shortcut(self, candidates: list[str]) -> Optional[str]:
        with self._lock:
            shortcuts = dict(self._shortcuts)
        # Exact match first
        for c in candidates:
            cl = c.lower().strip()
            if cl in shortcuts:
                return shortcuts[cl]
        # Substring match
        for c in candidates:
            cl = c.lower().strip()
            if not cl:
                continue
            for name, path in shortcuts.items():
                if cl in name or name in cl:
                    return path
        return None

    def open_app(self, name_or_path: str, focus_if_running: bool = True) -> dict:
        raw = (name_or_path or "").strip()
        if not raw:
            return {"ok": False, "error": "应用名称不能为空"}
        low = raw.lower()

        # Check direct website alias if user asked to open B站/知乎 etc.
        if low in WEBSITE_ALIASES:
            webbrowser.open(WEBSITE_ALIASES[low])
            return {"ok": True, "action": "open_url", "target": WEBSITE_ALIASES[low]}

        # Direct existing file/folder path or URI scheme
        if os.path.exists(raw) or raw.startswith(("ms-settings:", "ms-screenclip:", "http://", "https://")):
            os.startfile(raw)
            return {"ok": True, "action": "launch", "target": raw}

        candidates = list(APP_ALIASES.get(low, []))
        if low not in candidates:
            candidates.insert(0, low)

        # 1. Focus already-running window first for instant switch (<15ms)
        if focus_if_running:
            for cand in candidates:
                if cand.endswith(":"):
                    continue
                win = find_window(cand)
                if win:
                    focus_hwnd(win.hwnd)
                    return {
                        "ok": True,
                        "action": "focused_existing",
                        "title": win.title,
                        "process": win.process,
                    }

        # 2. URI schemes in aliases (e.g., ms-settings:)
        for cand in candidates:
            if cand.endswith(":"):
                os.startfile(cand)
                return {"ok": True, "action": "launch_uri", "target": cand}

        # 3. Indexed Start Menu / Registry App Paths
        shortcut = self._find_shortcut(candidates)
        if shortcut:
            os.startfile(shortcut)
            return {"ok": True, "action": "launch_shortcut", "target": shortcut}

        # 4. PATH executables (calc, notepad, wt, code, explorer, etc.)
        for cand in candidates:
            exe = shutil.which(cand) or shutil.which(f"{cand}.exe")
            if exe:
                subprocess.Popen([exe], shell=False)
                return {"ok": True, "action": "launch_exe", "target": exe}

        # 5. Last resort: Windows ShellExecute
        try:
            os.startfile(raw)
            return {"ok": True, "action": "shell_open", "target": raw}
        except Exception as e:
            return {"ok": False, "error": f"找不到应用 '{raw}': {e}"}


def open_url_or_search(
    url_or_query: str,
    engine: str = "bing",
    is_search: bool = False,
) -> dict:
    """Open a URL or run a web search in the default browser instantly."""
    raw = (url_or_query or "").strip()
    if not raw:
        return {"ok": False, "error": "URL 或搜索内容不能为空"}

    low = raw.lower()
    if not is_search and low in WEBSITE_ALIASES:
        target = WEBSITE_ALIASES[low]
        webbrowser.open(target)
        return {"ok": True, "url": target}

    if not is_search and (
        low.startswith(("http://", "https://"))
        or ("." in raw and " " not in raw and not any("\u4e00" <= ch <= "\u9fff" for ch in raw))
    ):
        target = raw if low.startswith(("http://", "https://")) else f"https://{raw}"
        webbrowser.open(target)
        return {"ok": True, "url": target}

    q = urllib.parse.quote_plus(raw)
    eng = (engine or "bing").strip().lower()
    templates = {
        "baidu": f"https://www.baidu.com/s?wd={q}",
        "google": f"https://www.google.com/search?q={q}",
        "bing": f"https://www.bing.com/search?q={q}",
        "bilibili": f"https://search.bilibili.com/all?keyword={q}",
        "youtube": f"https://www.youtube.com/results?search_query={q}",
        "github": f"https://github.com/search?q={q}",
        "zhihu": f"https://www.zhihu.com/search?type=content&q={q}",
        "taobao": f"https://s.taobao.com/search?q={q}",
        "jd": f"https://search.jd.com/Search?keyword={q}",
        "xiaohongshu": f"https://www.xiaohongshu.com/search_result?keyword={q}",
        "douyin": f"https://www.douyin.com/search/{q}",
    }
    url = templates.get(eng, templates["bing"])
    webbrowser.open(url)
    return {"ok": True, "url": url, "engine": eng, "query": raw}
