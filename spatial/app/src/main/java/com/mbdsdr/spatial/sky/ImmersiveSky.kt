package com.mbdsdr.spatial.sky

import com.pico.spatial.core.ecs.Entity
import com.pico.spatial.core.ecs.ModelEntity
import com.pico.spatial.core.ecs.ModelComponent
import com.pico.spatial.core.ecs.TransformComponent
import com.pico.spatial.core.ecs.resource.MaterialCullingMode
import com.pico.spatial.core.ecs.resource.MaterialTextureParameter
import com.pico.spatial.core.ecs.resource.MeshResource
import com.pico.spatial.core.ecs.resource.TextureResource
import com.pico.spatial.core.ecs.resource.UnlitMaterial
import com.pico.spatial.core.math.Quat
import com.pico.spatial.core.math.Color4
import com.pico.spatial.core.math.Vector3
import kotlin.math.acos
import kotlin.math.asin
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * 沉浸天球的坐标与实体工具。
 *
 * 世界系（Stage 约定）：X=用户右、Y=上、Z=用户身后；开台时用户面向 -Z。
 * 本模块把「北」对齐到 -Z（开台即面向北），东=+X，天顶=+Y。
 * 天球贴图是 J2000 赤道坐标的等距柱状投影，实体四元数 = 赤道→世界 旋转，
 * 由标准时角法逐分钟桶现算（与 BaseSky 同一公式，不另抄一套）。
 */
object SkyOrientation {
    /** 世界方向：方位从北顺时针、东正；高度角向上。 */
    fun worldDir(azDeg: Double, altDeg: Double): Vector3 {
        val a = Math.toRadians(altDeg); val z = Math.toRadians(azDeg)
        return Vector3(
            (sin(z) * cos(a)).toFloat(),
            sin(a).toFloat(),
            (-cos(z) * cos(a)).toFloat(),
        )
    }

    /** 世界方向 → 方位/高度（北 0、东 90、向上为正）；用于手部瞄准反解。 */
    fun azAltFromWorld(dir: Vector3): Pair<Double, Double> {
        val x = dir.x.toDouble(); val y = dir.y.toDouble(); val z = dir.z.toDouble()
        val len = sqrt(x * x + y * y + z * z)
        if (!len.isFinite() || len <= 1e-9) return 0.0 to 0.0
        val alt = Math.toDegrees(asin((y / len).coerceIn(-1.0, 1.0)))
        val az = ((Math.toDegrees(atan2(x, -z)) % 360.0) + 360.0) % 360.0
        return alt to az
    }

    private fun col(ra: Double, dec: Double, lat: Double, lon: Double, unix: Long): Triple<Double, Double, Double> {
        val (alt, az) = BaseSky.altAz(ra, dec, lat, lon, unix)
        val a = Math.toRadians(alt); val z = Math.toRadians(az)
        return Triple(sin(z) * cos(a), sin(a), -cos(z) * cos(a))
    }

    /** 赤道→世界 旋转四元数（矩阵列 = 赤道基向量在世界系的方向）。 */
    fun quatFor(unixSec: Long, latDeg: Double, lonDeg: Double): Quat {
        val c0 = col(0.0, 0.0, latDeg, lonDeg, unixSec)
        val c1 = col(90.0, 0.0, latDeg, lonDeg, unixSec)
        val c2 = col(0.0, 90.0, latDeg, lonDeg, unixSec)
        val m00 = c0.first; val m01 = c1.first; val m02 = c2.first
        val m10 = c0.second; val m11 = c1.second; val m12 = c2.second
        val m20 = c0.third; val m21 = c1.third; val m22 = c2.third
        val tr = m00 + m11 + m22
        val q: DoubleArray = when {
            tr > 0 -> {
                val s = sqrt(tr + 1.0) * 2
                doubleArrayOf((m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s, s / 4)
            }
            m00 > m11 && m00 > m22 -> {
                val s = sqrt(1.0 + m00 - m11 - m22) * 2
                doubleArrayOf(s / 4, (m01 + m10) / s, (m02 + m20) / s, (m21 - m12) / s)
            }
            m11 > m22 -> {
                val s = sqrt(1.0 + m11 - m00 - m22) * 2
                doubleArrayOf((m01 + m10) / s, s / 4, (m12 + m21) / s, (m02 - m20) / s)
            }
            else -> {
                val s = sqrt(1.0 + m22 - m00 - m11) * 2
                doubleArrayOf((m02 + m20) / s, (m12 + m21) / s, s / 4, (m10 - m01) / s)
            }
        }
        return Quat(q[0].toFloat(), q[1].toFloat(), q[2].toFloat(), q[3].toFloat())
    }

    /** 世界方向 → 赤道坐标（旋转矩阵转置），供「瞄准即指星」。 */
    fun eqFromWorld(dir: Vector3, unixSec: Long, latDeg: Double, lonDeg: Double): Pair<Double, Double> {
        val c0 = col(0.0, 0.0, latDeg, lonDeg, unixSec)
        val c1 = col(90.0, 0.0, latDeg, lonDeg, unixSec)
        val c2 = col(0.0, 90.0, latDeg, lonDeg, unixSec)
        val x = c0.first * dir.x + c0.second * dir.y + c0.third * dir.z
        val y = c1.first * dir.x + c1.second * dir.y + c1.third * dir.z
        val z = c2.first * dir.x + c2.second * dir.y + c2.third * dir.z
        val ra = ((Math.toDegrees(atan2(y.toDouble(), x.toDouble())) % 360.0) + 360.0) % 360.0
        val dec = Math.toDegrees(asin(z.toDouble().coerceIn(-1.0, 1.0)))
        return ra to dec
    }
}

/** 天球实体 holder：一次建球，贴图变体/旋转/瞄准标记都就地更新，不重建几何。 */
class SkySphereHolder {
    var sky: Entity? = null
        private set
    private var mat: UnlitMaterial? = null
    private var marker: Entity? = null
    private var variant = ""
    private var contentRef: com.pico.spatial.core.container.SpatialViewContent? = null
    private val bodies = HashMap<String, Entity>()

