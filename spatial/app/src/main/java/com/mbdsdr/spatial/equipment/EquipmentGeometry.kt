package com.mbdsdr.spatial.equipment

import kotlin.math.acos
import kotlin.math.asin
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * 设备几何与指向姿态的纯计算。
 *
 * 坐标契约（与 design/3d-equipment-and-guidance.md 第 3 节一致）：
 * 天顶 `+Y`、北 `-Z`、东 `+X`；地平设备模型原点在底面中心，局部 `+Z` 为指向轴。
 *
 * 本文件不依赖 PICO SDK / Android，全部是 Double 运算，可在 JVM 单测里直接跑。
 * 运行时只负责把 [Quatd] 换成 SDK 的 `Quat`，不再做第二套角度公式。
 */
data class Vec3d(val x: Double, val y: Double, val z: Double) {
    operator fun plus(other: Vec3d) = Vec3d(x + other.x, y + other.y, z + other.z)
    operator fun minus(other: Vec3d) = Vec3d(x - other.x, y - other.y, z - other.z)
    operator fun times(scale: Double) = Vec3d(x * scale, y * scale, z * scale)

    fun dot(other: Vec3d): Double = x * other.x + y * other.y + z * other.z
    fun cross(other: Vec3d) = Vec3d(
        y * other.z - z * other.y,
        z * other.x - x * other.z,
        x * other.y - y * other.x,
    )

    fun length(): Double = sqrt(dot(this))
    fun normalized(): Vec3d {
        val n = length()
        return if (n < 1e-12) this else times(1.0 / n)
    }

    companion object {
        val ZERO = Vec3d(0.0, 0.0, 0.0)
        val UP = Vec3d(0.0, 1.0, 0.0)
        val FORWARD = Vec3d(0.0, 0.0, 1.0)
    }
}

/** 单位四元数 (x, y, z, w)，与 PICO `Quat` 的字段顺序一致。 */
data class Quatd(val x: Double, val y: Double, val z: Double, val w: Double) {
    fun normalized(): Quatd {
        val n = sqrt(x * x + y * y + z * z + w * w)
        return if (n < 1e-12) IDENTITY else Quatd(x / n, y / n, z / n, w / n)
    }

    fun rotate(v: Vec3d): Vec3d {
        // v' = v + 2w(q×v) + 2 q×(q×v)
        val qv = Vec3d(x, y, z)
        val uv = qv.cross(v)
        val uuv = qv.cross(uv)
        return v + uv * (2.0 * w) + uuv * 2.0
    }

    operator fun times(other: Quatd): Quatd = Quatd(
        w * other.x + x * other.w + y * other.z - z * other.y,
        w * other.y - x * other.z + y * other.w + z * other.x,
        w * other.z + x * other.y - y * other.x + z * other.w,
        w * other.w - x * other.x - y * other.y - z * other.z,
    )

