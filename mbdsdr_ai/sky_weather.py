# SPDX-License-Identifier: MIT
"""
sky_weather.py — 天气/云量驱动的今晚观测决策层
================================================

回答的不是“天气多少度”，而是：

    「今晚能不能看？看什么？什么时候看？」

数据源：Open-Meteo 公开预报 API（无需密钥）。请求走 ``urllib``，并遵守
仓内统一的 ``MBDSDR_OFFLINE`` 禁网门；离线且无缓存时返回 ``available=False``
与明确原因，绝不编造云量。结果按经纬度缓存到
``~/.mbdsdr/weather_cache/``（默认 30 分钟），对手机流量友好。

评分只做“观测适宜度”这一件事：云量是主项，降水概率/能见度/湿度/风速
为修正项。评分函数是可解释的（返回扣分原因），不是黑盒。

依赖：只读 ``atmosphere`` 的晨昏时刻 + 本模块的天气小时序列；天体可见性
交给 :mod:`mbdsdr_ai.sky_resolver`，不在本模块重算坐标。
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

__all__ = [
    "WEATHER_API_URL",
    "CACHE_DIR",
    "CACHE_TTL_S",
    "fetch_weather",
    "score_observing_hour",
    "assess_night",
    "plan_observing_night",
    "night_window",
]

WEATHER_API_URL = "https://api.open-meteo.com/v1/forecast"
CACHE_DIR = os.path.join(os.path.expanduser("~"), ".mbdsdr", "weather_cache")
CACHE_TTL_S = 1800.0

_HOURLY_VARS = (
    "temperature_2m",
    "relative_humidity_2m",
    "dew_point_2m",
    "cloud_cover",
    "cloud_cover_low",
    "cloud_cover_mid",
    "cloud_cover_high",
    "precipitation_probability",
    "precipitation",
    "visibility",
    "wind_speed_10m",
)


def _offline() -> bool:
    """是否禁网（用叶子 net_policy 的公开名）。

    旧写法 ``from .orbit import _network_disabled`` 会抛 ImportError 并被
    ``except: return False`` 吞掉，等于「离线模式永远不生效」——离线时仍会
    去读网络缓存路径，与「离线优先、不静默联网」的口径相反。
    """
    from .net_policy import network_disabled
    return bool(network_disabled())


def _cache_path(lat: float, lon: float) -> str:
    return os.path.join(CACHE_DIR, f"wx_{float(lat):.3f}_{float(lon):.3f}.json")


def _read_cache(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        if not isinstance(payload, dict):
            return None
        age = time.time() - float(payload.get("fetched_at_unix", 0.0))
        if age < 0 or age > CACHE_TTL_S:
            return None
        return payload
    except (OSError, ValueError, TypeError):
        return None


def _write_cache(path: str, payload: Dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        # 缓存写失败不影响本次预报；不把磁盘问题伪装成天气问题
        pass


def _http_get_json(url: str, timeout: float) -> Dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "MBDSDR-AI/1.0"})
    with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def _parse_time_to_unix(text: str) -> Optional[float]:
    if not text:
        return None
    try:
        s = str(text).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return float(dt.timestamp())
    except (ValueError, TypeError):
        return None


def parse_open_meteo(raw: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把 Open-Meteo 的 ``hourly`` 列式响应摊平成按时间排序的小时列表。"""
    hourly = (raw or {}).get("hourly") or {}
    times = hourly.get("time") or []
    rows: List[Dict[str, Any]] = []
    for i, tstr in enumerate(times):
        unix = _parse_time_to_unix(tstr)
        if unix is None:
            continue
        row: Dict[str, Any] = {"time_utc": str(tstr), "unix": unix}
        for key in _HOURLY_VARS:
            arr = hourly.get(key)
            val = None
            if isinstance(arr, list) and i < len(arr):
                val = arr[i]
            row[key] = (float(val) if isinstance(val, (int, float)) else None)
        rows.append(row)
    rows.sort(key=lambda r: r["unix"])
    return rows


