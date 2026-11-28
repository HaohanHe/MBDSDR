package com.mbdsdr.spatial.sky

import com.mbdsdr.spatial.data.Star
import kotlin.math.hypot

/** 点星结果：命中的星与点击点之间的距离（像素）。 */
data class PickedStar(val star: Star, val distancePx: Float)

/**
 * 点选最近的星。
 *
 * 每个 [StarDot] 直接携带其原始 [Star]；规划跳过无效对象后仍保持身份不变。
 * 距离超过 [maxDistancePx]、空表、NaN 或负坐标一律返回 null，不做兜底猜测。
 */
object Selection {
    fun pick(
        dots: List<StarDot>,
        x: Float,
        y: Float,
        maxDistancePx: Float = 32f,
    ): PickedStar? {
        if (dots.isEmpty()) return null
        if (!x.isFinite() || !y.isFinite()) return null
        if (x < 0f || y < 0f) return null
        if (!maxDistancePx.isFinite() || maxDistancePx < 0f) return null

        var bestDot: StarDot? = null
        var bestDistance = Float.MAX_VALUE
        for (dot in dots) {
            val distance = hypot(dot.x - x, dot.y - y)
            if (!distance.isFinite()) continue
            if (distance < bestDistance) {
                bestDistance = distance
                bestDot = dot
            }
        }
        val picked = bestDot ?: return null
        if (bestDistance > maxDistancePx) return null
        return PickedStar(star = picked.star, distancePx = bestDistance)
    }
}
