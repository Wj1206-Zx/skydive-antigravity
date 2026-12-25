"""Tier-0.5 Direct Real-Time Info Engine (<0.1-0.5s) for weather, date, arithmetic, and PC stats.

Bypasses heavy LLM reasoning turns for everyday factual voice queries so users get
true sub-second responses for questions like "明天西安天气怎么样", "后天星期几",
"35乘以28等于多少", or "电脑还有多少电".
"""

from __future__ import annotations

import ctypes
import datetime
import json
import math
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Optional

# Major Chinese cities -> (sojson_city_code, latitude, longitude) for ~80ms zero-geocoding lookup
CHINA_CITIES: dict[str, tuple[str, float, float]] = {
    "北京": ("101010100", 39.9042, 116.4074),
    "上海": ("101020100", 31.2304, 121.4737),
    "天津": ("101030100", 39.0842, 117.2009),
    "重庆": ("101040100", 29.5630, 106.5516),
    "哈尔滨": ("101050101", 45.8038, 126.5350),
    "长春": ("101060101", 43.8171, 125.3235),
    "沈阳": ("101070101", 41.8057, 123.4315),
    "大连": ("101070201", 38.9140, 121.6147),
    "呼和浩特": ("101080101", 40.8426, 111.7492),
    "石家庄": ("101090101", 38.0428, 114.5149),
    "保定": ("101090201", 38.8739, 115.4646),
    "唐山": ("101090501", 39.6309, 118.1802),
    "秦皇岛": ("101091101", 39.9354, 119.6005),
    "太原": ("101100101", 37.8706, 112.5489),
    "大同": ("101100201", 40.0768, 113.3001),
    "西安": ("101110101", 34.2658, 108.9541),
    "咸阳": ("101110200", 34.3296, 108.7090),
    "延安": ("101110300", 36.5854, 109.4898),
    "榆林": ("101110401", 38.2852, 109.7346),
    "渭南": ("101110501", 34.4999, 109.5098),
    "安康": ("101110701", 32.6848, 109.0293),
    "汉中": ("101110801", 33.0675, 107.0233),
    "宝鸡": ("101110901", 34.3619, 107.2373),
    "济南": ("101120101", 36.6512, 117.1201),
    "青岛": ("101120201", 36.0671, 120.3826),
    "烟台": ("101120501", 37.4638, 121.4479),
    "潍坊": ("101120601", 36.7067, 119.1618),
    "威海": ("101121301", 37.5131, 122.1204),
    "乌鲁木齐": ("101130101", 43.8256, 87.6168),
    "拉萨": ("101140101", 29.6500, 91.1000),
    "西宁": ("101150101", 36.6171, 101.7782),
    "兰州": ("101160101", 36.0611, 103.8343),
    "银川": ("101170101", 38.4872, 106.2309),
    "郑州": ("101180101", 34.7466, 113.6253),
    "开封": ("101180801", 34.7972, 114.3076),
    "洛阳": ("101180901", 34.6197, 112.4540),
    "南京": ("101190101", 32.0603, 118.7969),
    "无锡": ("101190201", 31.4912, 120.3119),
    "苏州": ("101190401", 31.2989, 120.5853),
    "南通": ("101190501", 31.9802, 120.8943),
    "扬州": ("101190601", 32.3942, 119.4129),
    "徐州": ("101190801", 34.2044, 117.2841),
    "常州": ("101191101", 31.8112, 119.9741),
    "武汉": ("101200101", 30.5928, 114.3055),
    "宜昌": ("101200901", 30.6919, 111.2865),
    "杭州": ("101210101", 30.2741, 120.1551),
    "嘉兴": ("101210301", 30.7461, 120.7555),
    "宁波": ("101210401", 29.8683, 121.5440),
    "绍兴": ("101210501", 30.0303, 120.5802),
    "台州": ("101210601", 28.6564, 121.4208),
    "温州": ("101210701", 27.9938, 120.6994),
    "金华": ("101210901", 29.0789, 119.6474),
    "合肥": ("101220101", 31.8206, 117.2272),
    "芜湖": ("101220301", 31.3529, 118.4331),
    "福州": ("101230101", 26.0745, 119.2965),
    "厦门": ("101230201", 24.4798, 118.0894),
    "泉州": ("101230501", 24.8741, 118.6757),
    "南昌": ("101240101", 28.6829, 115.8582),
    "长沙": ("101250101", 28.2282, 112.9388),
    "贵阳": ("101260101", 26.6470, 106.6302),
    "成都": ("101270101", 30.5728, 104.0668),
    "绵阳": ("101270401", 31.4675, 104.6791),
    "广州": ("101280101", 23.1291, 113.2644),
    "惠州": ("101280301", 23.1118, 114.4162),
    "深圳": ("101280601", 22.5431, 114.0579),
    "珠海": ("101280701", 22.2710, 113.5767),
    "佛山": ("101280801", 23.0215, 113.1214),
    "东莞": ("101281601", 23.0207, 113.7518),
    "中山": ("101281701", 22.5176, 113.3928),
    "昆明": ("101290101", 24.8801, 102.8329),
    "大理": ("101290201", 25.6065, 100.2676),
    "丽江": ("101291401", 26.8550, 100.2278),
    "南宁": ("101300101", 22.8170, 108.3665),
    "桂林": ("101300501", 25.2736, 110.2902),
    "海口": ("101310101", 20.0440, 110.1999),
    "三亚": ("101310201", 18.2528, 109.5119),
    "香港": ("101320101", 22.3193, 114.1694),
    "澳门": ("101330101", 22.1987, 113.5439),
    "台北": ("101340101", 25.0330, 121.5654),
    "高雄": ("101340201", 22.6273, 120.3014),
}