def fetch_weather(latitude_deg: float, longitude_deg: float, *,
                  timeout: float = 8.0,
                  force: bool = False,
                  fetcher: Optional[Callable[[float, float], Dict[str, Any]]] = None,
                  forecast_days: int = 2) -> Dict[str, Any]:
    """抓取/读取天气预报。返回 JSON 友好 dict。

    ``fetcher`` 可注入（测试/离线数据源），签名 ``(lat, lon) -> raw``；
    此时不触网。否则先看 30 分钟缓存，再按 ``MBDSDR_OFFLINE`` 决定是否联网。

    返回字段：``available`` / ``source`` / ``hourly`` / ``error`` / ``offline``
    / ``fetched_at_unix``。失败时 ``available=False``，调用方不得据此声称
    “今晚晴朗”。
    """
    lat = float(latitude_deg)
    lon = float(longitude_deg)
    path = _cache_path(lat, lon)

    if fetcher is not None:
        try:
            raw = fetcher(lat, lon)
        except Exception as e:  # noqa: BLE001 - 注入源失败也如实上报
            logger.debug("注入的天气数据源失败，按不可用上报: %s", e)
            return {"available": False, "source": "injected", "hourly": [],
                    "error": f"注入的天气数据源失败: {e}", "offline": False}
        rows = parse_open_meteo(raw)
        if not rows:
            return {"available": False, "source": "injected", "hourly": [],
                    "error": "注入的天气数据不含可解析的 hourly 时间序列"}
        return {"available": True, "source": "injected",
                "fetched_at_unix": time.time(), "hourly": rows}

    cached = None if force else _read_cache(path)
    if cached is not None:
        rows = parse_open_meteo(cached.get("raw") or {})
        if rows:
            return {"available": True, "source": "cache",
                    "fetched_at_unix": float(cached.get("fetched_at_unix", 0.0)),
                    "hourly": rows}

    if _offline():
        return {"available": False, "source": "open-meteo", "hourly": [],
                "offline": True,
                "error": ("离线模式（MBDSDR_OFFLINE）：天气/云量需要联网，"
                          "已拒绝；观测决策只能基于历史缓存或用户本地判断")}

    params = {
        "latitude": f"{lat:.4f}",
        "longitude": f"{lon:.4f}",
        "hourly": ",".join(_HOURLY_VARS),
        "timezone": "UTC",
        "forecast_days": str(max(1, min(int(forecast_days), 7))),
    }
    url = WEATHER_API_URL + "?" + urllib.parse.urlencode(params)
    try:
        raw = _http_get_json(url, timeout)
    except Exception as e:  # noqa: BLE001 - 网络失败必须诚实返回
        logger.debug("天气服务请求失败，按不可用上报: %s", e)
        return {"available": False, "source": "open-meteo", "hourly": [],
                "offline": False, "error": f"天气服务请求失败: {e}"}

    rows = parse_open_meteo(raw)
    if not rows:
        return {"available": False, "source": "open-meteo", "hourly": [],
                "offline": False, "error": "天气服务返回中没有可解析的小时数据"}
    payload = {"fetched_at_unix": time.time(), "raw": raw}
    _write_cache(path, payload)
    return {"available": True, "source": "open-meteo",
            "fetched_at_unix": payload["fetched_at_unix"], "hourly": rows}


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(x)))


def score_observing_hour(hour: Dict[str, Any]) -> Dict[str, Any]:
    """给一个小时打观测适宜度 0–100，并返回扣分原因。

    主项：总云量 ``cloud_cover``。修正项：降水概率/降水量、能见度、
    相对湿度、风速。缺失字段不猜，只在有值时扣分。
    """
    score = 100.0
    reasons: List[str] = []

    cloud = hour.get("cloud_cover")
    if cloud is not None:
        c = _clamp(cloud, 0.0, 100.0)
        # 云量是硬门：80% 以上基本不可观测
        score -= 0.70 * c
        if c >= 80:
            reasons.append(f"云量 {c:.0f}%（几乎全遮）")
        elif c >= 50:
            reasons.append(f"云量 {c:.0f}%（多云）")
        elif c >= 20:
            reasons.append(f"云量 {c:.0f}%（少云）")

    low = hour.get("cloud_cover_low")
    if low is not None and low >= 60:
        score -= 0.08 * _clamp(low, 0, 100)
        reasons.append(f"低云 {low:.0f}%（贴地云更挡观测）")

    pp = hour.get("precipitation_probability")
    if pp is not None:
        score -= 0.30 * _clamp(pp, 0.0, 100.0)
        if pp >= 50:
            reasons.append(f"降水概率 {pp:.0f}%")

    precip = hour.get("precipitation")
    if precip is not None and precip > 0:
        score -= min(30.0, 10.0 * float(precip))
        reasons.append(f"降水量 {precip:.1f} mm")

    vis = hour.get("visibility")
    if vis is not None:
        km = float(vis) / 1000.0
        if km < 20.0:
            score -= min(30.0, (20.0 - km) * 1.5)
            reasons.append(f"能见度 {km:.1f} km")

    rh = hour.get("relative_humidity_2m")
    if rh is not None:
        if rh >= 90:
            score -= min(20.0, (rh - 90.0) * 2.0)
            reasons.append(f"湿度 {rh:.0f}%（易结露/雾）")
        elif rh >= 80:
            score -= 5.0
            reasons.append(f"湿度 {rh:.0f}%")

    wind = hour.get("wind_speed_10m")
    if wind is not None and wind >= 25:
        score -= min(20.0, (float(wind) - 25.0) * 0.8)
        reasons.append(f"风速 {float(wind):.0f} km/h（影响架设稳定）")

    score = _clamp(score, 0.0, 100.0)
    if score >= 80:
        grade = "excellent"
    elif score >= 60:
        grade = "good"
    elif score >= 40:
        grade = "marginal"
    else:
        grade = "bad"
    return {"score": round(score, 1), "grade": grade,
            "reasons": reasons,
            "available_fields": sorted(k for k in _HOURLY_VARS
                                       if hour.get(k) is not None)}


