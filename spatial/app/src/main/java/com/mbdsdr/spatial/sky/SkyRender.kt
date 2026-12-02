package com.mbdsdr.spatial.sky

import com.mbdsdr.spatial.data.Dso
import com.mbdsdr.spatial.data.Star
import kotlin.math.min

/** 一颗星在屏幕上的落点与点半径；直接携带原始对象，避免筛选后下标错配。 */
data class StarDot(
    val x: Float,
    val y: Float,
    val radiusPx: Float,
    val star: Star,
)

/** DSO 在屏幕上的落点；符号只表示目录类型，不表示真实形态或表面亮度。 */
data class DsoDot(
    val x: Float,
    val y: Float,
    val radiusPx: Float,
    val name: String,
    val dsoType: String?,
    val symbol: String,
)

/** 六类目录类型的固定符号；未知类型用问号，不冒充已知类型。 */
enum class DsoSymbol(val symbol: String) {
    GALAXY("◇"),
    NEBULA("≈"),
    CLUSTER("✧"),
    SUPERNOVA_REMNANT("✦"),
    CLUSTER_NEBULA("◉"),
    DOUBLE_STAR("⋈"),
    UNKNOWN("?"),
    ;

    companion object {
        fun forType(type: String?): DsoSymbol = entries.firstOrNull {
            it.name.equals(type, ignoreCase = true)
        } ?: UNKNOWN
    }
}

/**
 * 把可见 DSO 规划成屏幕符号（纯函数，不依赖 Android）。
 *
 * 与恒星共用 [SkyProjection]；只接受 ``visible=true`` 且几何坐标有效的条目。
 * 符号半径固定，不按星等或角径伪造亮度/形态；输入顺序保持不变。
 */
object SkyRender {
    fun planDsos(
        dsos: List<Dso>,
        widthPx: Int,
        heightPx: Int,
        paddingPx: Float = 24f,
    ): List<DsoDot> {
        if (dsos.isEmpty() || widthPx <= 0 || heightPx <= 0) return emptyList()
        val radius = min(widthPx, heightPx) / 2f - paddingPx
        if (!radius.isFinite() || radius <= 0f) return emptyList()

        val centerX = widthPx / 2f
        val centerY = heightPx / 2f
        val markers = ArrayList<DsoDot>(dsos.size)
        for (dso in dsos) {
            if (dso.visible != true) continue
            val projected = SkyProjection.project(dso.altDeg, dso.azDeg) ?: continue
            val x = centerX + projected.first * radius
            val y = centerY + projected.second * radius
            if (!x.isFinite() || !y.isFinite()) continue
            markers.add(DsoDot(
                x = x,
                y = y,
                radiusPx = 9f,
                name = dso.displayName,
                dsoType = dso.dsoType,
                symbol = DsoSymbol.forType(dso.dsoType).symbol,
            ))
        }
        return markers
    }

    /** @return 与输入顺序一致的点表；空输入返回空表。 */
    fun plan(
        stars: List<Star>,
        widthPx: Int,
        heightPx: Int,
        paddingPx: Float = 24f,
    ): List<StarDot> {
        if (stars.isEmpty()) return emptyList()
        if (widthPx <= 0 || heightPx <= 0) return emptyList()

        val radius = min(widthPx, heightPx) / 2f - paddingPx
        if (!radius.isFinite() || radius <= 0f) return emptyList()

        val centerX = widthPx / 2f
        val centerY = heightPx / 2f
        val dots = ArrayList<StarDot>(stars.size)
        for (star in stars) {
            val mag = star.mag
            if (mag != null && !mag.isFinite()) continue
            val projected = SkyProjection.project(star.altDeg, star.azDeg) ?: continue
            val x = centerX + projected.first * radius
            val y = centerY + projected.second * radius
            if (!x.isFinite() || !y.isFinite()) continue
            dots.add(StarDot(
                x = x,
                y = y,
                radiusPx = radiusFor(mag),
                star = star,
            ))
        }
        return dots
    }

    /**
     * 第一人称（gnomonic）拾取：与 `SkyCanvas.drawFirstPersonScene` 使用同一套
     * [HorizonProjection] 和同一像素映射，保证「看到的位置」就是「点中的位置」。
     * 只收地平线以上、当前视场内的星；空输入/非法视场返回空表，不做兜底猜测。
     */
    fun planFirstPerson(
        stars: List<Star>,
        widthPx: Int,
        heightPx: Int,
        centerAzDeg: Double,
        centerAltDeg: Double,
        fovDeg: Double,
    ): List<StarDot> {
        if (stars.isEmpty() || widthPx <= 0 || heightPx <= 0) return emptyList()
        if (!fovDeg.isFinite() || fovDeg <= 0.0) return emptyList()
        if (!centerAzDeg.isFinite() || !centerAltDeg.isFinite()) return emptyList()

        val w = widthPx.toFloat()
        val h = heightPx.toFloat()
        val dots = ArrayList<StarDot>(stars.size)
        for (star in stars) {
            val alt = star.altDeg ?: continue
            val az = star.azDeg ?: continue
            if (!alt.isFinite() || !az.isFinite() || alt < 0.0) continue
            val p = HorizonProjection.project(alt, az, centerAzDeg, centerAltDeg, fovDeg)
                ?: continue
            val x = ((p.first * 0.5 + 0.5) * w).toFloat()
            val y = ((0.5 - p.second * 0.5) * h).toFloat()
            if (!x.isFinite() || !y.isFinite()) continue
            val mag = star.mag ?: 6.0
            val radius = (0.9 + (6.5 - mag) * 0.5).coerceIn(0.6, 4.2).toFloat()
            dots.add(StarDot(x = x, y = y, radiusPx = radius, star = star))
        }
        return dots
    }

    /** 星等越亮（数值越小）点越大；缺失星等按最小半径。 */
    private fun radiusFor(mag: Double?): Float {
        if (mag == null) return 1.5f
        return (1.5 + (6.0 - mag) * 0.5).coerceIn(1.5, 7.0).toFloat()
    }
}
