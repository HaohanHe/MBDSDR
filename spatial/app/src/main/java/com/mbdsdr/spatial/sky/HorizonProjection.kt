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
    fun project(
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
        // up = forward × right
        // up = right × forward（右手系），写反会把天地颠倒
        val ux = ry * u0 - rz * n0
        val uy = rz * e0 - rx * u0
        val uz = rx * n0 - ry * e0
        val zf = e * e0 + n * n0 + u * u0
        if (zf <= 0.02) return null
        val xf = e * rx + n * ry + u * rz
        val yf = e * ux + n * uy + u * uz
        val k = 1.0 / tan(Math.toRadians(fovDeg) / 2.0)
        val x = (xf / zf) * k
        val y = (yf / zf) * k
        if (x < -1.35 || x > 1.35 || y < -1.35 || y > 1.35) return null
        return x to y
    }
}