# ---------------------------------------------------------------------------
# 夜间窗口
# ---------------------------------------------------------------------------
def night_window(local_date: date, latitude_deg: float, longitude_deg: float
                 ) -> Dict[str, Any]:
    """给定本地日期，返回“当晚”的暗夜窗口（UTC Unix 秒）。

    口径：当晚天文暮光结束 -> 次日天文晨光开始（太阳中心 -18°）。
    高纬极昼/极夜等导致事件缺失时，退回民用暮光；再缺则退回
    当地 20:00–次日 06:00 的固定窗口，并标明 ``fallback``。
    """
    from .atmosphere import compute_twilight_times

    gs = SimpleNamespace(lat_deg=float(latitude_deg),
                         lon_deg=float(longitude_deg))
    try:
        today = compute_twilight_times(local_date, gs)
        tomorrow = compute_twilight_times(local_date + timedelta(days=1), gs)
    except Exception as e:  # noqa: BLE001 - 极区/坏输入退回固定窗口
        logger.debug("晨昏时刻计算失败，退回 20:00-06:00 固定窗口: %s", e)
        base = datetime(local_date.year, local_date.month, local_date.day,
                        20, 0, tzinfo=timezone.utc)
        end_dt = base + timedelta(hours=10)
        return {
            "start_unix": float(base.timestamp()),
            "end_unix": float(end_dt.timestamp()),
            "start_utc": base.strftime("%Y-%m-%d %H:%M UTC"),
            "end_utc": end_dt.strftime("%Y-%m-%d %H:%M UTC"),
            "twilight_mode": "fallback",
            "fallback": True,
        }

    start = today.astronomical_twilight_end
    end = tomorrow.astronomical_twilight_start
    mode = "astronomical"
    if start is None or end is None:
        start = today.civil_twilight_end
        end = tomorrow.civil_twilight_start
        mode = "civil"
    if start is None or end is None:
        base = datetime(local_date.year, local_date.month, local_date.day,
                        20, 0, tzinfo=timezone.utc)
        start = base
        end = base + timedelta(hours=10)
        mode = "fallback"
    return {
        "start_unix": float(start.timestamp()),
        "end_unix": float(end.timestamp()),
        "start_utc": start.strftime("%Y-%m-%d %H:%M UTC"),
        "end_utc": end.strftime("%Y-%m-%d %H:%M UTC"),
        "twilight_mode": mode,
        "fallback": mode == "fallback",
    }


def _local_date_from_unix(unix_s: float, tz_offset_hours: float) -> date:
    tz = timezone(timedelta(hours=float(tz_offset_hours)))
    return datetime.fromtimestamp(float(unix_s), tz).date()


def _hours_in_window(rows: List[Dict[str, Any]], start: float,
                     end: float) -> List[Dict[str, Any]]:
    return [r for r in rows if start <= r["unix"] <= end]


def _best_run(scored: List[Dict[str, Any]], threshold: float) -> Optional[Dict[str, Any]]:
    """在逐小时评分里找“最长/最高”的连续可观测窗口。"""
    best = None
    run: List[Dict[str, Any]] = []
    for row in scored:
        if row["observing"]["score"] >= threshold:
            run.append(row)
        else:
            if run:
                cand = _run_summary(run)
                if best is None or (cand["hours"] > best["hours"] or
                                    (cand["hours"] == best["hours"] and
                                     cand["mean_score"] > best["mean_score"])):
                    best = cand
                run = []
    if run:
        cand = _run_summary(run)
        if best is None or (cand["hours"] > best["hours"] or
                            (cand["hours"] == best["hours"] and
                             cand["mean_score"] > best["mean_score"])):
            best = cand
    return best


