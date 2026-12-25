"""Tier-0 Instant Local Reflex Router (<25ms) for everyday Windows voice commands.

Executes unambiguous single-step desktop actions (apps, volume/media, windows, web search,
hotkeys, typing, time/lock) locally in milliseconds with smart Chinese homophone correction,
while passing complex / visual / multi-step / coding requests straight to Antigravity AI.
"""

from __future__ import annotations

import datetime
import re
import time
from dataclasses import dataclass
from typing import Any, Optional

from .automation.apps import APP_ALIASES, WEBSITE_ALIASES, AppLauncher, open_url_or_search
from .automation.input_ctrl import press_hotkey, type_text_fast
from .automation.volume import control_media_or_volume
from .automation.windows import control_window
from .fast_info import try_answer_fast_info


@dataclass
class ReflexResult:
    matched: bool
    tool_name: str = ""
    summary: str = ""
    spoken_reply: str = ""
    elapsed_ms: int = 0
    ok: bool = True
    needs_speech: bool = False
    raw: Optional[dict[str, Any]] = None


# Common Windows offline zh-CN STT homophone corrections
_HOMOPHONE_FIXES: list[tuple[str, str]] = [
    ("威信", "微信"), ("微兴", "微信"), ("卫星", "微信"),
    ("音亮", "音量"), ("声因", "声音"), ("声阴", "声音"),
    ("条到", "调到"), ("调高", "调大"), ("调低", "调小"), ("条大", "调大"), ("条小", "调小"),
    ("浏览起", "浏览器"), ("流览器", "浏览器"),
    ("计事本", "记事本"), ("寄事本", "记事本"),
    ("计算起", "计算器"), ("计酸器", "计算器"),
    ("所屏", "锁屏"), ("锁平", "锁屏"),
    ("关必", "关闭"), ("最打化", "最大化"), ("最小画", "最小化"),
    ("下一手", "下一首"), ("上一手", "上一首"), ("暂亭", "暂停"),
    ("壁站", "B站"), ("必站", "B站"), ("哔站", "B站"), ("b站", "B站"),
    ("知呼", "知乎"), ("白度", "百度"), ("谷哥", "谷歌"),
    ("桌免", "桌面"), ("窗扣", "窗口"), ("节图", "截图"),
]

_CN_DIGIT = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def normalize_chinese_speech(text: str) -> str:
    s = (text or "").strip()
    for bad, good in _HOMOPHONE_FIXES:
        s = s.replace(bad, good)
    # Strip polite fillers from start/end
    s = re.sub(r"^(请|帮我|麻烦|帮忙|给我|立刻|马上|赶紧|把)+", "", s).strip()
    s = re.sub(r"[。！？!?，,、]+$", "", s).strip()
    return s


def parse_cn_int(token: str) -> Optional[int]:
    token = (token or "").strip().replace("%", "").replace("百分之", "")
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if token == "一百":
        return 100
    if token == "十":
        return 10
    total = 0
    if "十" in token:
        parts = token.split("十", 1)
        tens = _CN_DIGIT.get(parts[0], 1) if parts[0] else 1
        ones = _CN_DIGIT.get(parts[1], 0) if parts[1] else 0
        total = tens * 10 + ones
        return total
    if len(token) == 1 and token in _CN_DIGIT:
        return _CN_DIGIT[token]
    return None


def _is_multi_step(s: str) -> bool:
    """Avoid hijacking multi-step / complex instructions — let Antigravity AI handle them."""
    if len(s) > 28:
        return True
    if any(sep in s for sep in ("然后", "并且", "顺便", "接着", "再帮我", "发给", "看看", "分析", "总结", "帮我写", "翻译", "解释", "怎么", "为什么", "屏幕", "报错", "代码")):
        return True
    return False


