package com.mbdsdr.spatial.pointing

import kotlin.math.acos
import kotlin.math.max
import kotlin.math.sin
import kotlin.math.sqrt

/** 名牌在世界系里的位姿；四元数把面板本地 +Z（正面法线）转到 [forward]。 */
data class NameplatePlacement(
    val x: Double,
    val y: Double,
    val z: Double,
    val qx: Double,
    val qy: Double,
    val qz: Double,
    val qw: Double,
    val forwardX: Double,
    val forwardY: Double,
    val forwardZ: Double,
    /** 为避开地平线而抬高的角度；0 表示按目标原高度放置。 */
    val liftedDeg: Double,
)

/**
 * 名牌朝向与防遮挡。
 *
 * 约定观察者在世界原点、面板在目标方向上，正面法线 [+Z] 必须指向观察者。
 * 目标高度低于 [minAltDeg] 时沿同一方位抬到 [minAltDeg]，避免面板被地面挡住。
 * 目标在地平线以下（alt < 0）直接返回 null：不把名牌放到看不见的地下。
 *
 * **只支持单人视角**：这里只有一个观察者原点。第二个人站在旁边时，
 * 面板仍朝向原点上的那个人，侧面看会变窄；多人各自可读需要按人头做 billboard，
 * 当前没有第二台设备/共享锚点，不假装支持。
 */
object NameplateOrientation {
    const val DEFAULT_MIN_ALT_DEG = 3.0

    fun place(
        targetAzDeg: Double,
        targetAltDeg: Double,
        distanceMeters: Double,
        minAltDeg: Double = DEFAULT_MIN_ALT_DEG,
        yawOffsetDeg: Double = 0.0,
    ): NameplatePlacement? {
        if (!targetAzDeg.isFinite() || !targetAltDeg.isFinite() || !distanceMeters.isFinite()) {
            return null
        }
        if (distanceMeters <= 0.0) return null
        if (targetAltDeg < 0.0) return null

        val floorAlt = if (minAltDeg.isFinite()) max(minAltDeg, 0.0) else 0.0
        val shownAlt = max(targetAltDeg, floorAlt)
        val shownAz = if (yawOffsetDeg.isFinite()) targetAzDeg + yawOffsetDeg else targetAzDeg
        val (ux, uy, uz) = SkyAngles.unitVector(shownAz, shownAlt)
        val len = sqrt(ux * ux + uy * uy + uz * uz)
        if (!len.isFinite() || len <= 1e-12) return null
        val nx = ux / len
        val ny = uy / len
        val nz = uz / len

        // 观察者在原点：面板 → 观察者的方向是 -n。
        val fx = -nx
        val fy = -ny
        val fz = -nz
        val q = quatFromPlusZTo(fx, fy, fz) ?: return null

        return NameplatePlacement(
            x = nx * distanceMeters,
            y = ny * distanceMeters,
            z = nz * distanceMeters,
            qx = q[0],
            qy = q[1],
            qz = q[2],
            qw = q[3],
            forwardX = fx,
            forwardY = fy,
            forwardZ = fz,
            liftedDeg = shownAlt - targetAltDeg,
        )
    }

    /** 把本地 +Z 旋到给定单位方向的四元数 (x, y, z, w)；零向量返回 null。 */
    fun quatFromPlusZTo(x: Double, y: Double, z: Double): DoubleArray? {
        val len = sqrt(x * x + y * y + z * z)
        if (!len.isFinite() || len <= 1e-12) return null
        val dx = x / len
        val dy = y / len
        val dz = z / len
        val dot = dz.coerceIn(-1.0, 1.0)
        if (dot > 0.999999) return doubleArrayOf(0.0, 0.0, 0.0, 1.0)
        if (dot < -0.999999) return doubleArrayOf(0.0, 1.0, 0.0, 0.0)
        // axis = +Z × dir = (-dy, dx, 0)
        val ax = -dy
        val ay = dx
        val az = 0.0
        val axisLen = sqrt(ax * ax + ay * ay + az * az)
        if (!axisLen.isFinite() || axisLen <= 1e-12) return null
        val angle = acos(dot)
        val s = sin(angle / 2.0) / axisLen
        return doubleArrayOf(ax * s, ay * s, az * s, kotlin.math.cos(angle / 2.0))
    }

    /** 用四元数旋转本地 +Z，供测试与调试核对面板正面是否朝向观察者。 */
    fun rotatedPlusZ(placement: NameplatePlacement): Triple<Double, Double, Double> {
        val x = placement.qx
        val y = placement.qy
        val z = placement.qz
        val w = placement.qw
        // q * (0,0,1) * q^-1 的展开
        val rx = 2.0 * (x * z + w * y)
        val ry = 2.0 * (y * z - w * x)
        val rz = 1.0 - 2.0 * (x * x + y * y)
        return Triple(rx, ry, rz)
    }
}