def _run_summary(run: List[Dict[str, Any]]) -> Dict[str, Any]:
    scores = [r["observing"]["score"] for r in run]
    return {
        "start_unix": run[0]["unix"],
        "end_unix": run[-1]["unix"] + 3600.0,
        "start_utc": run[0]["time_utc"],
        "end_utc": run[-1]["time_utc"],
        "hours": len(run),
        "mean_score": round(sum(scores) / len(scores), 1),
        "min_score": round(min(scores), 1),
        "max_score": round(max(scores), 1),
    }


def assess_night(latitude_deg: float, longitude_deg: float, *,
                 local_date: Optional[date] = None,
                 tz_offset_hours: float = 8.0,
                 when_unix: Optional[float] = None,
                 weather: Optional[Dict[str, Any]] = None,
                 fetcher: Optional[Callable[[float, float], Dict[str, Any]]] = None,
                 min_score: float = 50.0) -> Dict[str, Any]:
    """评估“今晚”是否能观测：暗夜窗口 + 逐小时云量评分。

    ``weather`` 可注入已抓取的 :func:`fetch_weather` 结果；否则现场抓取。
    天气不可用时 ``verdict="unknown"`` 并给出原因，绝不说“适合观测”。
    """
    t = float(when_unix) if when_unix is not None else time.time()
    ld = local_date or _local_date_from_unix(t, tz_offset_hours)
    win = night_window(ld, latitude_deg, longitude_deg)

    wx = weather if weather is not None else fetch_weather(
        latitude_deg, longitude_deg, fetcher=fetcher)
    if not wx.get("available"):
        return {
            "verdict": "unknown",
            "headline": "天气/云量数据不可用，无法判断今晚能否观测",
            "reason": wx.get("error", "天气数据不可用"),
            "weather_source": wx.get("source", ""),
            "offline": bool(wx.get("offline")),
            "local_date": ld.isoformat(),
            "night_window": win,
            "hours": [],
            "best_window": None,
        }

    rows = _hours_in_window(wx.get("hourly") or [], win["start_unix"],
                            win["end_unix"])
    if not rows:
        return {
            "verdict": "unknown",
            "headline": "天气预报未覆盖今晚的暗夜窗口",
            "reason": "预报小时序列与暗夜窗口不重叠",
            "weather_source": wx.get("source", ""),
            "local_date": ld.isoformat(),
            "night_window": win,
            "hours": [],
            "best_window": None,
        }

    scored: List[Dict[str, Any]] = []
    for r in rows:
        scored.append({**r, "observing": score_observing_hour(r)})

    scores = [r["observing"]["score"] for r in scored]
    peak = max(scores)
    mean = sum(scores) / len(scores)
    best = _best_run(scored, max(float(min_score), peak - 15.0))

    if peak >= 75:
        verdict = "good"
        headline = "今晚有较清晰的观测窗口"
    elif peak >= 55:
        verdict = "marginal"
        headline = "今晚能看，但云量/条件不稳定"
    else:
        verdict = "bad"
        headline = "今晚大概率不适合观测"

    return {
        "verdict": verdict,
        "headline": headline,
        "local_date": ld.isoformat(),
        "night_window": win,
        "weather_source": wx.get("source", ""),
        "weather_fetched_at_unix": wx.get("fetched_at_unix"),
        "peak_score": round(peak, 1),
        "mean_score": round(mean, 1),
        "best_window": best,
        "hours": scored,
    }


# ---------------------------------------------------------------------------
# 今晚怎么观测：天气 + 可见天体 + 可选卫星过境
# ---------------------------------------------------------------------------
def _iso_utc(unix_s: float) -> str:
    return datetime.fromtimestamp(float(unix_s), timezone.utc).strftime(
        "%Y-%m-%d %H:%M UTC")


def _alt_at(ra_deg: float, dec_deg: float, latitude_deg: float,
            longitude_deg: float, altitude_m: float, unix_s: float) -> float:
    from .sky_resolver import _jd_from_unix, _radec_to_altaz, make_station
    station = make_station(latitude_deg, longitude_deg, altitude_m)
    _az, alt = _radec_to_altaz(ra_deg, dec_deg, station, _jd_from_unix(unix_s))
    return float(alt)


