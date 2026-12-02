package com.mbdsdr.spatial.sky

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.util.Log
import com.pico.spatial.core.ecs.DirectionalLightComponent
import com.pico.spatial.core.ecs.Entity
import com.pico.spatial.core.ecs.ImageBasedLightSource
import com.pico.spatial.core.ecs.StageEnvironmentLightingComponent
import com.pico.spatial.core.ecs.ModelEntity
import com.pico.spatial.core.ecs.ModelComponent
import com.pico.spatial.core.ecs.TransformComponent
import com.pico.spatial.core.ecs.resource.BlendingMode
import com.pico.spatial.core.ecs.resource.MaterialCullingMode
import com.pico.spatial.core.ecs.resource.MaterialTextureParameter
import com.pico.spatial.core.ecs.resource.MaterialTextureSampler
import com.pico.spatial.core.ecs.resource.SamplerMagFilter
import com.pico.spatial.core.ecs.resource.SamplerMinFilter
import com.pico.spatial.core.ecs.resource.SamplerWrapMode
import com.pico.spatial.core.ecs.resource.MeshResource
import com.pico.spatial.core.ecs.resource.PrimitiveSphereTopology
import com.pico.spatial.core.ecs.resource.SphereOption
import com.pico.spatial.core.ecs.resource.TextureColorSpace
import com.pico.spatial.core.ecs.resource.TextureCreateOption
import com.pico.spatial.core.ecs.resource.TextureEncoding
import com.pico.spatial.core.ecs.resource.TextureMipmapMode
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
     * 这里的 [azDeg] 是**真方位**；函数内部按 [StageYaw.safeOffsetDeg] 换成 stage 方位。
     * 未校准时 offset=0，行为与旧版完全一致。
     */
    fun worldDir(azDeg: Double, altDeg: Double): Vector3 =
        worldDirWithOffset(azDeg, altDeg, StageYaw.safeOffsetDeg())

    /** 显式给定偏航补偿的版本，供校准流程与单元测试对拍。 */
    fun worldDirWithOffset(azDeg: Double, altDeg: Double, yawOffsetDeg: Double): Vector3 {
        val a = Math.toRadians(altDeg)
        val offset = if (yawOffsetDeg.isFinite()) yawOffsetDeg else 0.0
        val z = Math.toRadians(PointingCalibrationMath.stageAzForTrueAz(azDeg, offset))
        return Vector3(
            (sin(z) * cos(a)).toFloat(),
            sin(a).toFloat(),
            (-cos(z) * cos(a)).toFloat(),
        )
    }

    /** stage 世界方向 → **真**方位/高度（北 0、东 90、向上为正）；用于手部瞄准反解。 */
    fun azAltFromWorld(dir: Vector3): Pair<Double, Double> {
        val (alt, stageAz) = stageAzAltFromWorld(dir)
        val trueAz = PointingCalibrationMath.trueAzForStageAz(stageAz, StageYaw.safeOffsetDeg())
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
        val z = Math.toRadians(PointingCalibrationMath.stageAzForTrueAz(az, StageYaw.safeOffsetDeg()))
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

/**
 * 天球实体 holder：一次建球，贴图变体/旋转/瞄准标记都就地更新，不重建几何。
 *
 * 贴图不走 `TextureResource("asset://...")`：6.2.x 的 URL 加载对 PNG 会静默失败
 * （材质回退成纯白，整片天球变成灰幕）。这里直接从 assets 解码 Bitmap 再交给
 * [TextureResource]，与地面渐变贴图走同一条已验证路径。
 */
private const val SKY_ONLY_DEBUG = false

class SkySphereHolder(private val context: Context? = null) {
    private val textures = HashMap<String, TextureResource>()
    var sky: Entity? = null
        private set
    private var starField: Entity? = null
    private var milkyWay: Entity? = null
    private var mwDust: Entity? = null
    private var starMat: UnlitMaterial? = null
    private var mwMat: UnlitMaterial? = null
    private var mat: UnlitMaterial? = null
    private var milkyWayPhoto: Entity? = null
    private var photoMat: UnlitMaterial? = null
    private var ground: Entity? = null
    private var groundMat: UnlitMaterial? = null
    private var skyMesh: MeshResource? = null
    private var groundMesh: MeshResource? = null
    private var groundTopVCache: Float? = null
    private var immersionLevel: Float = 1f
    private var fog: Entity? = null
    private var mode: SkyDisplayMode = SkyDisplayMode.DEFAULT
    private var marker: Entity? = null
    private var meteor: Entity? = null
    private var meteorHead: Entity? = null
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
    private var sceneVisible = true

    fun build(content: com.pico.spatial.core.container.SpatialViewContent) {
        if (contentRef != null) return
        contentRef = content
        // 官方约定：DataProvider 数据在 Stage 坐标系，进入 ECS 前需转换。
        // 用场景根实体承载换算，把手部 AimPose 的朝向转到天球所在坐标空间。
        if (root == null) {
            val r = Entity()
            content.addEntity(r)
            root = r
        }
        // 45 m：PICO Stage 相机的远裁剪面约 50 m，60 m 天球会整颗被裁掉，
        // 画面只剩系统灰底。45 m 仍在远裁剪内，且完整包住 30 m 地面。
        // 6.2.8 的 LATLON 球在部分构建上会抛 INVALID_ARGS/Invalid RawMesh；
        // 回到稳定的一元 createSphere，星点尺度由贴图本身控制。
        // 星点与银河改成几何网格：切于天球的小四边形 + 加色软光点，避免
        // LEGACY 球体 UV 把星点拉成短划线。坐标建在 J2000 赤道系，随 setRotation 整体转。
        val ctx = context
        val stars = ctx?.let { StarFieldMesh.buildStars(it) }
        val milkyWayMesh = ctx?.let { StarFieldMesh.buildMilkyWay(it) }
        val starMaterial = spriteMaterial(StarFieldMesh.starSprite())
        val mwMaterial = spriteMaterial(StarFieldMesh.cloudSprite())
        starMat = starMaterial
        mwMat = mwMaterial
        if (stars != null) {
            val e = ModelEntity(stars, starMaterial)
            e.components.set(TransformComponent())
            content.addEntity(e)
            starField = e
        }
        if (milkyWayMesh != null) {
            val e = ModelEntity(milkyWayMesh, mwMaterial)
            e.components.set(TransformComponent())
            content.addEntity(e)
            milkyWay = e
        }
        // 真实照片银河（ESO 全景）在 6.2 模拟器上会被纹理管线压成彩色噪块，
        // 先用回程序化银河；照片路径留在 StarFieldMesh 里，等真机再开。
        val dustMesh = ctx?.let { StarFieldMesh.buildMilkyWayDust(it) }
        if (dustMesh != null) {
            val e = ModelEntity(dustMesh, starMaterial)
            e.components.set(TransformComponent())
            content.addEntity(e)
            mwDust = e
        }
        addMoonlight(content)
        addEnvironmentLighting(content)
        if (SKY_ONLY_DEBUG) return

        // 瞄准环：细环套住目标星，不遮住星点本身。
        val mm = UnlitMaterial.create(BlendingMode.ADD).apply {
            setCullingMode(MaterialCullingMode.NONE)
            setDepthWrite(false)
            setOpacity(0.65f)
            setBaseColor(Color4(0.50f, 0.84f, 1f, 1f))
        }
        val mk = ModelEntity(MeshResource.createTorus(0.70f, 0.62f), mm)
        mk.components.set(TransformComponent())
        content.addEntity(mk)
        marker = mk

        // 流星在 build 时就建好并隐藏：动态加实体在部分版本上不进场，
        // 预建后只改位置/显隐，最稳。
        val trailMat = UnlitMaterial.create(BlendingMode.ADD).apply {
            setCullingMode(MaterialCullingMode.NONE)
            setDepthWrite(false)
            setOpacity(1f)
            setBaseColor(Color4(0.72f, 0.86f, 1f, 1f))
        }
        // 圆柱比锥体在部分渲染版本上更稳；拖尾是一根细亮管，够用。
        val streak = ModelEntity(MeshResource.createCylinder(0.08f, 1f), trailMat)
        streak.components.set(TransformComponent())
        streak.enabled = false
        content.addEntity(streak)
        meteor = streak
        val headMat = UnlitMaterial.create(BlendingMode.ADD).apply {
            setCullingMode(MaterialCullingMode.NONE)
            setDepthWrite(false)
            setOpacity(1f)
            setBaseColor(Color4(1f, 0.98f, 0.92f, 1f))
        }
        val head = ModelEntity(MeshResource.createSphere(1f), headMat)
        head.components.set(TransformComponent())
        head.enabled = false
        content.addEntity(head)
        meteorHead = head

        // 地面：44 m 圆盘，一直铺到天球边缘，避免地平线下方露出黑缝。
        // 球体会在天空中央投出一块黑盘，所以这里只用水平圆柱。
        val gmMesh = MeshResource.createCylinder(radius = 44f, height = 0.2f)
        groundMesh = gmMesh
        val ge = ModelEntity(gmMesh, makeGroundMaterial())
        ge.components?.get(TransformComponent::class.java)?.apply {
            position = Vector3(0f, -0.1f, 0f)
            // 圆柱轴已是竖直方向，保持水平圆盘。
        }
        content.addEntity(ge)
        ground = ge

        // 地平雾：贴着地平线的一圈半透明冷色光带，柔化天/地硬切边。
        // 只做视觉过渡，不代表真实大气消光；null 结果不影响天文计算。
        val fogMat = UnlitMaterial.create(BlendingMode.ADD).apply {
            setCullingMode(MaterialCullingMode.NONE)
            setDepthWrite(false)
            setOpacity(0.50f)
            // 贴地平线的一圈冷蓝薄雾：让天/地交界是一条发光的软边，
            // 而不是一刀切的黑线。只在满沉浸时出现，透视模式不挡真实地平线。
            setBaseColor(Color4(0.085f, 0.125f, 0.215f, 1f))
        }
        val fe = ModelEntity(MeshResource.createTorus(44.6f, 1.2f), fogMat)
        fe.components?.get(TransformComponent::class.java)?.apply {
            // 实测这版 createTorus 直接躺在水平面（XZ），再加 90° 会立起来
            // 把地面切成巨大光楔；这里只抬高到地面边缘上方，露出一圈薄雾。
            position = Vector3(0f, 0.62f, 0f)
        }
        // 43–44 m 处的地平雾在 6.2 模拟器上要么被地面挡住、要么细到看不见；
        // 先不进场景，避免再出现整片光楔。真正需要时按真机再调半径/高度。
        fog = null
        applyMode(mode)
    }

    /** 月光：给设备 GLB 一点冷色方向光，否则 PBR 材质在纯黑场景里看不见。 */
    private fun addMoonlight(content: com.pico.spatial.core.container.SpatialViewContent) {
        fun light(yaw: Float, pitch: Float, lux: Float, c: Color4) {
            val e = Entity()
            e.components.set(TransformComponent().apply {
                quaternion = Quat(Vector3(0f, 1f, 0f), yaw) * Quat(Vector3(1f, 0f, 0f), pitch)
            })
            e.components.set(DirectionalLightComponent(c, lux, false))
            content.addEntity(e)
        }
        // 主光：右前上方偏暖的月色，让望远镜的黄铜/白漆有可读的高光。
        light(38f, -32f, 1200f, Color4(0.86f, 0.90f, 0.98f, 1f))
        // 补光：左后冷蓝，压住暗部，不把设备照成展台的白色塑料。
        light(-125f, -18f, 260f, Color4(0.42f, 0.52f, 0.72f, 1f))
        // 轮廓光：从身后擦过镜筒，给剪影一条细边，夜里才认得出是望远镜。
        light(168f, -12f, 620f, Color4(0.60f, 0.70f, 0.92f, 1f))
    }

    /**
     * 夜空环境光（Stage IBL）：官方规范要求 Stage 自带环境光照，否则 PBR 设备
     * 只剩几盏方向光，看起来像展台塑料。这里用一张很小的夜空等距柱状图，
     * 给设备一层冷蓝环境色和一个月亮方向的反光。
     */
    private fun addEnvironmentLighting(content: com.pico.spatial.core.container.SpatialViewContent) {
        val ctx = context ?: return
        val bitmap = try {
            ctx.assets.open("sky/night_ibl.png").use { BitmapFactory.decodeStream(it) }
        } catch (e: Exception) {
            Log.e("MBDSDR", "夜空 IBL 读取失败", e)
            null
        } ?: return
        val texture = TextureResource.create(
            bitmap,
            TextureCreateOption().apply { mipmapMode = TextureMipmapMode.NONE },
        )
        val e = Entity()
        e.components.set(
            StageEnvironmentLightingComponent(ImageBasedLightSource.Single(texture), 0.6f),
        )
        content.addEntity(e)
    }

    /**
     * 环境沉浸度 0..1：0=完全透视，1=整片星空盖住真实房间。
     * Stage 保持 Mixed，不重开 Stage，因此可以像旋钮一样连续过渡。
     */
    fun setImmersion(value: Float) {
        val v = value.coerceIn(0f, 1f)
        if (kotlin.math.abs(v - immersionLevel) < 0.001f && ground != null) return
        immersionLevel = v
        try {
            // 星点/银河是加色材质，用 opacity 连续调亮度；不重建网格。
            starMat?.setOpacity(v)
            mwMat?.setOpacity(v)
            photoMat?.setOpacity(v * 0.92f)
            if (ground != null) applyGroundMaterial()
        } catch (e: Exception) {
            Log.e("MBDSDR", "切换沉浸度失败", e)
        }
        ground?.enabled = sceneVisible && immersionLevel > 0.02f
        fog?.enabled = sceneVisible && immersionLevel > 0.95f
    }

    /**
     * 真实银河贴图：必须是 2 的幂尺寸 + mipmap。
     * 3072×1536 的 NPOT 贴图在模拟器上会采成一片红绿噪点，2K + GENERATE_ALL 才平滑。
     */
    private fun panoramaTexture(): TextureResource? {
        val ctx = context ?: return null
        return try {
            val bitmap = ctx.assets.open("sky/milkyway_eso.png").use { BitmapFactory.decodeStream(it) }
            if (bitmap == null) {
                null
            } else {
                TextureResource.create(
                    bitmap,
                    TextureCreateOption().apply {
                        mipmapMode = TextureMipmapMode.NONE
                        textureEncoding = TextureEncoding.SRGB
                        colorSpace = TextureColorSpace.SRGB
                    },
                )
            }
        } catch (e: Exception) {
            Log.e("MBDSDR", "银河全景贴图读取失败", e)
            null
        }
    }

    /** 真实银河全景材质：加色、横向 REPEAT（贴图以银心为中心），避免接缝竖线。 */
    private fun panoramaMaterial(texture: TextureResource): UnlitMaterial {
        val m = UnlitMaterial.create(BlendingMode.ADD).apply {
            setCullingMode(MaterialCullingMode.NONE)
            setDepthWrite(false)
            setOpacity(0.92f)
            setBaseColor(Color4(1f, 1f, 1f, 1f))
        }
        val sampler = MaterialTextureSampler().apply {
            sWrapMode = SamplerWrapMode.REPEAT
            tWrapMode = SamplerWrapMode.CLAMP_TO_EDGE
            magFilter = SamplerMagFilter.LINEAR
            minFilter = SamplerMinFilter.LINEAR
        }
        m.setBaseColorTextureParameter(MaterialTextureParameter(texture, sampler, 0))
        return m
    }

    /** 星点/银河共用的加色软光点材质：贴图给出圆形衰减，顶点色给出亮度与色温。 */
    private fun spriteMaterial(texture: TextureResource): UnlitMaterial {
        val m = UnlitMaterial.create(BlendingMode.ADD).apply {
            setCullingMode(MaterialCullingMode.NONE)
            setDepthWrite(false)
            setOpacity(1f)
            setBaseColor(Color4(1f, 1f, 1f, 1f))
        }
        val sampler = MaterialTextureSampler().apply {
            sWrapMode = SamplerWrapMode.CLAMP_TO_EDGE
            tWrapMode = SamplerWrapMode.CLAMP_TO_EDGE
            magFilter = SamplerMagFilter.LINEAR
            minFilter = SamplerMinFilter.LINEAR
        }
        m.setBaseColorTextureParameter(MaterialTextureParameter(texture, sampler, 0))
        return m
    }

    /** 按当前 [variant] + [immersionLevel] 新建天球材质（必须在实体构造前调用，或整块替换）。 */
    private fun makeSkyMaterial(): UnlitMaterial {
        val m = UnlitMaterial.create().apply {
            setCullingMode(MaterialCullingMode.NONE)
            // Full Space 满沉浸用 OPAQUE；Mixed 的现实/微光用透明。
            val full = immersionLevel > 0.95f
            setBlendingMode(if (full) BlendingMode.OPAQUE else BlendingMode.TRANSPARENT)
            setDepthWrite(full)
            setOpacity(if (full) 1f else immersionLevel.coerceAtMost(0.96f))
            setBaseColor(Color4(1f, 1f, 1f, 1f))
        }
        val texture = textureFor(variant)
        if (texture != null) {
            // 关键：默认采样器是 CLAMP + NEAREST。天球赤经 0° 接缝会被
            // 钳到边框色，在视野中央变成一块巨大黑盘；星点也被放成方块。
            val sampler = MaterialTextureSampler().apply {
                sWrapMode = SamplerWrapMode.REPEAT
                tWrapMode = SamplerWrapMode.CLAMP_TO_EDGE
                magFilter = SamplerMagFilter.LINEAR
                minFilter = SamplerMinFilter.LINEAR
            }
            m.setBaseColorTextureParameter(
                MaterialTextureParameter(texture, sampler, 0),
            )
        } else {
            // 失败时给明确的深蓝底，而不是默认白球冒充星空。
            Log.e("MBDSDR-SKY", "天空贴图加载失败：sky/$variant")
            m.setBaseColor(Color4(0.02f, 0.03f, 0.06f, 1f))
        }
        return m
    }

    private fun makeGroundMaterial(): UnlitMaterial {
        return UnlitMaterial.create().apply {
            setCullingMode(MaterialCullingMode.NONE)
            val full = immersionLevel > 0.95f
            setBlendingMode(if (full) BlendingMode.OPAQUE else BlendingMode.TRANSPARENT)
            setDepthWrite(full)
            setOpacity(if (full) 1f else immersionLevel.coerceAtMost(0.96f))
            // 深冷色实地：比纯黑略亮一点，让设备有“落地”的地面，但不抢星空。
            setBaseColor(Color4(0.070f, 0.090f, 0.130f, 1f))
        }
    }

    private fun replaceMaterial(entity: Entity?, material: UnlitMaterial) {
        val e = entity ?: return
        e.components.get(com.pico.spatial.core.ecs.ModelComponent::class.java)
            ?.materials?.set(0, material)
    }

    private fun applySkyMaterial() {
        val material = makeSkyMaterial()
        replaceMaterial(sky, material)
        mat = material
    }

    private fun applyGroundMaterial() {
        val material = makeGroundMaterial()
        replaceMaterial(ground, material)
        groundMat = material
    }

    /**
     * 应用显示模式。可重复调用；实体尚未建好时只记住模式，build 末尾再套用。
     * 材质整块替换（见 makeSkyMaterial 注释），不依赖对原材质对象的后置修改。
     */
    fun applyMode(newMode: SkyDisplayMode) {
        mode = newMode
        // 现实 = 低沉浸（Mixed + 透明星空）；星空 = 满沉浸（Full + OPAQUE）。
        setImmersion(if (newMode == SkyDisplayMode.VR) 1f else 0.15f)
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

    /** 星座线/标签层暂未做进几何网格；保留入口，不假装切换了不存在的贴图。 */
    fun setVariant(lines: Boolean, labels: Boolean) {
        // 星点是几何网格，没有可切换的星图贴图变体。
    }

    /** 从 assets/sky 解码并缓存；失败返回 null，由调用方如实记录，不拿纯白冒充星空。 */
    private fun textureFor(name: String): TextureResource? {
        textures[name]?.let { return it }
        val ctx = context ?: return null
        return try {
            val bitmap = ctx.assets.open("sky/$name").use { BitmapFactory.decodeStream(it) }
            if (bitmap == null) {
                null
            } else {
                // 关掉 mipmap：天球贴图在边缘会被选到很低的 mip，
                // 星点被糊成巨大的拖影/中央出现一块「黑盘」。
                TextureResource.create(
                    bitmap,
                    TextureCreateOption().apply { mipmapMode = TextureMipmapMode.NONE },
                ).also { textures[name] = it }
            }
        } catch (e: Exception) {
            Log.e("MBDSDR", "天空贴图读取异常 sky/$name", e)
            null
        }
    }

    fun setRotation(q: Quat) {
        sky?.components?.get(TransformComponent::class.java)?.quaternion = q
        starField?.components?.get(TransformComponent::class.java)?.quaternion = q
        milkyWay?.components?.get(TransformComponent::class.java)?.quaternion = q
        mwDust?.components?.get(TransformComponent::class.java)?.quaternion = q
        milkyWayPhoto?.components?.get(TransformComponent::class.java)?.quaternion = q
    }

    /**
     * 「只听 SDR」模式：把星空、地面、设备指环、流星都藏起来，只留 SDR 窗口。
     * 不关 Stage，避免回到 Shared Space 后主窗抢焦点。
     */
    fun setSceneVisible(visible: Boolean) {
        sceneVisible = visible
        starField?.enabled = visible
        milkyWay?.enabled = visible
        mwDust?.enabled = visible
        milkyWayPhoto?.enabled = visible
        // 地面保留：设备要落地，不能悬在纯黑里。
        ground?.enabled = immersionLevel > 0.02f
        fog?.enabled = visible && immersionLevel > 0.95f
        marker?.enabled = visible
        lockRing?.enabled = visible
        pointRing?.enabled = visible
        bodies.values.forEach { it.enabled = visible }
        halos.values.forEach { it.enabled = visible }
        pointerEntity?.enabled = visible
        if (!visible) hideMeteor()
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

    /** Stage 位姿 → 当前 SpatialView ECS 坐标；根实体未就绪/转换失败返回 null。 */
    fun convertPose(pose: com.mbdsdr.spatial.anchor.StagePose): com.mbdsdr.spatial.anchor.StagePose? {
        val root = root ?: return null
        return runCatching {
            com.mbdsdr.spatial.anchor.StagePose(
                root.convertPositionFrom(pose.position, null),
                root.convertRotationFrom(pose.rotation, null),
            )
        }.getOrNull()
    }

    fun setAim(azDeg: Double, altDeg: Double, locked: Boolean = false) {
        val d = SkyOrientation.worldDir(azDeg, altDeg)
        marker?.components?.get(TransformComponent::class.java)?.apply {
            position = Vector3(d.x * 42f, d.y * 42f, d.z * 42f)
            // 环面正对用户，目标星就在环中心。
            quaternion = quatUpPointing(d)
            // 锁定时把瞄准环稍微放大，配合天球上的环标形成明确反馈。
            val s = if (locked) 1.5f else 1.0f
            scaleVector = Vector3(s, s, s)
        }
    }

    /**
     * 流星：一条加色的锥形拖尾 + 一颗亮头，按世界方位划过。
     * 不做逐帧透明度（ModelEntity 构造时快照材质），用尺寸和启停表现出现/消失。
     */
    fun setMeteor(
        headAzDeg: Double,
        headAltDeg: Double,
        tailAzDeg: Double,
        tailAltDeg: Double,
        fade: Float,
    ) {
        if (!sceneVisible) return
        val content = contentRef ?: return
        if (!headAzDeg.isFinite() || !headAltDeg.isFinite() ||
            !tailAzDeg.isFinite() || !tailAltDeg.isFinite()
        ) return
        val hd = SkyOrientation.worldDir(headAzDeg, headAltDeg)
        val td = SkyOrientation.worldDir(tailAzDeg, tailAltDeg)
        var dx = hd.x - td.x
        var dy = hd.y - td.y
        var dz = hd.z - td.z
        val len = kotlin.math.sqrt(dx * dx + dy * dy + dz * dz)
        if (!len.isFinite() || len < 1e-5f) return
        dx /= len; dy /= len; dz /= len
        val streak = meteor ?: return
        // 天球半径 40 m；拖尾长度按角距换算，限制在 0.6–6 m。
        val length = (len * 40f).coerceIn(0.6f, 6f)
        if (!streak.enabled) {
            Log.i("MBDSDR-METEOR", "show az=$headAzDeg alt=$headAltDeg length=$length")
        }
        streak.enabled = true
        streak.components.get(TransformComponent::class.java)?.apply {
            position = Vector3(
                (hd.x + td.x) * 0.5f * 40f,
                (hd.y + td.y) * 0.5f * 40f,
                (hd.z + td.z) * 0.5f * 40f,
            )
            quaternion = quatUpPointing(Vector3(dx, dy, dz))
            val w = 0.7f + 0.5f * fade.coerceIn(0f, 1f)
            scaleVector = Vector3(w, length, w)
        }
        meteorHead?.enabled = true
        meteorHead?.components?.get(TransformComponent::class.java)?.apply {
            position = Vector3(hd.x * 40f, hd.y * 40f, hd.z * 40f)
            val s = 0.12f + 0.04f * fade.coerceIn(0f, 1f)
            scaleVector = Vector3(s, s, s)
        }
    }

    fun hideMeteor() {
        meteor?.enabled = false
        meteorHead?.enabled = false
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
            ring = ModelEntity(MeshResource.createTorus(1f, 0.93f), material)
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
            position = Vector3(d.x * 41.4f, d.y * 41.4f, d.z * 41.4f)
            quaternion = quatUpPointing(d)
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
            ring = ModelEntity(MeshResource.createTorus(1f, 0.94f), material)
            content.addEntity(ring)
            lockRing = ring
        }
        ring.enabled = true
        val d = SkyOrientation.worldDir(azDeg, altDeg)
        ring.components?.get(TransformComponent::class.java)?.apply {
            position = Vector3(d.x * 41.6f, d.y * 41.6f, d.z * 41.6f)
            // 圆环默认在 XY 平面；把 +Z 旋到目标方向，环面正对用户。
            quaternion = quatUpPointing(d)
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
                    setOpacity(0.18f)
                    setBaseColor(color)
                }
                glow = ModelEntity(MeshResource.createSphere(1f), glowMat)
                content.addEntity(glow)
                halos[id] = glow
            }
            val glowRadius = shownRadius * 1.8f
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
        return Vector3(d.x * 40f, d.y * 40f, d.z * 40f)
    }
}

/** 纯 Kotlin 的混合描述 → SDK 枚举；只在渲染层做映射，单测不依赖 SDK。 */
private fun DomeBlending.toSdk(): BlendingMode = when (this) {
    DomeBlending.ADD -> BlendingMode.ADD
    DomeBlending.TRANSPARENT -> BlendingMode.TRANSPARENT
    DomeBlending.OPAQUE -> BlendingMode.OPAQUE
}

/** 给定天球内壁距离与真实角径（度），返回该天体应画的球半径（世界单位）。 */
fun angularDiameterToRadius(diameterDeg: Double, distance: Float = 40f): Float {
    if (!diameterDeg.isFinite() || diameterDeg <= 0.0) return 0f
    return (distance * kotlin.math.tan(Math.toRadians(diameterDeg / 2.0))).toFloat()
}
/** 把模型默认上向 (+Y) 旋到目标世界方向的四元数；圆环默认躺在 XZ 平面。 */
fun quatUpPointing(dir: Vector3): Quat {
    val fx = 0.0; val fy = 1.0; val fz = 0.0
    val dx = dir.x.toDouble(); val dy = dir.y.toDouble(); val dz = dir.z.toDouble()
    val dot = (fx * dx + fy * dy + fz * dz).coerceIn(-1.0, 1.0)
    if (dot > 0.99999) return Quat(0f, 0f, 0f, 1f)
    if (dot < -0.99999) return Quat(1f, 0f, 0f, 0f)
    val ax = fy * dz - fz * dy
    val ay = fz * dx - fx * dz
    val az = fx * dy - fy * dx
    val len = kotlin.math.sqrt(ax * ax + ay * ay + az * az)
    val angle = kotlin.math.acos(dot)
    val s = kotlin.math.sin(angle / 2) / len
    return Quat((ax * s).toFloat(), (ay * s).toFloat(), (az * s).toFloat(), kotlin.math.cos(angle / 2).toFloat())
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
