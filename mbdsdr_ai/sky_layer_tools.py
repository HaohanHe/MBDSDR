# SPDX-License-Identifier: MIT
"""
sky_tools.py — 天文/定位/指向层的 agent 工具注册
==================================================

把 :mod:`sky_resolver`、:mod:`sky_weather`、:mod:`gnss_orientation`、
:mod:`pointing_solver`、:mod:`time_baseline` 包装成统一的 tool call。
所有成功结果都同时给出 ``content``（JSON 文本）与 ``data``（同结构 dict），
上层界面可直接渲染，无需再解析字符串。

设计纪律：
- 不伪造数据：天气不可用、TLE 离线、GNSS 无星、时间源未校时都如实标注；
- 不写前端、不直接驱动云台；``pointing_solve`` 只生成指令，执行仍走
  ``gimbal_move`` 等既有写工具；
- 站点缺失优先读配置；仍缺失则明确要求参数，不内置任何默认城市坐标。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from .tool_registry import ToolResult

logger = logging.getLogger(__name__)

__all__ = ["register_sky_layer_tools"]


def _ok(payload: Dict[str, Any]) -> ToolResult:
    return ToolResult(success=True,
                      content=json.dumps(payload, ensure_ascii=False,
                                         indent=2, default=str),
                      data=payload)


def _fail(message: str, **data) -> ToolResult:
    text = message if message.startswith(("错误", "失败")) else f"错误：{message}"
    return ToolResult(success=False, content=text, data=dict(data))


def _station_args(args: Dict[str, Any],
                  agent_ref: Any = None) -> Tuple[float, float, float]:
    """从参数/配置解析站点，缺坐标时抛 ValueError（不回退内置城市）。"""
    lat = args.get("observer_lat", args.get("latitude_deg"))
    lon = args.get("observer_lon", args.get("longitude_deg"))
    alt = args.get("altitude_m", args.get("height_m", 0.0))
    if lat is not None and lon is not None:
        return float(lat), float(lon), float(alt or 0.0)

    # 配置兜底（~/.mbdsdr/config.json 的 ground_station_lat/lon）
    try:
        from .station import resolve_station, station_from_config
        fix = resolve_station(config=station_from_config())
        if fix.lat is not None and fix.lon is not None:
            return float(fix.lat), float(fix.lon), float(fix.alt_m or 0.0)
    except Exception as e:  # noqa: BLE001 - 配置读取失败按缺参处理
        # 兜底链第 1 环失败：继续看 agent 自身观测者；留痕便于解释「为什么缺坐标」。
        logger.debug("站点配置读取失败（转用 agent 观测者兜底）: %s", e)

    # agent 自身观测者兜底（用户此前用 astro_set_observer 设置过）
    try:
        obs = getattr(agent_ref, "observer", None)
        if obs is not None and (obs.latitude_deg or obs.longitude_deg):
            return (float(obs.latitude_deg), float(obs.longitude_deg),
                    float(getattr(obs, "height_m", 0.0) or 0.0))
    except Exception as e:  # noqa: BLE001
        logger.debug("agent 观测者坐标读取失败（按缺参处理）: %s", e)

    raise ValueError(
        "缺少观测者坐标：请传 observer_lat/observer_lon（可选 altitude_m），"
        "或先设置 ground_station_lat/ground_station_lon 配置；"
        "本工具不内置任何默认城市坐标")


_OBJECT_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string",
                 "description": "目标名：恒星 proper 名/中文星名/HIP 编号、"
                                "行星中文名、M/NGC 编号、sun/moon、或内置卫星名"},
        "ra_deg": {"type": "number", "description": "赤经（度，J2000）"},
        "dec_deg": {"type": "number", "description": "赤纬（度，J2000）"},
        "az_deg": {"type": "number", "description": "方位角（度，0=北，顺时针）"},
        "alt_deg": {"type": "number", "description": "仰角（度）"},
    },
}


def _split_tle_records(lines: Any) -> List[List[str]]:
    """把多星 TLE 文本拆成一条条（标题行 + 1 行 + 2 行）记录。

    只按 ``1 ``/``2 `` 行结构切分；标题行可有可无。拆不出 1/2 行的片段
    直接丢弃（由调用方计入 skipped），绝不用残缺 TLE 传播。
    """
    if isinstance(lines, str):
        seq = [ln.strip() for ln in lines.replace("\r", "\n").split("\n")]
    elif isinstance(lines, (list, tuple)):
        seq = [str(ln).strip() for ln in lines]
    else:
        return []
    records: List[List[str]] = []
    cur: List[str] = []
    for ln in seq:
        if not ln:
            continue
        if ln.startswith("1 "):
            if any(x.startswith("1 ") for x in cur) and any(
                    x.startswith("2 ") for x in cur):
                records.append(cur)
                cur = [ln]
            else:
                cur.append(ln)
        elif ln.startswith("2 "):
            cur.append(ln)
        else:
            if cur and any(x.startswith("2 ") for x in cur):
                records.append(cur)
                cur = [ln]
            else:
                cur.append(ln)
    if cur:
        records.append(cur)
    return [r for r in records
            if any(x.startswith("1 ") for x in r)
            and any(x.startswith("2 ") for x in r)]


def _pass_to_dict(p) -> Dict[str, Any]:
    rise = p.rise_time.utc_datetime()
    set_ = p.set_time.utc_datetime()
    peak = p.max_alt_time.utc_datetime()
    return {
        "satellite": p.sat_name or "TLE",
        "rise_unix": rise.timestamp(),
        "rise_utc": rise.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "set_unix": set_.timestamp(),
        "set_utc": set_.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "max_alt_unix": peak.timestamp(),
        "max_alt_utc": peak.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "max_alt_deg": round(float(p.max_alt), 3),
        "rise_az_deg": round(float(p.rise_az), 3),
        "set_az_deg": round(float(p.set_az), 3),
        "duration_s": round(float(p.duration), 3),
        "sunlit": p.sunlit,
    }


def register_sky_layer_tools(registry, agent_ref: Any = None) -> None:
    """把天文/定位/指向层全部工具注册进 ``registry``。幂等可重复调用。"""
    from . import gnss_orientation, pointing_solver, sky_resolver, sky_weather
    from .time_baseline import get_time_baseline

    # ------------------------------------------------------------------
    # 1. 当前可见天体
    # ------------------------------------------------------------------
    def _visible_objects(args: Dict[str, Any]) -> ToolResult:
        try:
            lat, lon, alt = _station_args(args, agent_ref)
            payload = sky_resolver.visible_objects(
                lat, lon, alt,
                when_unix=args.get("when_unix"),
                mag_limit=float(args.get("mag_limit", 5.5)),
                min_alt_deg=float(args.get("min_alt_deg", 10.0)),
                max_count=int(args.get("max_count", 60)),
                include_stars=bool(args.get("include_stars", True)),
                include_planets=bool(args.get("include_planets", True)),
                include_dso=bool(args.get("include_dso", True)),
                dso_mag_limit=float(args.get("dso_mag_limit", 8.0)))
            if bool(args.get("include_satellites", False)):
                sat = sky_resolver.visible_satellites_now(
                    lat, lon, alt, when_unix=args.get("when_unix"),
                    min_elevation_deg=float(args.get("sat_min_elevation_deg",
                                                     5.0)),
                    satellite_type=str(args.get("satellite_type", "all")))
                payload["satellites"] = sat.get("satellites", [])
                payload["satellite_degraded"] = sat.get("degraded", [])
            return _ok(payload)
        except ValueError as e:
            return _fail(str(e))
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"可见天体计算失败: {e}")

    registry.register(
        name="astro_visible_objects",
        description=(
            "当前时刻可见天体清单：恒星（HYG 全天星表按星等裁剪）、行星/月球/"
            "太阳、亮深空天体，按星等与仰角排序。前置条件：需要观测者经纬度"
            "（参数或配置）。能力边界：恒星只覆盖 V<=9.0；深空星等未知的条目不"
            "会声称可见；卫星需显式 include_satellites=true 且依赖本地 TLE 缓存，"
            "离线无缓存时如实降级。纯查询，无副作用。"),
        parameters={
            "type": "object",
            "properties": {
                "observer_lat": {"type": "number", "description": "纬度（度）"},
                "observer_lon": {"type": "number", "description": "经度（度）"},
                "altitude_m": {"type": "number", "description": "海拔（米）",
                               "default": 0},
                "when_unix": {"type": "number",
                              "description": "Unix 秒；缺省用当前时刻"},
                "mag_limit": {"type": "number", "description": "恒星极限星等",
                              "default": 5.5},
                "min_alt_deg": {"type": "number", "description": "最低仰角（度）",
                                "default": 10},
                "max_count": {"type": "integer", "description": "最多返回条数",
                              "default": 60},
                "include_stars": {"type": "boolean", "default": True},
                "include_planets": {"type": "boolean", "default": True},
                "include_dso": {"type": "boolean", "default": True},
                "dso_mag_limit": {"type": "number", "default": 8.0},
                "include_satellites": {"type": "boolean", "default": False},
                "sat_min_elevation_deg": {"type": "number", "default": 5.0},
                "satellite_type": {"type": "string",
                                   "description": "all/weather/amateur",
                                   "default": "all"},
            },
            "required": [],
        },
        handler=_visible_objects,
        category="astronomy",
    )

    # ------------------------------------------------------------------
    # 2. 指向反查
    # ------------------------------------------------------------------
    def _resolve_pointing(args: Dict[str, Any]) -> ToolResult:
        try:
            lat, lon, alt = _station_args(args, agent_ref)
            payload = sky_resolver.resolve_pointing(
                float(args["az_deg"]), float(args["alt_deg"]), lat, lon, alt,
                when_unix=args.get("when_unix"),
                tolerance_deg=float(args.get("tolerance_deg", 2.0)),
                mag_limit=float(args.get("mag_limit", 6.5)),
                include_dso=bool(args.get("include_dso", True)),
                include_planets=bool(args.get("include_planets", True)),
                include_satellites=bool(args.get("include_satellites", False)),
                max_matches=int(args.get("max_matches", 8)))
            return _ok(payload)
        except KeyError as e:
            return _fail(f"缺少参数 {e}")
        except ValueError as e:
            return _fail(str(e))
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"指向反查失败: {e}")

    registry.register(
        name="astro_resolve_pointing",
        description=(
            "给定地平指向（方位角/仰角），反查该方向上的恒星/行星/月球/太阳/"
            "深空天体，可选内置卫星。前置条件：需要观测者经纬度与指向角。"
            "输出 J2000 赤经赤纬、锥内匹配列表与 best。能力边界：卫星反查依赖"
            "TLE，离线无缓存时该部分诚实缺省；不声称“一定是某颗”，只给角距排序。"
            "纯查询，无副作用。"),
        parameters={
            "type": "object",
            "properties": {
                "az_deg": {"type": "number", "description": "方位角（度）"},
                "alt_deg": {"type": "number", "description": "仰角（度）"},
                "observer_lat": {"type": "number"},
                "observer_lon": {"type": "number"},
                "altitude_m": {"type": "number", "default": 0},
                "when_unix": {"type": "number"},
                "tolerance_deg": {"type": "number", "description": "搜索锥半径",
                                  "default": 2.0},
                "mag_limit": {"type": "number", "default": 6.5},
                "include_dso": {"type": "boolean", "default": True},
                "include_planets": {"type": "boolean", "default": True},
                "include_satellites": {"type": "boolean", "default": False},
                "max_matches": {"type": "integer", "default": 8},
            },
            "required": ["az_deg", "alt_deg"],
        },
        handler=_resolve_pointing,
        category="astronomy",
    )

    # ------------------------------------------------------------------
    # 3. 天体信息
    # ------------------------------------------------------------------
    def _object_info(args: Dict[str, Any]) -> ToolResult:
        name = str(args.get("name", "")).strip()
        if not name:
            return _fail("缺少 name：请给出恒星/行星/深空/卫星名")
        lat = args.get("observer_lat", args.get("latitude_deg"))
        lon = args.get("observer_lon", args.get("longitude_deg"))
        alt = args.get("altitude_m", args.get("height_m", 0.0))
        try:
            payload = sky_resolver.resolve_object(
                name,
                latitude_deg=(float(lat) if lat is not None else None),
                longitude_deg=(float(lon) if lon is not None else None),
                altitude_m=float(alt or 0.0),
                when_unix=args.get("when_unix"),
                include_satellites=bool(args.get("include_satellites", True)))
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"天体解析失败: {e}")
        if not payload.get("found"):
            return _fail(payload.get("error") or f"未找到 {name!r}", **payload)
        return _ok(payload)

    registry.register(
        name="astro_object_info",
        description=(
            "按名字解析任意天体：恒星/行星/月球/太阳/深空/内置卫星，返回坐标、"
            "星等、类型；给了观测者坐标时补充当前方位角/仰角/可见性。前置条件："
            "名字须为英文 proper 名、中文星名/行星名、M/NGC 编号或内置卫星名。"
            "能力边界：未收录的名字如实返回 found=false；卫星位置依赖 TLE，"
            "离线无缓存时只返回身份。纯查询，无副作用。"),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "天体名"},
                "observer_lat": {"type": "number"},
                "observer_lon": {"type": "number"},
                "latitude_deg": {"type": "number", "description": "observer_lat 的兼容别名"},
                "longitude_deg": {"type": "number", "description": "observer_lon 的兼容别名"},
                "altitude_m": {"type": "number", "default": 0},
                "height_m": {"type": "number", "description": "altitude_m 的兼容别名"},
                "when_unix": {"type": "number"},
                "include_satellites": {"type": "boolean", "default": True},
            },
            "required": ["name"],
        },
        handler=_object_info,
        category="astronomy",
    )

    # ------------------------------------------------------------------
    # 4. 今晚观测计划
    # ------------------------------------------------------------------
    def _night_plan(args: Dict[str, Any]) -> ToolResult:
        try:
            lat, lon, alt = _station_args(args, agent_ref)
            local_date = args.get("local_date")
            dt = None
            if local_date:
                from datetime import date
                dt = date.fromisoformat(str(local_date))
            payload = sky_weather.plan_observing_night(
                lat, lon, altitude_m=alt,
                local_date=dt,
                tz_offset_hours=float(args.get("tz_offset_hours", 8.0)),
                when_unix=args.get("when_unix"),
                mag_limit=float(args.get("mag_limit", 5.5)),
                min_alt_deg=float(args.get("min_alt_deg", 15.0)),
                max_targets=int(args.get("max_targets", 12)),
                include_satellites=bool(args.get("include_satellites", False)),
                satellite_type=str(args.get("satellite_type", "all")))
            return _ok(payload)
        except ValueError as e:
            return _fail(str(e))
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"今晚观测计划失败: {e}")

    registry.register(
        name="astro_night_plan",
        description=(
            "今晚能不能看、看什么、什么时候看：结合天文暮光、逐小时云量/降水/"
            "能见度评分与可见天体，给出 verdict（good/marginal/bad/unknown）、"
            "最佳观测窗口、推荐目标与高度趋势。前置条件：观测者经纬度；天气需"
            "联网或 30 分钟缓存。能力边界：天气不可用时 verdict=unknown 并说明"
            "原因，绝不说“适合观测”；卫星过境需显式开启且依赖 TLE。只读，无副作用。"),
        parameters={
            "type": "object",
            "properties": {
                "observer_lat": {"type": "number"},
                "observer_lon": {"type": "number"},
                "altitude_m": {"type": "number", "default": 0},
                "local_date": {"type": "string",
                               "description": "本地日期 YYYY-MM-DD；缺省用当前"},
                "tz_offset_hours": {"type": "number", "default": 8.0},
                "when_unix": {"type": "number"},
                "mag_limit": {"type": "number", "default": 5.5},
                "min_alt_deg": {"type": "number", "default": 15.0},
                "max_targets": {"type": "integer", "default": 12},
                "include_satellites": {"type": "boolean", "default": False},
                "satellite_type": {"type": "string", "default": "all"},
            },
            "required": [],
        },
        handler=_night_plan,
        category="astronomy",
    )

    # ------------------------------------------------------------------
    # 5. 天气/云量
    # ------------------------------------------------------------------
    def _weather(args: Dict[str, Any]) -> ToolResult:
        try:
            lat, lon, _alt = _station_args(args, agent_ref)
            wx = sky_weather.fetch_weather(
                lat, lon,
                timeout=float(args.get("timeout", 8.0)),
                force=bool(args.get("force", False)))
            if not wx.get("available"):
                return ToolResult(
                    success=False,
                    content=wx.get("error") or "天气数据不可用",
                    data={"weather": wx})
            scored = []
            for h in wx.get("hourly", []):
                scored.append({**h,
                               "observing": sky_weather.score_observing_hour(h)})
            wx = dict(wx)
            wx["scored_hourly"] = scored
            return _ok(wx)
        except ValueError as e:
            return _fail(str(e))
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"天气查询失败: {e}")

    registry.register(
        name="astro_weather",
        description=(
            "获取观测点未来小时级天气/云量（Open-Meteo），并给出每小时的观测"
            "适宜度 0-100 与扣分原因。前置条件：观测者经纬度；需要联网或本地"
            "30 分钟缓存。能力边界：遵守 MBDSDR_OFFLINE 禁网门，离线无缓存时"
            "返回 available=false，绝不编造云量。纯查询，无副作用。"),
        parameters={
            "type": "object",
            "properties": {
                "observer_lat": {"type": "number"},
                "observer_lon": {"type": "number"},
                "altitude_m": {"type": "number", "default": 0},
                "timeout": {"type": "number", "default": 8.0},
                "force": {"type": "boolean",
                          "description": "忽略 30 分钟缓存重新抓取",
                          "default": False},
            },
            "required": [],
        },
        handler=_weather,
        category="astronomy",
    )

    # ------------------------------------------------------------------
    # 6. 卫星过境窗口
    # ------------------------------------------------------------------
    def _sat_windows(args: Dict[str, Any]) -> ToolResult:
        try:
            lat, lon, alt = _station_args(args, agent_ref)
            tle_lines = args.get("tle_lines") or args.get("tle")
            if tle_lines:
                # 用户自带 TLE（业余卫星/新星）：直接走 sat_passes，不依赖内置表
                from .sat_passes import GroundStation as SatStation, predict_passes
                records = _split_tle_records(tle_lines)
                if not records:
                    return _fail("tle_lines 中找不到完整的 TLE 记录"
                                 "（需要 1 行与 2 行）")
                gs = SatStation(lat_deg=lat, lon_deg=lon, alt_m=alt)
                hours = float(args.get("hours", 24.0))
                min_alt = float(args.get("min_elevation_deg", 10.0))
                passes: List[Dict[str, Any]] = []
                degraded: List[Dict[str, Any]] = []
                for rec in records:
                    try:
                        plist = predict_passes(
                            rec, gs, start_unix=args.get("start_unix"),
                            hours=hours, min_alt=min_alt,
                            require_sunlit=bool(args.get("require_sunlit",
                                                          False)))
                        passes.extend(_pass_to_dict(p) for p in plist)
                    except Exception as e:  # noqa: BLE001 - 单条坏 TLE 不拖垮全部
                        # degraded 里如实记原因（对调用方可见），debug 留 TLE 头
                        logger.debug("TLE 过境预测失败，计入 degraded（%s）: %s",
                                     rec[:2], e)
                        degraded.append({"reason": "tle_predict_failed",
                                         "detail": str(e),
                                         "tle_head": rec[:2]})
                passes.sort(key=lambda p: p["rise_unix"])
                return _ok({
                    "n_passes": len(passes),
                    "passes": passes,
                    "degraded": degraded,
                    "source": "user_tle",
                    "tle_records": len(records),
                    "station": {"latitude_deg": lat, "longitude_deg": lon,
                                "altitude_m": alt},
                })
            from .orbit import predict_passes_report
            rep = predict_passes_report(
                lat, lon, alt,
                hours=float(args.get("hours", 24.0)),
                min_elevation=float(args.get("min_elevation_deg", 10.0)),
                satellite_type=str(args.get("satellite_type", "all")),
                nominal_freq_hz=args.get("nominal_freq_hz"),
                allow_stale=bool(args.get("allow_stale", True)),
                start_unix=args.get("start_unix"))
            return _ok(rep)
        except ValueError as e:
            return _fail(str(e))
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"卫星过境预测失败: {e}")

    registry.register(
        name="satellite_pass_windows",
        description=(
            "预测未来一段时间内业余/气象/所有内置卫星的过境与可见性窗口："
            "AOS/LOS、中天仰角、升起/落下方位、时长、受晒状态，并附 TLE 新鲜度"
            "与被跳过卫星的诚实清单。前置条件：观测者经纬度；内置 TLE 需联网或"
            "本地缓存，或通过 tle_lines 直接传任意卫星（含业余卫星）TLE。"
            "能力边界：TLE 过期/不可用时按策略降级并逐条说明，绝不编造轨道。"
            "纯查询，无副作用。"),
        parameters={
            "type": "object",
            "properties": {
                "observer_lat": {"type": "number"},
                "observer_lon": {"type": "number"},
                "latitude_deg": {"type": "number", "description": "observer_lat 的兼容别名"},
                "longitude_deg": {"type": "number", "description": "observer_lon 的兼容别名"},
                "altitude_m": {"type": "number", "default": 0},
                "height_m": {"type": "number", "description": "altitude_m 的兼容别名"},
                "hours": {"type": "number", "description": "预测时长（小时）",
                          "default": 24},
                "min_elevation_deg": {"type": "number", "default": 10},
                "satellite_type": {"type": "string",
                                   "description": "all/weather/amateur",
                                   "default": "all"},
                "nominal_freq_hz": {"type": "number"},
                "allow_stale": {"type": "boolean", "default": True},
                "start_unix": {"type": "number"},
                "require_sunlit": {"type": "boolean",
                                   "description": "只保留卫星受晒的过境",
                                   "default": False},
                "tle_lines": {
                    "type": "array", "items": {"type": "string"},
                    "description": "可选：用户自带 TLE 行（标题/1/2 行，可多颗）"},
                "tle": {
                    "type": ["string", "array"], "items": {"type": "string"},
                    "description": "tle_lines 的兼容别名：TLE 文本或行数组"},
            },
            "required": [],
        },
        handler=_sat_windows,
        category="orbit",
    )

    # ------------------------------------------------------------------
    # 7. GNSS 天空视图
    # ------------------------------------------------------------------
    def _gnss_view(args: Dict[str, Any]) -> ToolResult:
        lines = args.get("lines") or args.get("nmea") or args.get("gsv")
        if not lines:
            return _fail("缺少 NMEA 数据：请传 lines（字符串数组）或 nmea 文本")
        try:
            payload = gnss_orientation.gnss_sky_view(lines)
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"GNSS 解析失败: {e}")
        return _ok(payload)

    registry.register(
        name="gnss_sky_view",
        description=(
            "解析 GNSS 接收机的 GSV 语句，按星座（GPS/GLONASS/Galileo/北斗）"
            "汇总可见卫星的方位角/仰角/信噪比，得到天空视图。前置条件：输入为"
            "原始或裸 NMEA GSV 行。能力边界：只解析已给出的语句，不猜卫星；"
            "北斗 talker 兼容 GB/BD。纯解析，无副作用。"),
        parameters={
            "type": "object",
            "properties": {
                "lines": {"type": "array", "items": {"type": "string"},
                          "description": "NMEA 语句数组"},
                "nmea": {"type": "string", "description": "多行 NMEA 文本"},
                "gsv": {"type": "array", "items": {"type": "string"},
                        "description": "lines 的兼容别名：GSV 语句数组"},
            },
            "required": [],
        },
        handler=_gnss_view,
        category="positioning",
    )

    # ------------------------------------------------------------------
    # 8. 由 GNSS/参考星反推朝向
    # ------------------------------------------------------------------
    def _gnss_heading(args: Dict[str, Any]) -> ToolResult:
        matches = args.get("matches")
        if not isinstance(matches, list) or not matches:
            return _fail("缺少 matches：需要至少一条 {gnss_az_deg, device_az_deg}"
                         " 配对记录")
        try:
            payload = gnss_orientation.estimate_heading_from_matches(matches)
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"航向估计失败: {e}")
        if not payload.get("ok"):
            return _fail(payload.get("error") or "航向估计失败", **payload)
        return _ok(payload)

    registry.register(
        name="gnss_estimate_heading",
        description=(
            "用 GNSS 卫星真实方位与设备测得方位的配对，加权圆均值估计设备航向"
            "（相对地理北）。前置条件：每条记录至少含 gnss_az_deg 与 "
            "device_az_deg，推荐再给仰角与 SNR。能力边界：只求 yaw，不求 roll；"
            "配对必须指向同一颗卫星；结果附圆标准差与残差。纯计算，无副作用。"),
        parameters={
            "type": "object",
            "properties": {
                "matches": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "配对数组，如 "
                                   "[{\"gnss_az_deg\":135,\"device_az_deg\":105,"
                                   "\"gnss_el_deg\":40,\"snr_db\":32}]",
                },
            },
            "required": ["matches"],
        },
        handler=_gnss_heading,
        category="positioning",
    )

    def _orientation(args: Dict[str, Any]) -> ToolResult:
        refs = args.get("references")
        if not isinstance(refs, list) or not refs:
            return _fail("缺少 references：需要至少一组真实/设备 az/el 参考")
        try:
            payload = gnss_orientation.orientation_from_reference(
                refs, args.get("measured"))
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"姿态解算失败: {e}")
        if not payload.get("ok"):
            return _fail(payload.get("error") or "姿态解算失败", **payload)
        return _ok(payload)

    registry.register(
        name="orientation_from_reference",
        description=(
            "由已知星/卫星的真实方位仰角与设备测得方位仰角，反推设备姿态："
            "1 对参考给 yaw/pitch，≥2 对用 Kabsch/SVD 给 yaw/pitch/roll 与残差。"
            "前置条件：每条参考同时含真实与设备 az/el；参考点不要都挤在天顶。"
            "能力边界：roll 需要至少两颗不共线参考；假设设备系与地理系只差刚体"
            "旋转。纯计算，无副作用。"),
        parameters={
            "type": "object",
            "properties": {
                "references": {
                    "type": "array", "items": {"type": "object"},
                    "description": "参考数组；每项含 true_az_deg/true_el_deg/"
                                   "device_az_deg/device_el_deg（也可用 gnss_* 键）",
                },
                "measured": {
                    "type": "array", "items": {"type": "object"},
                    "description": "可选：与 references 一一对应的设备测量数组",
                },
            },
            "required": ["references"],
        },
        handler=_orientation,
        category="positioning",
    )

    def _gnss_orientation_chain(args: Dict[str, Any]) -> ToolResult:
        view = args.get("sky_view")
        if not isinstance(view, dict):
            lines = args.get("lines") or args.get("nmea") or args.get("gsv")
            if not lines:
                return _fail("缺少 sky_view 或 lines：需要 GNSS 天空视图/GSV 数据")
            try:
                view = gnss_orientation.gnss_sky_view(lines)
            except Exception as e:  # noqa: BLE001
                logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"GNSS 天空视图解析失败: {e}")
        measured = args.get("measured")
        if not isinstance(measured, list) or not measured:
            return _fail("缺少 measured：需要设备自身测得的卫星 az/el 列表")
        try:
            payload = gnss_orientation.orientation_from_gnss_view(view, measured)
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"GNSS 朝向推导失败: {e}")
        if not payload.get("ok"):
            return _fail(payload.get("error") or "GNSS 朝向推导失败", **payload)
        payload["sky_view_total"] = view.get("total", 0)
        return _ok(payload)

    registry.register(
        name="gnss_orientation_chain",
        description=(
            "GNSS 朝向推导链：把 GSV 天空视图（卫星真实方位/仰角）与设备自身"
            "测得的同一批卫星方位/仰角按 id 配对，反推设备 yaw/pitch/roll。"
            "前置条件：给 sky_view 或 lines，以及 measured（每项含 id 与设备 "
            "az/el）；≥2 颗非共线卫星才能求 roll。能力边界：配不上的测量计入 "
            "unmatched，不硬凑；GSV 方位是接收机坐标系，设备测量须与同一颗卫星"
            "对应。纯计算，无副作用。"),
        parameters={
            "type": "object",
            "properties": {
                "sky_view": {"type": "object",
                             "description": "gnss_sky_view 的输出"},
                "lines": {"type": "array", "items": {"type": "string"},
                          "description": "或直接给 NMEA GSV 行"},
                "nmea": {"type": "string"},
                "gsv": {"type": "array", "items": {"type": "string"},
                        "description": "lines 的兼容别名：GSV 语句数组"},
                "measured": {
                    "type": "array", "items": {"type": "object"},
                    "description": "设备测量；每项含 id（或 name）与 az_deg/"
                                   "alt_deg（也接受 device_az_deg 等）",
                },
            },
            "required": ["measured"],
        },
        handler=_gnss_orientation_chain,
        category="positioning",
    )

    # ------------------------------------------------------------------
    # 9. 指向解算
    # ------------------------------------------------------------------
    def _pointing_solve(args: Dict[str, Any]) -> ToolResult:
        target = args.get("target")
        if target is None:
            return _fail("缺少 target：需要 name / ra_deg+dec_deg / az_deg+alt_deg")
        try:
            lat, lon, alt = _station_args(args, agent_ref)
            payload = pointing_solver.solve_pointing(
                target,
                observer={"latitude_deg": lat, "longitude_deg": lon,
                          "altitude_m": alt},
                when_unix=args.get("when_unix"),
                mount=str(args.get("mount", "altaz")),
                limits=args.get("limits"),
                current_az_deg=args.get("current_az_deg"),
                current_alt_deg=args.get("current_alt_deg"),
                pwm_min_us=float(args.get("pwm_min_us", 500.0)),
                pwm_max_us=float(args.get("pwm_max_us", 2500.0)))
            return _ok(payload)
        except ValueError as e:
            return _fail(str(e))
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"指向解算失败: {e}")

    registry.register(
        name="pointing_solve",
        description=(
            "把目标（名字/赤经赤纬/方位高度）解算成云台指向指令：当前 az/el、"
            "折射/大气质量、时角/视差角、角速度、机械限位可达性、rotctld 文本行"
            "与舵机脉宽。前置条件：观测者经纬度；目标至少给一种坐标或名字。"
            "能力边界：只生成指令，不驱动硬件；执行请调用 gimbal_move 等写工具；"
            "超出限位时 reachable=false 并说明原因。纯计算，无副作用。"),
        parameters={
            "type": "object",
            "properties": {
                "target": _OBJECT_SCHEMA,
                "observer_lat": {"type": "number"},
                "observer_lon": {"type": "number"},
                "altitude_m": {"type": "number", "default": 0},
                "when_unix": {"type": "number"},
                "mount": {"type": "string",
                          "description": "altaz/equatorial/dome",
                          "default": "altaz"},
                "limits": {"type": "object",
                           "description": "覆盖限位：alt_min_deg/alt_max_deg/"
                                          "az_min_deg/az_max_deg"},
                "current_az_deg": {"type": "number"},
                "current_alt_deg": {"type": "number"},
                "pwm_min_us": {"type": "number", "default": 500.0},
                "pwm_max_us": {"type": "number", "default": 2500.0},
            },
            "required": ["target"],
        },
        handler=_pointing_solve,
        category="pointing",
    )

    # ------------------------------------------------------------------
    # 10. 时间基准
    # ------------------------------------------------------------------
    def _time_sync(args: Dict[str, Any]) -> ToolResult:
        baseline = get_time_baseline()
        mode = str(args.get("mode", "ntp")).lower()
        try:
            if mode == "gnss":
                if args.get("utc_unix") is None:
                    return _fail("GNSS 校时需要 utc_unix（接收机给出的 UTC 秒）")
                payload = baseline.sync_gnss(
                    float(args["utc_unix"]),
                    local_unix=args.get("local_unix"),
                    uncertainty_s=args.get("uncertainty_s"))
            else:
                payload = baseline.sync_ntp(
                    server=str(args.get("server", "ntp.aliyun.com")),
                    timeout=float(args.get("timeout", 3.0)))
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"校时失败: {e}")
        if not payload.get("ok"):
            return ToolResult(success=False,
                              content=payload.get("error") or "校时失败",
                              data=payload)
        return _ok(payload)

    registry.register(
        name="time_baseline_sync",
        description=(
            "校一次真实 UTC 时间基准：mode=ntp 查询 NTP 服务器，mode=gnss 用"
            "接收机给出的 UTC 秒。成功后更新全局时间基准的 offset/不确定度/来源。"
            "前置条件：NTP 需联网，GNSS 需 utc_unix；遵守 MBDSDR_OFFLINE 禁网门。"
            "能力边界：失败不改变现有基准并如实返回原因。副作用：更新进程内时间"
            "基准（不修改系统时钟）。"),
        parameters={
            "type": "object",
            "properties": {
                "mode": {"type": "string", "description": "ntp/gnss",
                         "default": "ntp"},
                "server": {"type": "string", "default": "ntp.aliyun.com"},
                "timeout": {"type": "number", "default": 3.0},
                "utc_unix": {"type": "number",
                             "description": "GNSS 给出的 UTC Unix 秒"},
                "local_unix": {"type": "number",
                               "description": "可选的本地同时刻读数（用于算偏差）"},
                "uncertainty_s": {"type": "number"},
            },
            "required": [],
        },
        handler=_time_sync,
        category="time",
    )

    def _time_status(args: Dict[str, Any]) -> ToolResult:
        try:
            return _ok(get_time_baseline().status())
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"时间基准状态读取失败: {e}")

    registry.register(
        name="time_baseline_status",
        description=(
            "读取当前真实 UTC 时间基准状态：offset、不确定度、来源（system/ntp/"
            "gnss）、最近校时、漂移率、后台线程是否运行、最近校时历史。纯查询，"
            "无副作用。能力边界：offset 只作用于本进程的校正时间，不修改系统时钟。"),
        parameters={"type": "object", "properties": {}, "required": []},
        handler=_time_status,
        category="time",
    )

    def _time_start(args: Dict[str, Any]) -> ToolResult:
        try:
            payload = get_time_baseline().start(
                interval_s=float(args.get("interval_s", 300.0)),
                server=str(args.get("server", "ntp.aliyun.com")),
                timeout=float(args.get("timeout", 3.0)))
            return _ok(payload)
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"启动后台校时失败: {e}")

    registry.register(
        name="time_baseline_start",
        description=(
            "启动后台 NTP 持续校时线程（默认每 300 秒一次），让时间基准不断收敛。"
            "前置条件：需联网；幂等，已在运行则只更新间隔。能力边界：遵守 "
            "MBDSDR_OFFLINE；单次失败不退出线程。副作用：启动一个 daemon 线程，"
            "可用 time_baseline_stop 停止。"),
        parameters={
            "type": "object",
            "properties": {
                "interval_s": {"type": "number", "default": 300.0},
                "server": {"type": "string", "default": "ntp.aliyun.com"},
                "timeout": {"type": "number", "default": 3.0},
            },
            "required": [],
        },
        handler=_time_start,
        category="time",
    )

    def _time_stop(args: Dict[str, Any]) -> ToolResult:
        try:
            return _ok(get_time_baseline().stop(
                timeout=float(args.get("timeout", 2.0))))
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"停止后台校时失败: {e}")

    registry.register(
        name="time_baseline_stop",
        description=(
            "停止后台 NTP 持续校时线程；已校得的 offset 保留。纯控制，无破坏性"
            "副作用。能力边界：不修改系统时钟，也不清空历史。"),
        parameters={
            "type": "object",
            "properties": {
                "timeout": {"type": "number", "default": 2.0},
            },
            "required": [],
        },
        handler=_time_stop,
        category="time",
    )

    def _time_now(args: Dict[str, Any]) -> ToolResult:
        try:
            baseline = get_time_baseline()
            import time as _time
            sys_now = _time.time()
            corrected = baseline.now_unix()
            return _ok({
                "system_now_unix": sys_now,
                "corrected_now_unix": corrected,
                "correction_s": corrected - sys_now,
                "corrected_now_utc": baseline.now_utc().strftime(
                    "%Y-%m-%d %H:%M:%S UTC"),
                "status": baseline.status(),
            })
        except Exception as e:  # noqa: BLE001
            logger.debug("天空层工具失败（已返回结构化错误信封）: %s", e)
            return _fail(f"读取校正时间失败: {e}")

    registry.register(
        name="time_baseline_now",
        description=(
            "返回校正后的真实 UTC 时刻、系统墙钟时刻与两者差值，便于界面显示"
            "“当前校时偏差”。纯查询，无副作用。能力边界：未校时差值为 0；"
            "仿真时标仍由 TimeEngine 管理，本工具不覆盖它。"),
        parameters={"type": "object", "properties": {}, "required": []},
        handler=_time_now,
        category="time",
    )