def plan_observing_night(latitude_deg: float, longitude_deg: float, *,
                         altitude_m: float = 0.0,
                         local_date: Optional[date] = None,
                         tz_offset_hours: float = 8.0,
                         when_unix: Optional[float] = None,
                         weather: Optional[Dict[str, Any]] = None,
                         fetcher: Optional[Callable[[float, float], Dict[str, Any]]] = None,
                         mag_limit: float = 5.5,
                         min_alt_deg: float = 15.0,
                         max_targets: int = 12,
                         include_satellites: bool = False,
                         satellite_type: str = "all") -> Dict[str, Any]:
    """把天气、暗夜窗口、可见天体与（可选）卫星过境合成一份“今晚计划”。

    输出直接面向界面/agent：
    ``verdict``（good/marginal/bad/unknown）、``headline``、
    ``best_window``、``targets``（带建议观测时刻与高度趋势）、
    ``satellite_passes``、``notes``。
    """
    assess = assess_night(latitude_deg, longitude_deg,
                          local_date=local_date,
                          tz_offset_hours=tz_offset_hours,
                          when_unix=when_unix, weather=weather,
                          fetcher=fetcher)
    win = assess["night_window"]
    best = assess.get("best_window")

    # 天气未知时，仍给出暗夜窗口中点作为“如果晴”的参考时刻
    if best:
        observe_unix = 0.5 * (best["start_unix"] + best["end_unix"])
    else:
        observe_unix = 0.5 * (win["start_unix"] + win["end_unix"])

    notes: List[str] = []
    targets: List[Dict[str, Any]] = []
    try:
        from .sky_resolver import visible_objects
        vis = visible_objects(latitude_deg, longitude_deg, altitude_m,
                              when_unix=observe_unix,
                              mag_limit=mag_limit,
                              min_alt_deg=min_alt_deg,
                              max_count=max_targets,
                              include_dso=True)
        notes.extend(vis.get("notes") or [])
        for obj in vis.get("objects", []):
            if obj.get("kind") in ("sun",):
                continue
            rec = dict(obj)
            try:
                alt_now = _alt_at(rec["ra_deg"], rec["dec_deg"],
                                  latitude_deg, longitude_deg, altitude_m,
                                  observe_unix)
                alt_later = _alt_at(rec["ra_deg"], rec["dec_deg"],
                                    latitude_deg, longitude_deg, altitude_m,
                                    observe_unix + 900.0)
                rec["alt_deg_now"] = round(alt_now, 2)
                rec["alt_deg_15min"] = round(alt_later, 2)
                rec["trend"] = ("rising" if alt_later > alt_now + 0.5 else
                                "setting" if alt_later < alt_now - 0.5 else
                                "steady")
            except Exception as e:  # noqa: BLE001 - 趋势算不出就标 unknown
                logger.debug("天体现在/15 分钟后高度计算失败，趋势标 unknown: %s", e)
                rec["trend"] = "unknown"
            rec["suggested_time_unix"] = observe_unix
            rec["suggested_time_utc"] = _iso_utc(observe_unix)
            targets.append(rec)
    except Exception as e:  # noqa: BLE001 - 天体层失败不拖垮天气结论
        logger.debug("可见天体计算失败，结论不含天体清单: %s", e)
        notes.append(f"可见天体计算失败: {e}")

    passes: List[Dict[str, Any]] = []
    degraded: List[Dict[str, Any]] = []
    if include_satellites:
        try:
            from .orbit import predict_passes_report
            rep = predict_passes_report(
                float(latitude_deg), float(longitude_deg), float(altitude_m),
                hours=max(1.0, (win["end_unix"] - win["start_unix"]) / 3600.0),
                min_elevation=10.0, satellite_type=satellite_type,
                start_unix=win["start_unix"])
            passes = rep.get("passes", [])
            degraded = rep.get("degraded", [])
        except Exception as e:  # noqa: BLE001 - TLE 不可用要如实说明
            logger.debug("过境预测失败，按卫星不可用降级: %s", e)
            degraded = [{"reason": "satellite_unavailable", "detail": str(e)}]

    verdict = assess.get("verdict", "unknown")
    headline = assess.get("headline", "")
    if targets and verdict in ("good", "marginal"):
        top = targets[0]
        label = top.get("name_zh") or top.get("name")
        headline = f"{headline}；建议优先看 {label}（仰角 {top.get('alt_deg', 0):.0f}°）"

    return {
        "verdict": verdict,
        "headline": headline,
        "local_date": assess.get("local_date"),
        "night_window": win,
        "best_window": best,
        "weather_source": assess.get("weather_source", ""),
        "reason": assess.get("reason", ""),
        "offline": bool(assess.get("offline", False)),
        "peak_score": assess.get("peak_score"),
        "mean_score": assess.get("mean_score"),
        "observe_reference_unix": observe_unix,
        "observe_reference_utc": _iso_utc(observe_unix),
        "targets": targets,
        "satellite_passes": passes,
        "satellite_degraded": degraded,
        "notes": notes,
        "hours": assess.get("hours", []),
    }