# Common Chinese offline STT homophones for city names
_CITY_HOMOPHONES: dict[str, str] = {
    "西岸": "西安",
    "喜安": "西安",
    "希安": "西安",
    "成度": "成都",
    "杭洲": "杭州",
    "深镇": "深圳",
    "广洲": "广州",
    "重青": "重庆",
    "郑洲": "郑州",
    "福洲": "福州",
    "苏洲": "苏州",
    "兰洲": "兰州",
    "南晶": "南京",
    "五汉": "武汉",
}

_WMO_ZH: dict[int, str] = {
    0: "晴", 1: "大部晴朗", 2: "多云", 3: "阴",
    45: "有雾", 48: "冻雾",
    51: "毛毛雨", 53: "小雨", 55: "细雨",
    61: "小雨", 63: "中雨", 65: "大雨",
    71: "小雪", 73: "中雪", 75: "大雪",
    80: "阵雨", 81: "中阵雨", 82: "强阵雨",
    95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "强雷暴",
}

_WEEKDAY_ZH = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")

# 10-minute in-memory weather cache: city_name -> (expires_at, parsed_payload)
_WEATHER_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_LAST_CITY: str = "北京"


@dataclass
class FastInfoResult:
    matched: bool
    tool_name: str = ""
    summary: str = ""
    spoken_reply: str = ""
    elapsed_ms: int = 0
    ok: bool = True
    raw: Optional[dict[str, Any]] = None


def _http_get_json(url: str, timeout: float = 2.6) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "SkyDive/1.2", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _clean_temp(s: str) -> str:
    m = re.search(r"-?\d+", str(s or ""))
    return m.group(0) if m else ""


def _speak_temp(val: str) -> str:
    if val.startswith("-"):
        return f"零下{val[1:]}"
    return val


def _fetch_city_weather(city: str) -> Optional[dict[str, Any]]:
    now = time.monotonic()
    cached = _WEATHER_CACHE.get(city)
    if cached and cached[0] > now:
        return cached[1]

    entry = CHINA_CITIES.get(city)
    # 1. Fast domestic Chinese weather API (~80-180ms!)
    if entry is not None:
        code, lat, lon = entry
        try:
            data = _http_get_json(f"http://t.weather.itboy.net/api/weather/city/{code}", timeout=2.2)
            if data.get("status") == 200 and data.get("data", {}).get("forecast"):
                fc_list = []
                for item in data["data"]["forecast"][:5]:
                    fc_list.append({
                        "date": item.get("ymd", ""),
                        "week": item.get("week", ""),
                        "type": item.get("type", ""),
                        "low": _clean_temp(item.get("low", "")),
                        "high": _clean_temp(item.get("high", "")),
                        "wind": f"{item.get('fx', '')}{item.get('fl', '')}".replace("<", "小于").strip(),
                        "notice": item.get("notice", ""),
                    })
                parsed = {
                    "city": city,
                    "source": "itboy",
                    "current_temp": _clean_temp(data["data"].get("wendu", "")),
                    "quality": data["data"].get("quality", ""),
                    "forecast": fc_list,
                }
                _WEATHER_CACHE[city] = (now + 600.0, parsed)
                return parsed
        except Exception:
            pass
    else:
        # Unknown city: resolve coordinates via Open-Meteo geocoding
        try:
            geo_url = (
                "https://geocoding-api.open-meteo.com/v1/search?count=1&language=zh&name="
                + urllib.parse.quote(city)
            )
            geo = _http_get_json(geo_url, timeout=2.5)
            results = geo.get("results") or []
            if not results:
                return None
            lat = float(results[0]["latitude"])
            lon = float(results[0]["longitude"])
            city = str(results[0].get("name") or city)
        except Exception:
            return None

    # 2. Fallback: Open-Meteo global forecast API
    try:
        om_url = (
            f"https://api.open-meteo.com/v1/forecast?latitude={lat:.4f}&longitude={lon:.4f}"
            "&daily=weather_code,temperature_2m_max,temperature_2m_min&current=temperature_2m,weather_code"
            "&timezone=Asia%2FShanghai&forecast_days=4"
        )
        om = _http_get_json(om_url, timeout=3.0)
        daily = om.get("daily", {})
        dates = daily.get("time", [])
        codes = daily.get("weather_code", [])
        tmax = daily.get("temperature_2m_max", [])
        tmin = daily.get("temperature_2m_min", [])
        fc_list = []
        for i in range(min(len(dates), len(codes), len(tmax), len(tmin))):
            fc_list.append({
                "date": dates[i],
                "week": "",
                "type": _WMO_ZH.get(int(codes[i]), "多云"),
                "low": str(round(float(tmin[i]))),
                "high": str(round(float(tmax[i]))),
                "wind": "",
                "notice": "",
            })
        if fc_list:
            cur_t = om.get("current", {}).get("temperature_2m")
            parsed = {
                "city": city,
                "source": "open-meteo",
                "current_temp": str(round(float(cur_t))) if cur_t is not None else "",
                "quality": "",
                "forecast": fc_list,
            }
            _WEATHER_CACHE[city] = (now + 600.0, parsed)
            return parsed
    except Exception:
        return None
    return None