    fun build(content: com.pico.spatial.core.container.SpatialViewContent) {
        if (sky != null) return
        contentRef = content
        val mesh = MeshResource.createSphere(60f)
        val m = UnlitMaterial.create().apply {
            setCullingMode(MaterialCullingMode.NONE)   // 双面：球内球外都可见，排除绕向差异
        }
        val e = ModelEntity(mesh, m)
        content.addEntity(e)
        sky = e; mat = m
        setVariant(lines = true, labels = true)

        val mm = UnlitMaterial.create().apply {
            setCullingMode(MaterialCullingMode.NONE)
        }
        val mk = ModelEntity(MeshResource.createSphere(0.5f), mm)
        content.addEntity(mk)
        marker = mk
    }

    fun setVariant(lines: Boolean, labels: Boolean) {
        val name = when {
            lines && labels -> "stars_both.png"
            lines -> "stars_lines.png"
            labels -> "stars_labels.png"
            else -> "stars.png"
        }
        if (name == variant) return
        variant = name
        mat?.setBaseColorTextureParameter(
            MaterialTextureParameter(TextureResource("asset://sky/$name"))
        )
    }

    fun setRotation(q: Quat) {
        sky?.components?.get(TransformComponent::class.java)?.quaternion = q
    }

    fun setAim(azDeg: Double, altDeg: Double) {
        val d = SkyOrientation.worldDir(azDeg, altDeg)
        marker?.components?.get(TransformComponent::class.java)?.position =
            Vector3(d.x * 55f, d.y * 55f, d.z * 55f)
    }

    /**
     * 太阳/月亮等亮天体标记：只在天球内壁放一个小球，不贴纹理、不做光照。
     * 低于地平线（alt < -1°）就移到看不见的位置，避免「地下还有太阳」。
     */
    fun setBody(
        id: String,
        azDeg: Double,
        altDeg: Double,
        radius: Float,
        color: Color4,
    ) {
        val content = contentRef ?: return
        var entity = bodies[id]
        if (entity == null) {
            val material = UnlitMaterial.create().apply {
                setCullingMode(MaterialCullingMode.NONE)
                setBaseColor(color)
            }
            entity = ModelEntity(MeshResource.createSphere(radius), material)
            content.addEntity(entity)
            bodies[id] = entity
        }
        val d = SkyOrientation.worldDir(azDeg, altDeg)
        entity.components?.get(TransformComponent::class.java)?.position =
            if (altDeg >= -1.0) {
                Vector3(d.x * 54f, d.y * 54f, d.z * 54f)
            } else {
                Vector3(0f, -1000f, 0f)
            }
    }
}
/** 把模型默认前向 (+Z) 旋到目标世界方向的四元数（轴角法）。 */
fun quatPointing(dir: Vector3): Quat {
    val fx = 0.0; val fy = 0.0; val fz = 1.0
    val dx = dir.x.toDouble(); val dy = dir.y.toDouble(); val dz = dir.z.toDouble()
    val dot = (fx * dx + fy * dy + fz * dz).coerceIn(-1.0, 1.0)
    if (dot > 0.99999) return Quat(0f, 0f, 0f, 1f)
    if (dot < -0.99999) return Quat(0f, 1f, 0f, 0f)
    val ax = fy * dz - fz * dy
    val ay = fz * dx - fx * dz
    val az = fx * dy - fy * dx
    val len = kotlin.math.sqrt(ax * ax + ay * ay + az * az)
    val angle = kotlin.math.acos(dot)
    val s = kotlin.math.sin(angle / 2) / len
    return Quat((ax * s).toFloat(), (ay * s).toFloat(), (az * s).toFloat(), kotlin.math.cos(angle / 2).toFloat())
}
