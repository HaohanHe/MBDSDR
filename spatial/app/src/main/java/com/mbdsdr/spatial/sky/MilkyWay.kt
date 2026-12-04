package com.mbdsdr.spatial.sky

import android.content.Context
import com.google.gson.JsonElement
import com.google.gson.JsonParser

/** 来自授权 Mellinger 全景的轻量 J2000 银河点。强度只是显示权重，不是实测亮度。 */
data class MilkyWayPoint(
    val raDeg: Double,
    val decDeg: Double,
    val intensity: Double,
)

/** 已转到当前站址/时刻地平系的银河点。 */
data class MilkyWaySkyPoint(
    val altDeg: Double,
    val azDeg: Double,
    val intensity: Double,
)

data class MilkyWayState(
    val points: List<MilkyWayPoint> = emptyList(),
    val error: String = "",
) {
    val available: Boolean get() = points.isNotEmpty() && error.isEmpty()
}

/** 纯 Kotlin/Gson 解析，供 JVM 反证测试；不依赖 Android Context。 */
object MilkyWayParser {
    private const val SCHEMA = "mbdsdr.mobile_milkyway_points.v1"
    private const val MAX_POINTS = 10_000

    fun parse(text: String): MilkyWayState {
        if (text.isBlank()) return MilkyWayState(error = "银河点云为空")
        val root: JsonElement = try {
            JsonParser.parseString(text)
        } catch (error: RuntimeException) {
            return MilkyWayState(error = "银河点云 JSON 无效：${error.message}")
        }
        if (!root.isJsonObject) return MilkyWayState(error = "银河点云顶层必须是对象")
        val obj = root.asJsonObject
        val meta = obj.get("meta")
        if (meta == null || !meta.isJsonObject ||
            meta.asJsonObject.get("schema")
                ?.takeIf { it.isJsonPrimitive }?.asString != SCHEMA
        ) {
            return MilkyWayState(error = "银河点云 schema 不受支持")
        }
        val rawPoints = obj.get("points")
        if (rawPoints == null || !rawPoints.isJsonArray) {
            return MilkyWayState(error = "银河点云 points 必须是数组")
        }
        val array = rawPoints.asJsonArray
        if (array.isEmpty || array.size() > MAX_POINTS) {
            return MilkyWayState(error = "银河点云点数必须在 1..$MAX_POINTS")
        }
        val points = ArrayList<MilkyWayPoint>(array.size())
        for (raw in array) {
            if (!raw.isJsonArray || raw.asJsonArray.size() != 3) {
                return MilkyWayState(error = "银河点云点必须包含 ra/dec/intensity")
            }
            val values = raw.asJsonArray
            val ra = values[0].asDoubleOrNull()
                ?: return MilkyWayState(error = "银河点云 RA 不是有限数值")
            val dec = values[1].asDoubleOrNull()
                ?: return MilkyWayState(error = "银河点云赤纬不是有限数值")
            val intensity = values[2].asDoubleOrNull()
                ?: return MilkyWayState(error = "银河点云强度不是有限数值")
            if (!ra.isFinite() || !dec.isFinite() || !intensity.isFinite()) {
                return MilkyWayState(error = "银河点云含非有限数值")
            }
            if (ra < 0.0 || ra >= 360.0 || dec < -90.0 || dec > 90.0 ||
                intensity < 0.0 || intensity > 1.0
            ) {
                return MilkyWayState(error = "银河点云坐标或强度越界")
            }
            points.add(MilkyWayPoint(ra, dec, intensity))
        }
        return MilkyWayState(points = points)
    }

    private fun JsonElement.asDoubleOrNull(): Double? = try {
        if (isJsonPrimitive && asJsonPrimitive.isNumber) asDouble else null
    } catch (_: RuntimeException) {
        null
    }
}

/** 资产只加载一次；缺坏资产只降级银河，不阻断 HYG 星点。 */
object MilkyWayAsset {
    const val ASSET_PATH = "sky/milkyway.json"
    const val ATTRIBUTION = "银河：Axel Mellinger 全天光学全景的确定性点云派生"

    private var loaded = false
    private var state = MilkyWayState()
    private var cacheKey = Long.MIN_VALUE
    private var cacheLat = Double.NaN
    private var cacheLon = Double.NaN
    private var cache: List<MilkyWaySkyPoint> = emptyList()

    fun load(context: Context): MilkyWayState {
        if (loaded) return state
        loaded = true
        state = try {
            val text = context.assets.open(ASSET_PATH).bufferedReader().use { it.readText() }
            MilkyWayParser.parse(text)
        } catch (error: Exception) {
            MilkyWayState(error = "银河点云读取失败：${error.message}")
        }
        return state
    }

    /** 与 BaseSky 共用 J2000 时角链；每分钟桶缓存，剔除地平线下点。 */
    fun skyFor(unixSec: Long, latDeg: Double, lonDeg: Double): List<MilkyWaySkyPoint> {
        if (!state.available) return emptyList()
        val bucket = unixSec / 60
        if (bucket == cacheKey && latDeg == cacheLat && lonDeg == cacheLon) return cache
        val out = ArrayList(projectMilkyWay(state.points, unixSec, latDeg, lonDeg))
        cacheKey = bucket; cacheLat = latDeg; cacheLon = lonDeg; cache = out
        return out
    }
}

/** 纯投影入口，供 JVM 验证地平过滤与强度一一对应。 */
fun projectMilkyWay(
    points: List<MilkyWayPoint>,
    unixSec: Long,
    latDeg: Double,
    lonDeg: Double,
): List<MilkyWaySkyPoint> = points.mapNotNull { point ->
    val (alt, az) = BaseSky.altAz(point.raDeg, point.decDeg, latDeg, lonDeg, unixSec)
    if (alt < 0.0) null else MilkyWaySkyPoint(alt, az, point.intensity)
}

/** 光学银河显示策略：民用昏影到日出线性显现，白昼归零；不是能见度预报。 */
fun milkywayVisibilityFactor(sunAltitudeDeg: Double): Float {
    if (!sunAltitudeDeg.isFinite()) return 0f
    return ((0.0 - sunAltitudeDeg) / 6.0).coerceIn(0.0, 1.0).toFloat()
}

/** 沉浸贴图变体只在这里定义，避免图层开关与资产文件名漂移。 */
object SkyTextureVariant {
    fun name(lines: Boolean, labels: Boolean, milkyway: Boolean): String {
        val base = when {
            lines && labels -> "stars_both"
            lines -> "stars_lines"
            labels -> "stars_labels"
            else -> "stars"
        }
        return "$base${if (milkyway) "_milkyway" else ""}.png"
    }
}