class LocalReflexRouter:
    """Matches clear single-step desktop commands and executes them in <25ms locally."""

    def __init__(self, launcher: AppLauncher) -> None:
        self.launcher = launcher

    def try_execute(self, raw_text: str) -> ReflexResult:
        t0 = time.perf_counter()
        s = normalize_chinese_speech(raw_text)
        if not s:
            return ReflexResult(matched=False)

        # ---- 0. Tier-0.5 Direct Real-Time Info (~80-300ms: weather, date, math, battery/RAM) ----
        # Checked before _is_multi_step so natural queries like "查一下明天西安天气怎么样" hit fast path!
        info = try_answer_fast_info(s)
        if info.matched:
            return ReflexResult(
                matched=True,
                tool_name=info.tool_name,
                summary=info.summary,
                spoken_reply=info.spoken_reply,
                elapsed_ms=info.elapsed_ms,
                ok=info.ok,
                needs_speech=True,
                raw=info.raw,
            )

        # Normalize compound "打开浏览器，打开4399" / "用浏览器打开B站" -> "打开4399"
        s = re.sub(
            r"^(?:打开|启动|用)\s*(?:默认)?(?:浏览器|edge|chrome|谷歌浏览器)\s*[，,、\s]*(?:并|然后|再去|去)?\s*(?:打开|访问|进入|上)\s*",
            "打开",
            s,
            flags=re.I,
        ).strip()

        if _is_multi_step(s):
            return ReflexResult(matched=False)

        # ---- 1. Volume & Media Controls (~4ms) ----
        m_vol_set = re.match(r"^(?:电脑|系统)?(?:音量|声音)?(?:调到|设为|设置到|开到|改到|调整到|调成)\s*([0-9一二两三四五六七八九十百%百分之]+)$", s)
        if not m_vol_set:
            m_vol_set = re.match(r"^(?:把)?(?:电脑|系统)?(?:音量|声音)(?:调到|设为|设置到|开到|调成)\s*([0-9一二两三四五六七八九十百%百分之]+)$", s)
        if m_vol_set:
            val = parse_cn_int(m_vol_set.group(1))
            if val is not None and 0 <= val <= 100:
                res = control_media_or_volume("set", val)
                return self._done("volume_media", f"音量→{val}%", f"音量已调到{val}", res, t0)

        if re.match(r"^(?:静音|关掉声音|关闭声音|闭嘴静音)$", s):
            res = control_media_or_volume("mute")
            return self._done("volume_media", "静音", "已静音", res, t0)

        if re.match(r"^(?:取消静音|打开声音|恢复声音|开声音)$", s):
            res = control_media_or_volume("unmute")
            return self._done("volume_media", "取消静音", "已恢复声音", res, t0)

        if re.match(r"^(?:音量|声音)?(?:调大|大一点|大点|加大|升高|提高|大声点)(?:一点|点)?$", s):
            res = control_media_or_volume("up", 12)
            v = res.get("volume", "")
            return self._done("volume_media", f"音量+{v}%", f"音量调大了，现在{v}", res, t0)

        if re.match(r"^(?:音量|声音)?(?:调小|小一点|小点|减小|降低|轻一点|小声点)(?:一点|点)?$", s):
            res = control_media_or_volume("down", 12)
            v = res.get("volume", "")
            return self._done("volume_media", f"音量-{v}%", f"音量调小了，现在{v}", res, t0)

        if re.match(r"^(?:现在)?(?:音量|声音)(?:是多少|多大|多少)$", s):
            res = control_media_or_volume("get")
            v = res.get("volume", 0)
            return self._done("volume_media", f"查询音量={v}%", f"当前音量百分之{v}", res, t0, needs_speech=True)

        if re.match(r"^(?:暂停|暂停播放|继续播放|播放音乐|暂停音乐|播放暂停)$", s):
            res = control_media_or_volume("play_pause")
            return self._done("volume_media", "播放/暂停", "好的", res, t0)

        if re.match(r"^(?:下一首|切歌|换一首歌|下一曲)$", s):
            res = control_media_or_volume("next")
            return self._done("volume_media", "下一首", "已切下一首", res, t0)

        if re.match(r"^(?:上一首|上一曲)$", s):
            res = control_media_or_volume("prev")
            return self._done("volume_media", "上一首", "已切上一首", res, t0)

        # ---- 2. Window Management (~3ms) ----
        if re.match(r"^(?:显示桌面|回到桌面|返回桌面|回桌面)$", s):
            res = control_window("show_desktop")
            return self._done("window_control", "显示桌面", "已显示桌面", res, t0)

        if re.match(r"^(?:最大化|窗口最大化|放大窗口)$", s):
            res = control_window("maximize")
            return self._done("window_control", "最大化", "已最大化", res, t0)

        if re.match(r"^(?:最小化|窗口最小化|缩小窗口)$", s):
            res = control_window("minimize")
            return self._done("window_control", "最小化", "已最小化", res, t0)

        if re.match(r"^(?:左分屏|窗口靠左|放左边)$", s):
            res = control_window("snap_left")
            return self._done("window_control", "左分屏", "已靠左分屏", res, t0)

        if re.match(r"^(?:右分屏|窗口靠右|放右边)$", s):
            res = control_window("snap_right")
            return self._done("window_control", "右分屏", "已靠右分屏", res, t0)

        if re.match(r"^(?:关闭当前窗口|关掉当前窗口|关闭窗口)$", s):
            res = control_window("close")
            return self._done("window_control", "关闭窗口", "已关闭窗口", res, t0)

        m_focus = re.match(r"^(?:切换到|切到|转到|显示)\s*(.+)$", s)
        if m_focus:
            target = m_focus.group(1).strip()
            res = control_window("focus", target)
            if res.get("ok"):
                return self._done("window_control", f"切到 {target}", f"已切换到{target}", res, t0)

        # ---- 3. Quick System Actions (~10ms) ----
        if re.match(r"^(?:现在)?(?:几点|几点钟|什么时间)(?:了)?$|^(?:当前时间|报时)$", s):
            now = datetime.datetime.now()
            reply = f"现在是{now.hour}点{now.minute:02d}分"
            return self._done("system_action", "报时", reply, {"ok": True, "time": reply}, t0, needs_speech=True)

        if re.match(r"^(?:锁屏|锁定电脑|锁定屏幕)$", s):
            import ctypes
            ctypes.windll.user32.LockWorkStation()
            return self._done("system_action", "锁屏", "已锁屏", {"ok": True}, t0)

        if re.match(r"^(?:截屏|截图|区域截图)$", s):
            res = press_hotkey("win+shift+s")
            return self._done("press_hotkey", "截屏", "已打开截图", res, t0)

        # ---- 4. Quick Web Search (~15ms) ----
        # Supports natural phrasings like: "打开浏览器搜索学在西电网页", "用百度搜...", "打开B站搜罗翔", "搜索..."
        m_search = re.match(
            r"^(?:(?:打开|启动|用|去|在|上)\s*)?"
            r"(?:默认)?(?:浏览器|网页|edge|chrome|谷歌浏览器|百度|谷歌|google|必应|bing|b站|哔哩哔哩|知乎|油管|youtube|github|淘宝|京东|小红书|抖音)?"
            r"(?:里|上|中|并且|并|然后)?\s*"
            r"(?:搜索|搜一下|搜一搜|查一下|查一查|找一下|查找|搜)\s*(.+)$",
            s,
            re.I,
        )
        if m_search:
            query = m_search.group(1).strip()
            if query:
                prefix = s[: m_search.start(1)].lower()
                eng = "bing"
                for kw, code in (
                    ("百度", "baidu"),
                    ("谷歌浏览器", "bing"),
                    ("谷歌", "google"),
                    ("google", "google"),
                    ("必应", "bing"),
                    ("bing", "bing"),
                    ("b站", "bilibili"),
                    ("哔哩哔哩", "bilibili"),
                    ("知乎", "zhihu"),
                    ("油管", "youtube"),
                    ("youtube", "youtube"),
                    ("github", "github"),
                    ("淘宝", "taobao"),
                    ("京东", "jd"),
                    ("小红书", "xiaohongshu"),
                    ("抖音", "douyin"),
                ):
                    if kw in prefix:
                        eng = code
                        break
                res = open_url_or_search(query, engine=eng, is_search=True)
                return self._done("open_url_or_search", f"搜索:{query[:14]}", f"已为你搜索{query[:12]}", res, t0)

        # ---- 5. Quick App / Website Launch (~15ms) ----
        m_open = re.match(r"^(?:打开|启动|开启|运行)\s*(.+)$", s)
        if m_open:
            target = m_open.group(1).strip()
            low = target.lower()
            stripped = re.sub(r"(?:网页|网站|官网|主页|首页)$", "", target).strip()
            stripped_low = stripped.lower()
            if low in WEBSITE_ALIASES or low in APP_ALIASES:
                res = self.launcher.open_app(target, focus_if_running=True)
                if res.get("ok"):
                    return self._done("open_app", f"打开 {target}", f"已打开{target}", res, t0)
            if stripped and (stripped_low in WEBSITE_ALIASES or stripped_low in APP_ALIASES):
                res = self.launcher.open_app(stripped, focus_if_running=True)
                if res.get("ok"):
                    return self._done("open_app", f"打开 {stripped}", f"已打开{stripped}", res, t0)
            # "打开学在西电网页 / 打开XX官网" -> open direct browser search immediately (<15ms)
            if re.search(r"(?:网页|网站|官网|主页|首页)$", target) and stripped:
                res = open_url_or_search(target, engine="bing", is_search=True)
                return self._done("open_url_or_search", f"打开网页:{stripped[:12]}", f"已为你打开{stripped[:10]}网页", res, t0)
            # Also try indexed Start Menu shortcuts directly if short single app name
            if len(target) <= 14 and " " not in target:
                res = self.launcher.open_app(target, focus_if_running=True)
                if res.get("ok"):
                    return self._done("open_app", f"打开 {target}", f"已打开{target}", res, t0)

        # ---- 6. Quick Hotkeys & Direct Typing (~15ms) ----
        hk_table = {
            "复制": ("ctrl+c", "已复制"),
            "粘贴": ("ctrl+v", "已粘贴"),
            "撤销": ("ctrl+z", "已撤销"),
            "保存": ("ctrl+s", "已保存"),
            "全选": ("ctrl+a", "已全选"),
            "刷新": ("f5", "已刷新"),
            "新建标签": ("ctrl+t", "已新建标签"),
            "新建标签页": ("ctrl+t", "已新建标签"),
            "关闭标签": ("ctrl+w", "已关闭标签"),
            "关闭标签页": ("ctrl+w", "已关闭标签"),
            "回车": ("enter", "好的"),
            "确认": ("enter", "好的"),
        }
        if s in hk_table:
            combo, reply = hk_table[s]
            res = press_hotkey(combo)
            return self._done("press_hotkey", combo, reply, res, t0)

        m_type = re.match(r"^(?:输入|打字|写入)\s*(.+)$", s)
        if m_type:
            content = m_type.group(1).strip()
            if content:
                res = type_text_fast(content, press_enter=False)
                return self._done("type_text", f"输入:{content[:12]}", "已输入", res, t0)

        return ReflexResult(matched=False)

    @staticmethod
    def _done(
        tool: str,
        summary: str,
        spoken: str,
        res: dict[str, Any],
        t0: float,
        needs_speech: bool = False,
    ) -> ReflexResult:
        ms = int((time.perf_counter() - t0) * 1000)
        ok = bool(res.get("ok", True))
        return ReflexResult(
            matched=True,
            tool_name=tool,
            summary=summary,
            spoken_reply=spoken if ok else f"操作失败：{str(res.get('error', ''))[:20]}",
            elapsed_ms=ms,
            ok=ok,
            needs_speech=(needs_speech or not ok),
            raw=res,
        )
