package com.mbdsdr.spatial.sky

import android.graphics.Bitmap
import android.graphics.Color
import com.pico.spatial.core.ecs.Entity
import com.pico.spatial.core.ecs.ModelEntity
import com.pico.spatial.core.ecs.ModelComponent
import com.pico.spatial.core.ecs.TransformComponent
import com.pico.spatial.core.ecs.resource.BlendingMode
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
    /**
     * 世界方向：方位从北顺时针、东正；高度角向上。
     *
     * 这里的 [azDeg] 是**真方位**；函数内部按 [StageYaw.offsetDeg] 换成 stage 方位。
     * 未校准时 offset=0，行为与旧版完全一致。
     */
    fun worldDir(azDeg: Double, altDeg: Double): Vector3 =
        worldDirWithOffset(azDeg, altDeg, StageYaw.offsetDeg)

    /** 显式给定偏航补偿的版本，供校准流程与单元测试对拍。 */
    fun worldDirWithOffset(azDeg: Double, altDeg: Double, yawOffsetDeg: Double): Vector3 {
        val a = Math.toRadians(altDeg)
        val z = Math.toRadians(
            if (yawOffsetDeg.isFinite()) azDeg + yawOffsetDeg else azDeg,
        )
        return Vector3(
            (sin(z) * cos(a)).toFloat(),
            sin(a).toFloat(),
            (-cos(z) * cos(a)).toFloat(),
        )
    }

    /** stage 世界方向 → **真**方位/高度（北 0、东 90、向上为正）；用于手部瞄准反解。 */
    fun azAltFromWorld(dir: Vector3): Pair<Double, Double> {
        val (alt, stageAz) = stageAzAltFromWorld(dir)
        val trueAz = if (StageYaw.offsetDeg.isFinite()) {
            PointingCalibrationMath.trueAzForStageAz(stageAz, StageYaw.offsetDeg)
        } else {
            stageAz
        }
        return alt to trueAz
    }

    /**
     * stage 世界方向 → **stage** 方位/高度，不做真北补偿。
     * 校准流程必须用这个观测值，否则会把上一版残差当成新的观测。
     */
    fun stageAzAltFromWorld(dir: Vector3): Pair<Double, Double> {
        val x = dir.x.toDouble(); val y = dir.y.toDouble(); val z = dir.z.toDouble()
        val len = sqrt(x * x + y * y + z * z)
        if (!len.isFinite() || len <= 1e-9) return 0.0 to 0.0
        val alt = Math.toDegrees(asin((y / len).coerceIn(-1.0, 1.0)))
        val az = ((Math.toDegrees(atan2(x, -z)) % 360.0) + 360.0) % 360.0
        return alt to az
    }

    private fun col(ra: Double, dec: Double, lat: Double, lon: Double, unix: Long): Triple<Double, Double, Double> {
        val (alt, az) = BaseSky.altAz(ra, dec, lat, lon, unix)
        val a = Math.toRadians(alt)
        // 星图贴图与所有方向标记共用同一条真北补偿，避免「星图转了、标记没转」。
        val z = Math.toRadians(
            if (StageYaw.offsetDeg.isFinite()) az + StageYaw.offsetDeg else az,
        )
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
    private var ground: Entity? = null
    private var groundMat: UnlitMaterial? = null
    private var fog: Entity? = null
    private var mode: SkyDisplayMode = SkyDisplayMode.DEFAULT
    private var marker: Entity? = null
    private var lockRing: Entity? = null
    private var pointRing: Entity? = null
    private var pointRingMat: UnlitMaterial? = null
    private var variant = ""
    private var contentRef: com.pico.spatial.core.container.SpatialViewContent? = null
    private var root: Entity? = null
    private val bodies = HashMap<String, Entity>()
    private val halos = HashMap<String, Entity>()
    private var pointerEntity: Entity? = null
    private var pointerModelId: String? = null

    fun build(content: com.pico.spatial.core.container.SpatialViewContent) {
        if (sky != null) return
        contentRef = content
        // 官方约定：DataProvider 数据在 Stage 坐标系，进入 ECS 前需转换。
        // 用场景根实体承载换算，把手部 AimPose 的朝向转到天球所在坐标空间。
        if (root == null) {
            val r = Entity()
            content.addEntity(r)
            root = r
        }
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

        // 地平面：把下半球从「地下星空」变成实地。真实天球贴图仍完整保留，
        // 地面只遮住地平线以下，不裁掉上半球可看的星。
        // 透视模式下同一块地面改为「地平线透明、向下渐暗」的渐变，
        // 既淡出地下星空，又不给真实环境盖一张不透明底板。
        val groundMesh = MeshResource.createSphere(30f)
        val gm = UnlitMaterial.create().apply {
            setCullingMode(MaterialCullingMode.NONE)
            setBaseColor(Color4(1f, 1f, 1f, 1f))
            setBaseColorTextureParameter(
                MaterialTextureParameter(
                    groundFadeTexture(DomeOverlayParams.forMode(mode), groundTopV(groundMesh)),
                ),
            )
        }
        // 半径 30 的球体、球心在 (0,-30,0)：球顶正好落在 y=0，
        // 完全包在天球（半径 60）内部，任何向下的视线都先打到地面，
        // 不会先穿到天球内壁再看到「地下星空」。
        val ge = ModelEntity(groundMesh, gm)
        ge.components?.get(TransformComponent::class.java)?.position =
            Vector3(0f, -30f, 0f)
        content.addEntity(ge)
        ground = ge
        groundMat = gm

        // 地平雾：贴着地平线的一圈半透明冷色光带，柔化天/地硬切边。
        // 只做视觉过渡，不代表真实大气消光；null 结果不影响天文计算。
        val fogMat = UnlitMaterial.create(BlendingMode.ADD).apply {
            setCullingMode(MaterialCullingMode.NONE)
            setDepthWrite(false)
            setOpacity(0.35f)
            setBaseColor(Color4(0.10f, 0.16f, 0.28f, 1f))
        }
        val fe = ModelEntity(MeshResource.createTorus(58f, 2.2f), fogMat)
        fe.components?.get(TransformComponent::class.java)?.apply {
            position = Vector3(0f, 0.6f, 0f)
            // 默认圆环在 XY 平面；绕 X 转 90° 后与地平线平行。
            quaternion = Quat(0.7071068f, 0f, 0f, 0.7071068f)
        }
        content.addEntity(fe)
        fog = fe
        applyMode(mode)
    }

    /**
     * 应用显示模式。可重复调用；实体尚未建好时只记住模式，build 末尾再套用。
     *
     * 只改材质/可见性，不重建网格：切换模式不需要重新加载天球贴图。
     */
    fun applyMode(newMode: SkyDisplayMode) {
        mode = newMode
        val p = DomeOverlayParams.forMode(newMode)
        mat?.apply {
            setBlendingMode(p.skyBlending.toSdk())
            setDepthWrite(p.skyDepthWrite)
            setOpacity(p.skyOpacity)
        }
        groundMat?.apply {
            setBlendingMode(p.groundBlending.toSdk())
            setDepthWrite(p.groundDepthWrite)
            setOpacity(1f)
        }
        ground?.enabled = p.groundVisible
        fog?.enabled = p.horizonFogVisible
    }

    /**
     * 找出球面网格「天顶极点」对应的贴图 v（0 或 1）。
     *
     * `createSphere` 的 UV 从哪一极开始是引擎细节，不能靠猜；
     * 直接读网格顶点里 y 最大的那个点的 uv.v，谁在上就用谁当 v=0。
     * 读不到 UV 时返回 null，退回「v=0 为天顶」的约定。
     */
    private fun groundTopV(mesh: MeshResource): Float? {
        if (!mesh.hasUv0()) return null
        val positions = mesh.getPositions() ?: return null
        val uvs = mesh.getUv0() ?: return null
        val count = minOf(positions.size / 3, uvs.size / 2)
        if (count <= 0) return null
        var bestY = -Float.MAX_VALUE
        var bestV = 0f
        for (i in 0 until count) {
            val y = positions[i * 3 + 1]
            if (y > bestY) {
                bestY = y
                bestV = uvs[i * 2 + 1]
            }
        }
        return bestV
    }

    /**
     * 地面渐变贴图：极暗冷色 RGB + 按高度变化的 alpha。
     *
     * [topV] 是球顶极点对应的 v；未知时按 v=0 处理。
     * 曲线本身由 [HorizonFade] 单测锁定，不随渲染细节漂移。
     */
    private fun groundFadeTexture(p: DomeOverlayParams, topV: Float?): TextureResource {
        val width = 4
        val height = 256
        val pixels = IntArray(width * height)
        val topIsLow = (topV ?: 0f) <= 0.5f
        for (row in 0 until height) {
            val v = (row + 0.5) / height
            val s = if (topIsLow) v else 1.0 - v
            val alt = HorizonFade.altitudeForTextureV(s)
            val alpha = (HorizonFade.alphaAt(
                altDeg = alt,
                maxAlpha = p.horizonFadeMaxAlpha,
                startDeg = p.horizonFadeStartDeg,
                fullDeg = p.horizonFadeFullDeg,
            ) * 255f).toInt().coerceIn(0, 255)
            // 极暗的冷色而不是纯黑：纯 VR 下地面仍是深色实地，透视下也不会偏暖。
            val color = Color.argb(alpha, 2, 3, 7)
            val base = row * width
            for (col in 0 until width) pixels[base + col] = color
        }
        val bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        bitmap.setPixels(pixels, 0, width, 0, 0, width, height)
        return TextureResource(bitmap)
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

    /**
     * 把 Stage 坐标系下的朝向转成天球（SpatialView 局部）坐标，供手部瞄准反解。
     * 根实体就绪前返回 null，调用方应视为「暂不可用」而不是沿用未换算的方向。
     */
    fun aimDirection(stageRotation: Quat): Vector3? {
        val root = root ?: return null
        val local = runCatching {
            root.convertRotationFrom(stageRotation, null)
        }.getOrNull() ?: return null
        return local.rotateVector(Vector3.FORWARD)
    }

    fun setAim(azDeg: Double, altDeg: Double, locked: Boolean = false) {
        val d = SkyOrientation.worldDir(azDeg, altDeg)
        marker?.components?.get(TransformComponent::class.java)?.apply {
            position = Vector3(d.x * 55f, d.y * 55f, d.z * 55f)
            // 锁定时把瞄准点稍微放大，配合天球上的环标形成明确反馈。
            val s = if (locked) 1.5f else 1.0f
            scaleVector = Vector3(s, s, s)
        }
    }

    /**
     * 手部指向选中目标的高亮环：青色=正在指，金色=松手后的 3 秒保持。
     * 环面朝向用户，位置按 [SkyOrientation.worldDir] 走同一条真北补偿。
     */
    fun setPointing(azDeg: Double?, altDeg: Double?, held: Boolean) {
        val content = contentRef ?: return
        if (azDeg == null || altDeg == null || !azDeg.isFinite() || !altDeg.isFinite() ||
            altDeg < -1.0
        ) {
            pointRing?.enabled = false
            return
        }
        var ring = pointRing
        var material = pointRingMat
        if (ring == null || material == null) {
            material = UnlitMaterial.create(BlendingMode.ADD).apply {
                setCullingMode(MaterialCullingMode.NONE)
                setDepthWrite(false)
                setOpacity(0.9f)
                setBaseColor(Color4(0.30f, 0.95f, 1f, 1f))
            }
            ring = ModelEntity(MeshResource.createTorus(1f, 0.055f), material)
            content.addEntity(ring)
            pointRing = ring
            pointRingMat = material
        }
        ring.enabled = true
        material.setBaseColor(
            if (held) Color4(1f, 0.62f, 0.20f, 1f) else Color4(0.30f, 0.95f, 1f, 1f)
        )
        val d = SkyOrientation.worldDir(azDeg, altDeg)
        ring.components?.get(TransformComponent::class.java)?.apply {
            position = Vector3(d.x * 54.4f, d.y * 54.4f, d.z * 54.4f)
            quaternion = quatPointing(d)
            val s = if (held) 1.25f else 1.55f
            scaleVector = Vector3(s, s, s)
        }
    }

    /**
     * 「指向即选」的锁定环：定位在目标方向上、环面朝向用户。
     * 传 null 或地平线以下就隐藏，不留下一个静止的旧环。
     */
    fun setLock(azDeg: Double?, altDeg: Double?) {
        val content = contentRef ?: return
        if (azDeg == null || altDeg == null || altDeg < -1.0) {
            lockRing?.enabled = false
            return
        }
        var ring = lockRing
        if (ring == null) {
            val material = UnlitMaterial.create(BlendingMode.ADD).apply {
                setCullingMode(MaterialCullingMode.NONE)
                setDepthWrite(false)
                setOpacity(0.85f)
                setBaseColor(Color4(1f, 0.62f, 0.20f, 1f))
            }
            ring = ModelEntity(MeshResource.createTorus(1f, 0.045f), material)
            content.addEntity(ring)
            lockRing = ring
        }
        ring.enabled = true
        val d = SkyOrientation.worldDir(azDeg, altDeg)
        ring.components?.get(TransformComponent::class.java)?.apply {
            position = Vector3(d.x * 54.6f, d.y * 54.6f, d.z * 54.6f)
            // 圆环默认在 XY 平面；把 +Z 旋到目标方向，环面正对用户。
            quaternion = quatPointing(d)
            scaleVector = Vector3(1.5f, 1.5f, 1.5f)
        }
    }

    /**
     * 太阳/月亮/行星标记：按真实角径换算成天球内壁的球半径，不贴纹理、不做光照。
     *
     * [minRadius] 是最小可见标记半径（世界单位）。行星真实角径往往只有几角秒，
     * 按真实大小会小于一个像素；此时用 [minRadius] 保底，并配合 [halo] 让人
     * 看得出「这是标记点」，HUD 会明确写「标记点，非角径放大」，不伪装成真实大小。
     *
     * 低于地平线（alt < -1°）就把本体与光晕一起移到看不见的位置，
     * 避免「地下还有太阳」。
     */
    fun setBody(
        id: String,
        azDeg: Double,
        altDeg: Double,
        radius: Float,
        color: Color4,
        minRadius: Float = 0f,
        halo: Boolean = false,
    ) {
        val content = contentRef ?: return
        val shownRadius = radius.coerceAtLeast(minRadius).coerceAtLeast(0.01f)
        var entity = bodies[id]
        if (entity == null) {
            val material = UnlitMaterial.create().apply {
                setCullingMode(MaterialCullingMode.NONE)
                setBaseColor(color)
            }
            // 单位球 + scale：角径随距离/日期变化时就地改大小，不重建网格。
            entity = ModelEntity(MeshResource.createSphere(1f), material)
            content.addEntity(entity)
            bodies[id] = entity
        }
        entity.components?.get(TransformComponent::class.java)?.apply {
            scaleVector = Vector3(shownRadius, shownRadius, shownRadius)
            position = bodyWorldPosition(azDeg, altDeg)
        }
        if (halo) {
            var glow = halos[id]
            if (glow == null) {
                val glowMat = UnlitMaterial.create(BlendingMode.ADD).apply {
                    setCullingMode(MaterialCullingMode.NONE)
                    setDepthWrite(false)
                    setOpacity(0.30f)
                    setBaseColor(color)
                }
                glow = ModelEntity(MeshResource.createSphere(1f), glowMat)
                content.addEntity(glow)
                halos[id] = glow
            }
            val glowRadius = shownRadius * 2.6f
            glow.components?.get(TransformComponent::class.java)?.apply {
                scaleVector = Vector3(glowRadius, glowRadius, glowRadius)
                position = bodyWorldPosition(azDeg, altDeg)
            }
        } else {
            halos.remove(id)?.let { content.removeEntity(it) }
        }
    }

    /**
     * 指向镜模型：把本地 GLB 放到选中星的世界方向，并让模型 +Z 指向该方向。
     *
     * 与工作台的 200dp 预览不同，这里是真的世界坐标实体，转头不会跟着走。
     * 加载失败返回一句可显示的原因；不把旧模型留在新方向上。
     *
     * @return null 表示成功或无目标（已隐藏）；非 null 为加载/定位失败原因。
     */
    suspend fun setPointerModel(
        modelId: String?,
        azDeg: Double?,
        altDeg: Double?,
        scale: Float = 0.8f,
    ): String? {
        val content = contentRef ?: return "指向镜不可用：场景尚未建立"
        val current = pointerEntity
        if (modelId == null || azDeg == null || altDeg == null ||
            !azDeg.isFinite() || !altDeg.isFinite() || altDeg < -1.0
        ) {
            current?.enabled = false
            return null
        }
        var entity = current
        if (entity == null || pointerModelId != modelId) {
            if (entity != null) {
                content.removeEntity(entity)
                runCatching { entity.destroy(true) }
            }
            val loaded: Entity = try {
                Entity.loadSuspend("asset://models/$modelId.glb")
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                pointerEntity = null
                pointerModelId = null
                return "指向镜模型加载失败：${e.message ?: e.javaClass.simpleName}"
            }
            content.addEntity(loaded)
            pointerEntity = loaded
            pointerModelId = modelId
            entity = loaded
        }
        val target = entity ?: return "指向镜不可用：模型实体为空"
        val direction = SkyOrientation.worldDir(azDeg, altDeg)
        target.enabled = true
        target.components.get(TransformComponent::class.java)?.apply {
            position = Vector3(direction.x * 3.2f, direction.y * 3.2f, direction.z * 3.2f)
            quaternion = quatPointing(direction)
            scaleVector = Vector3(scale, scale, scale)
        }
        return null
    }

    private fun bodyWorldPosition(azDeg: Double, altDeg: Double): Vector3 {
        if (altDeg < -1.0) return Vector3(0f, -1000f, 0f)
        val d = SkyOrientation.worldDir(azDeg, altDeg)
        return Vector3(d.x * 54f, d.y * 54f, d.z * 54f)
    }
}

/** 纯 Kotlin 的混合描述 → SDK 枚举；只在渲染层做映射，单测不依赖 SDK。 */
private fun DomeBlending.toSdk(): BlendingMode = when (this) {
    DomeBlending.ADD -> BlendingMode.ADD
    DomeBlending.TRANSPARENT -> BlendingMode.TRANSPARENT
    DomeBlending.OPAQUE -> BlendingMode.OPAQUE
}

/** 给定天球内壁距离与真实角径（度），返回该天体应画的球半径（世界单位）。 */
fun angularDiameterToRadius(diameterDeg: Double, distance: Float = 54f): Float {
    if (!diameterDeg.isFinite() || diameterDeg <= 0.0) return 0f
    return (distance * kotlin.math.tan(Math.toRadians(diameterDeg / 2.0))).toFloat()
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