def _detect_city(text: str) -> Optional[str]:
    s = text
    for bad, good in _CITY_HOMOPHONES.items():
        s = s.replace(bad, good)
    # Match longest known Chinese city name first
    for city in sorted(CHINA_CITIES.keys(), key=len, reverse=True):
        if city in s:
            return city
    # Try extracting "<城市>天气" pattern for smaller/foreign cities
    m = re.search(
        r"(?:查一下|查询|看看|问一下|今天|明天|后天|大后天|现在|实时)?\s*([\u4e00-\u9fa5]{2,5}?)(?:市|区|县)?(?:的)?(?:今天|明天|后天|大后天|现在|实时)?(?:天气|气温|温度|下雨|冷不冷)",
        s,
    )
    if m:
        cand = m.group(1)
        for stop in ("今天", "明天", "后天", "大后天", "现在", "这边", "当地", "本地", "外面", "一下", "帮我", "请问"):
            cand = cand.replace(stop, "")
        cand = cand.strip()
        if len(cand) >= 2:
            return _CITY_HOMOPHONES.get(cand, cand)
    return None


def _try_weather(s: str, t0: float) -> Optional[FastInfoResult]:
    global _LAST_CITY
    if not re.search(r"(天气|气温|温度|下雨|下雪|冷不冷|热不热|带伞)", s):
        return None
    if len(s) > 32:
        return None

    # Day offset
    day_idx = 0
    day_label = "今天"
    if "大后天" in s:
        day_idx, day_label = 3, "大后天"
    elif "后天" in s:
        day_idx, day_label = 2, "后天"
    elif "明天" in s or "明日" in s:
        day_idx, day_label = 1, "明天"

    city = _detect_city(s) or _LAST_CITY
    payload = _fetch_city_weather(city)
    if not payload or not payload.get("forecast"):
        return None

    _LAST_CITY = payload["city"]
    fc = payload["forecast"]
    idx = min(day_idx, len(fc) - 1)
    day = fc[idx]
    wtype = day["type"] or "多云"
    low = day["low"]
    high = day["high"]
    wind = day["wind"]

    if low and high:
        temp_spoken = f"{_speak_temp(low)}到{_speak_temp(high)}度"
        temp_ui = f"{low}~{high}℃"
    elif payload.get("current_temp"):
        temp_spoken = f"当前{_speak_temp(payload['current_temp'])}度"
        temp_ui = f"{payload['current_temp']}℃"
    else:
        temp_spoken = ""
        temp_ui = ""

    extra = ""
    if "下雨" in s or "带伞" in s:
        extra = "，记得带伞" if ("雨" in wtype) else "，预计不下雨"
    elif day_idx == 0 and payload.get("current_temp"):
        extra = f"，现在{_speak_temp(payload['current_temp'])}度"
    elif wind:
        extra = f"，{wind}"

    spoken = f"{day_label}{payload['city']}{wtype}，{temp_spoken}{extra}"
    summary = f"{day_label}{payload['city']}天气：{wtype} {temp_ui}"
    return FastInfoResult(
        matched=True,
        tool_name="fast_weather",
        summary=summary,
        spoken_reply=spoken,
        elapsed_ms=int((time.perf_counter() - t0) * 1000),
        ok=True,
        raw=payload,
    )