    companion object {
        val IDENTITY = Quatd(0.0, 0.0, 0.0, 1.0)

        fun axisAngle(axis: Vec3d, degrees: Double): Quatd {
            val n = axis.normalized()
            if (n.length() < 1e-9) return IDENTITY
            val half = Math.toRadians(degrees) / 2.0
            val s = sin(half)
            return Quatd(n.x * s, n.y * s, n.z * s, cos(half))
        }

        /** 由一组正交基（列向量）构造旋转四元数；基必须右手且单位化。 */
        fun fromBasis(xAxis: Vec3d, yAxis: Vec3d, zAxis: Vec3d): Quatd {
            val m00 = xAxis.x; val m01 = yAxis.x; val m02 = zAxis.x
            val m10 = xAxis.y; val m11 = yAxis.y; val m12 = zAxis.y
            val m20 = xAxis.z; val m21 = yAxis.z; val m22 = zAxis.z
            val trace = m00 + m11 + m22
            return when {
                trace > 0.0 -> {
                    val s = sqrt(trace + 1.0) * 2.0
                    Quatd((m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s, s / 4.0)
                }
                m00 > m11 && m00 > m22 -> {
                    val s = sqrt(1.0 + m00 - m11 - m22) * 2.0
                    Quatd(s / 4.0, (m01 + m10) / s, (m02 + m20) / s, (m21 - m12) / s)
                }
                m11 > m22 -> {
                    val s = sqrt(1.0 + m11 - m00 - m22) * 2.0
                    Quatd((m01 + m10) / s, s / 4.0, (m12 + m21) / s, (m02 - m20) / s)
                }
                else -> {
                    val s = sqrt(1.0 + m22 - m00 - m11) * 2.0
                    Quatd((m02 + m20) / s, (m12 + m21) / s, s / 4.0, (m10 - m01) / s)
                }
            }.normalized()
        }
    }
}

/** 地平方向：方位从北顺时针、高度向上。北 `-Z`、东 `+X`、天顶 `+Y`。 */
fun worldDirection(azDeg: Double, altDeg: Double): Vec3d {
    val a = Math.toRadians(altDeg)
    val z = Math.toRadians(azDeg)
    return Vec3d(sin(z) * cos(a), sin(a), -cos(z) * cos(a))
}

/** 方位-俯仰两轴姿态：方位组绕 `Y`，俯仰组绕局部 `X`。 */
data class AltAzPose(
    val azimuthQuat: Quatd,
    val elevationQuat: Quatd,
    val combinedQuat: Quatd,
    val pointing: Vec3d,
)

/**
 * 云台的关节旋转。
 *
 * 模型在家（az=0, alt=0）时局部 `+Z` 指向北，因此方位组是 `180° - az`，
 * 俯仰组绕局部 `X` 转 `-alt`（正角度抬高 `+Z`）。返回四元数可直接写进
 * 名为 `azimuth` / `elevation` 的 glTF 关节节点。
 */
fun rotatorPose(azDeg: Double, altDeg: Double): AltAzPose {
    val azimuth = Quatd.axisAngle(Vec3d.UP, 180.0 - azDeg)
    val elevation = Quatd.axisAngle(Vec3d(1.0, 0.0, 0.0), -altDeg)
    val combined = azimuth * elevation
    return AltAzPose(azimuth, elevation, combined, combined.rotate(Vec3d.FORWARD))
}

/** 天线阵只有方位关节；横担与阵元保持水平，不随目标高度俯仰。 */
fun antennaArrayYawQuat(azDeg: Double): Quatd =
    Quatd.axisAngle(Vec3d.UP, 180.0 - azDeg)

/** 赤道仪姿态：极轴、赤经、赤纬三个量。 */
data class EquatorialPose(
    /** 赤经组绕极轴的旋转，直接写进 `ra` 关节节点。 */
    val raQuat: Quatd,
    /** 赤纬组绕局部 `X` 的旋转，直接写进 `dec` 关节节点。 */
    val decQuat: Quatd,
    val combinedQuat: Quatd,
    val pointing: Vec3d,
    /** 目标赤纬（度），用于读数与测试；不是测量值。 */
    val declinationDeg: Double,
)

/**
 * 赤道仪两轴姿态。
 *
 * 极轴固定按 [latitudeDeg] 倾斜（几何已按北纬 40° 烘焙，这里只做姿态），
 * 目标赤纬 `δ = asin(d · p)`；赤经角取“从赤纬为零的赤道子午线转到目标”
 * 的绕极轴有符号角。这样 `combined.rotate(+Z)` 必须等于目标世界方向。
 */
fun equatorialPose(azDeg: Double, altDeg: Double, latitudeDeg: Double): EquatorialPose {
    val direction = worldDirection(azDeg, altDeg).normalized()
    val lat = Math.toRadians(latitudeDeg)
    val polar = Vec3d(0.0, sin(lat), -cos(lat)).normalized()
    val decSin = direction.dot(polar).coerceIn(-1.0, 1.0)
    val declinationDeg = Math.toDegrees(asin(decSin))
    // 赤纬为 0 时，子午面上的指向是南方地平上方 90°-纬度处。
    val equatorPoint = Vec3d(0.0, cos(lat), sin(lat)).normalized()
    val decQuat = Quatd.axisAngle(Vec3d(1.0, 0.0, 0.0), -declinationDeg)
    val meridian = decQuat.rotate(equatorPoint).normalized()
    val raDeg = signedAngle(polar, meridian, direction)
    val raQuat = Quatd.axisAngle(polar, raDeg)
    // 模型在赤纬为零时已按 s0 烘焙，赤纬组再绕局部 X 转 (纬度-90°-δ) 才回到 s(δ)。
    val modelDecQuat = Quatd.axisAngle(Vec3d(1.0, 0.0, 0.0), latitudeDeg - 90.0 - declinationDeg)
    val combined = raQuat * modelDecQuat
    return EquatorialPose(raQuat, modelDecQuat, combined, combined.rotate(Vec3d.FORWARD), declinationDeg)
}

/** 绕 [axis] 从 [from] 转到 [to] 的有符号角（度），范围 (-180, 180]。 */
fun signedAngle(axis: Vec3d, from: Vec3d, to: Vec3d): Double {
    val n = axis.normalized()
    // 先投影到与轴垂直的平面，再量角；固定赤纬的方向在圆锥面上，不能直接叉乘。
    val a = (from - n * from.dot(n)).normalized()
    val b = (to - n * to.dot(n)).normalized()
    if (a.length() < 1e-9 || b.length() < 1e-9) return 0.0
    val sinPart = n.dot(a.cross(b))
    val cosPart = a.dot(b).coerceIn(-1.0, 1.0)
    return Math.toDegrees(atan2(sinPart, cosPart))
}

/** 卫星在天球壳上的位置与朝向。 */
data class SatellitePlacement(
    val position: Vec3d,
    /** 局部 `+Z` 为飞行方向、`+Y` 为径向向外、`+X` 为两翼展开方向。 */
    val orientation: Quatd,
)

/**
 * 过境卫星的放置。
 *
 * [previous] / [next] 是轨迹上相邻采样点的 (az, alt)。有两点时用切线方向作为
 * 飞行方向；只有一个点或没有时退回“沿方位增大的方向”，不凭空外推轨道。
 */
fun satellitePlacement(
    azDeg: Double,
    altDeg: Double,
    previous: Pair<Double, Double>? = null,
    next: Pair<Double, Double>? = null,
    shellRadiusM: Double = 54.0,
): SatellitePlacement {
    val position = worldDirection(azDeg, altDeg).normalized() * shellRadiusM
    val up = position.normalized()
    val previousPoint = previous?.let { worldDirection(it.first, it.second) }
    val nextPoint = next?.let { worldDirection(it.first, it.second) }
    val rawForward = when {
        previousPoint != null && nextPoint != null -> nextPoint - previousPoint
        nextPoint != null -> nextPoint - up
        previousPoint != null -> up - previousPoint
        else -> Vec3d(1.0, 0.0, 0.0)
    }
    // 投影到切平面，避免卫星朝向穿出天球。
    var forward = (rawForward - up * rawForward.dot(up)).normalized()
    if (forward.length() < 1e-9) forward = up.cross(Vec3d.UP).normalized()
    if (forward.length() < 1e-9) forward = Vec3d(1.0, 0.0, 0.0)
    val right = up.cross(forward).normalized()
    val correctedForward = right.cross(up).normalized()
    return SatellitePlacement(position, Quatd.fromBasis(right, up, correctedForward))
}

/**
 * 过境弧降采样：保留 AOS/LOS 两端，最多 [count] 个点。
 * 输入顺序必须与轨迹一致；低于地平线的点由调用方先过滤。
 */
fun downsampleArc(points: List<Pair<Double, Double>>, count: Int = 12): List<Pair<Double, Double>> {
    if (count < 2 || points.size <= count) return points
    val out = ArrayList<Pair<Double, Double>>(count)
    for (i in 0 until count) {
        val index = (i.toLong() * (points.size - 1) / (count - 1)).toInt()
        out.add(points[index])
    }
    return out
}

/** 过境弧世界坐标：天球壳上的均匀 12 点，供线段/光点复用。 */
fun passArcWorldPoints(
    track: List<Pair<Double, Double>>,
    count: Int = 12,
    shellRadiusM: Double = 54.0,
): List<Vec3d> = downsampleArc(track, count).map { (az, alt) ->
    worldDirection(az, alt).normalized() * shellRadiusM
}

/** 两方向夹角（度），用于“已对准”误差；输入零向量返回 null 而不是 0。 */
fun angularSeparationDeg(a: Vec3d, b: Vec3d): Double? {
    val na = a.length()
    val nb = b.length()
    if (na < 1e-12 || nb < 1e-12) return null
    val cosTheta = (a.dot(b) / (na * nb)).coerceIn(-1.0, 1.0)
    return Math.toDegrees(acos(cosTheta))
}

/** 方位角最短路径差值，范围 (-180, 180]。 */
fun shortestAzDeltaDeg(fromAz: Double, toAz: Double): Double {
    var delta = (toAz - fromAz) % 360.0
    if (delta > 180.0) delta -= 360.0
    if (delta <= -180.0) delta += 360.0
    return delta
}
