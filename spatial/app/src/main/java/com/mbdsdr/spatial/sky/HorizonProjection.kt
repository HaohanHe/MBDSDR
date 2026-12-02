package com.mbdsdr.spatial.sky

import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.tan

/**
 * 第一人称地平视角（gnomonic 切平面投影）：观者站在星空之下，
 * 视线中心 (centerAz, centerAlt)，水平视场 fovDeg。
 * 屏幕 x 向右、y 向上为正（调用方翻转到 Compose 坐标）。
 * 背后/视场外的点返回 null，不画假线。
 */
object HorizonProjection {
    /**
     * 切平面坐标：x 右、y 上，均在 [-1, 1] 内表示可视范围；z 为视线前向分量。
     * 只做数学，不做屏幕像素映射。
     */
    data class Located(
        val x: Double,
        val y: Double,
        val inView: Boolean,
        val edgeHint: String,
    )

    fun project(
        altDeg: Double, azDeg: Double,
        centerAzDeg: Double, centerAltDeg: Double, fovDeg: Double,
    ): Pair<Double, Double>? {
        val raw = projectRaw(altDeg, azDeg, centerAzDeg, centerAltDeg, fovDeg) ?: return null
        if (raw.first < -1.35 || raw.first > 1.35 || raw.second < -1.35 || raw.second > 1.35) {
            return null
        }
        return raw.first to raw.second
    }

    /**
     * 不做 [-1.35, 1.35] 截断的投影：视野外的目标也能拿到方向，用于贴边指引。
     * 背后（前向分量 ≤0.02）返回 null，避免把身后目标画到前方。
     */
    fun projectRaw(
        altDeg: Double, azDeg: Double,
        centerAzDeg: Double, centerAltDeg: Double, fovDeg: Double,
    ): Pair<Double, Double>? {
        val a = Math.toRadians(altDeg); val z = Math.toRadians(azDeg)
        val ca = Math.toRadians(centerAltDeg); val cz = Math.toRadians(centerAzDeg)
        // 目标方向（东, 北, 上）
        val e = cos(a) * sin(z); val n = cos(a) * cos(z); val u = sin(a)
        // 视线中心方向
        val e0 = cos(ca) * sin(cz); val n0 = cos(ca) * cos(cz); val u0 = sin(ca)
        // 右 = 东×上 的切向：right = (cos cz, -sin cz, 0)
        val rx = cos(cz); val ry = -sin(cz); val rz = 0.0
        // up = right × forward（右手系），写反会把天地颠倒
        val ux = ry * u0 - rz * n0
        val uy = rz * e0 - rx * u0
        val uz = rx * n0 - ry * e0
        val zf = e * e0 + n * n0 + u * u0
        if (zf <= 0.02) return null
        val xf = e * rx + n * ry + u * rz
        val yf = e * ux + n * uy + u * uz
        val k = 1.0 / tan(Math.toRadians(fovDeg) / 2.0)
        return (xf / zf) * k to (yf / zf) * k
    }

    /**
     * 目标在视野内/外的位置与贴边提示。
     *
     * [edgeHint] 在视野内为空串；视野外返回「左/右/上/下」中最突出的方向，
     * 用于信息卡离开视野时给用户「往哪转」的指引。
     */
    fun locate(
        altDeg: Double, azDeg: Double,
        centerAzDeg: Double, centerAltDeg: Double, fovDeg: Double,
    ): Located? {
        val raw = projectRaw(altDeg, azDeg, centerAzDeg, centerAltDeg, fovDeg) ?: return null
        val x = raw.first
        val y = raw.second
        val inView = x >= -1.0 && x <= 1.0 && y >= -1.0 && y <= 1.0
        val hint = when {
            inView -> ""
            Math.abs(x) >= Math.abs(y) -> if (x >= 0) "右侧" else "左侧"
            y >= 0 -> "上方"
            else -> "下方"
        }
        return Located(x = x, y = y, inView = inView, edgeHint = hint)
    }
}