def _try_date(s: str, t0: float) -> Optional[FastInfoResult]:
    if not re.search(r"(几号|几日|几月|星期几|周几|礼拜几|日期)", s):
        return None
    if len(s) > 20:
        return None
    offset = 0
    label = "今天"
    if "大后天" in s:
        offset, label = 3, "大后天"
    elif "后天" in s:
        offset, label = 2, "后天"
    elif "明天" in s:
        offset, label = 1, "明天"
    elif "昨天" in s:
        offset, label = -1, "昨天"
    target = datetime.date.today() + datetime.timedelta(days=offset)
    wk = _WEEKDAY_ZH[target.weekday()]
    spoken = f"{label}是{target.month}月{target.day}日，{wk}"
    return FastInfoResult(
        matched=True,
        tool_name="fast_date",
        summary=f"{label} {target.isoformat()} {wk}",
        spoken_reply=spoken,
        elapsed_ms=int((time.perf_counter() - t0) * 1000),
        ok=True,
    )


def _try_math(s: str, t0: float) -> Optional[FastInfoResult]:
    if not re.search(r"(加|减|乘|除|\+|\-|\*|/|×|÷)", s):
        return None
    if not re.search(r"\d", s) or len(s) > 28:
        return None
    expr = s
    expr = re.sub(r"(?:帮我)?(?:算一下|计算|求)?", "", expr)
    expr = re.sub(r"(?:等于多少|是多少|等于几|等于|=|\?|？)+$", "", expr).strip()
    expr = expr.replace("加上", "+").replace("加", "+")
    expr = expr.replace("减去", "-").replace("减", "-")
    expr = expr.replace("乘以", "*").replace("乘", "*").replace("×", "*")
    expr = expr.replace("除以", "/").replace("除", "/").replace("÷", "/")
    expr = expr.replace(" ", "")
    if not re.fullmatch(r"[0-9+\-*/().]+", expr):
        return None
    if not any(op in expr for op in ("+", "-", "*", "/")):
        return None
    try:
        val = eval(expr, {"__builtins__": {}}, {})  # strictly numeric/operator validated above
        if not isinstance(val, (int, float)) or not math.isfinite(val):
            return None
        if abs(val - round(val)) < 1e-9:
            ans = str(int(round(val)))
        else:
            ans = f"{val:.2f}".rstrip("0").rstrip(".")
        return FastInfoResult(
            matched=True,
            tool_name="fast_math",
            summary=f"{expr} = {ans}",
            spoken_reply=f"等于{ans}",
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            ok=True,
        )
    except Exception:
        return None


def _try_system_stats(s: str, t0: float) -> Optional[FastInfoResult]:
    if re.search(r"(电量|多少电|剩多少电|电池)", s) and len(s) <= 18:
        class _SYSTEM_POWER_STATUS(ctypes.Structure):
            _fields_ = [
                ("ACLineStatus", ctypes.c_byte),
                ("BatteryFlag", ctypes.c_byte),
                ("BatteryLifePercent", ctypes.c_byte),
                ("SystemStatusFlag", ctypes.c_byte),
                ("BatteryLifeTime", ctypes.c_ulong),
                ("BatteryFullLifeTime", ctypes.c_ulong),
            ]
        st = _SYSTEM_POWER_STATUS()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
            pct = st.BatteryLifePercent
            ac = st.ACLineStatus == 1
            if pct == 255:
                reply = "当前为台式机电源直供，无内置电池"
            else:
                reply = f"当前电量百分之{pct}" + ("，正在充电" if ac else "，未接电源")
            return FastInfoResult(
                matched=True,
                tool_name="fast_battery",
                summary=f"电量 {pct}%" if pct != 255 else "电源直供",
                spoken_reply=reply,
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
                ok=True,
            )

    if re.search(r"(内存占用|内存还剩|多少内存|内存使用)", s) and len(s) <= 18:
        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        mem = _MEMORYSTATUSEX()
        mem.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
            avail_gb = mem.ullAvailPhys / (1024 ** 3)
            total_gb = mem.ullTotalPhys / (1024 ** 3)
            load = mem.dwMemoryLoad
            reply = f"内存已用百分之{load}，可用{avail_gb:.1f}G"
            return FastInfoResult(
                matched=True,
                tool_name="fast_memory",
                summary=f"内存 {load}% (可用 {avail_gb:.1f}/{total_gb:.0f}GB)",
                spoken_reply=reply,
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
                ok=True,
            )
    return None


def try_answer_fast_info(normalized_text: str) -> FastInfoResult:
    """Try answering real-time weather/date/math/system queries directly in <0.1-0.5s."""
    t0 = time.perf_counter()
    s = (normalized_text or "").strip()
    if not s:
        return FastInfoResult(matched=False)

    for fn in (_try_weather, _try_date, _try_math, _try_system_stats):
        res = fn(s, t0)
        if res is not None and res.matched:
            return res
    return FastInfoResult(matched=False)
