package com.mbdsdr.spatial.sky

/**
 * 星图显示模式：透视叠加 / 纯 VR。
 *
 * Stage 的 style 只能在 openStage 时指定，打开后不能热改（官方原文：
 * "The style parameter cannot be modified dynamically after a Stage is opened"）。
 * 因此这里的模式是「下一次进入 Stage 的样式」，切换必须重进。
 */
enum class SkyDisplayMode(
    val prefValue: String,
    /** 与 AndroidManifest / openStage 的 pico.spatial.stage.style 数值一致。 */
    val stageStyleValue: Int,
    val labelZh: String,
) {
    /** Mixed：星图以加色叠加，真实环境从星点间透出。 */
    PASSTHROUGH("passthrough", 1, "透视"),

    /** 星空观测：下次以 Progressive 打开，默认高沉浸；皇冠可拧回现实。 */
    VR("vr", 2, "星空");

    fun toggled(): SkyDisplayMode = if (this == PASSTHROUGH) VR else PASSTHROUGH

    companion object {
        /**
         * 官方 Stage 样式：0=Automatic、1=Mixed、2=Progressive、3=Full。
         * 2 与 3 都属于星空观测的兼容读数；下次进入统一请求 Progressive，
         * 这样皇冠始终可用，100% 时系统等同 Full。
         */
        const val STYLE_MIXED = 1
        const val STYLE_PROGRESSIVE = 2
        const val STYLE_FULL = 3

        // 演示优先：戴上头显先看到的就是整片星空（Full Space），
        // 需要看见真实房间时再由 HUD 切到「透视」。
        val DEFAULT: SkyDisplayMode = VR

        fun fromPref(raw: String?): SkyDisplayMode =
            entries.firstOrNull { it.prefValue == raw } ?: DEFAULT

        fun fromStageStyleValue(value: Int?): SkyDisplayMode = when (value) {
            STYLE_MIXED -> PASSTHROUGH
            STYLE_PROGRESSIVE, STYLE_FULL -> VR
            else -> DEFAULT
        }
    }
}

/**
 * 皇冠键与显示模式的合成规则（纯函数，单测锁定）。
 *
 * - 星空：始终满沉浸，不被皇冠削弱；
 * - 透视：跟随平台沉浸度（0..1），最低保留 0.12 的星点，
 *   宿主没提供沉浸度时退回旧的 0.15。
 */
fun immersionForMode(mode: SkyDisplayMode, stageImmersion: Float?): Float = when (mode) {
    // 两种显示模式都由系统皇冠统一驱动。VR 只决定下次 openStage 请求
    // Progressive（100% 时视觉等同 Full），不能在应用里把皇冠值丢掉。
    SkyDisplayMode.VR,
    SkyDisplayMode.PASSTHROUGH -> stageImmersion?.coerceIn(0.12f, 1f)
        ?: if (mode == SkyDisplayMode.VR) 0.78f else 0.15f
}

/**
 * 模式切换状态机。
 *
 * 语义：
 * - [request] 只在目标与当前不同时进入 pending，返回 true（需要重进 Stage）；
 * - [commit] 在重新 openStage 成功后提交；
 * - [cancel] 在失败/取消时回到原模式，不留一个「显示成新模式、实际还是旧样式」的错位。
 */
class SkyModeStateMachine(initial: SkyDisplayMode = SkyDisplayMode.DEFAULT) {
    var current: SkyDisplayMode = initial
        private set

    var pending: SkyDisplayMode? = null
        private set

    val switching: Boolean get() = pending != null

    fun request(target: SkyDisplayMode): Boolean {
        if (target == current) {
            pending = null
            return false
        }
        pending = target
        return true
    }

    fun commit(): SkyDisplayMode {
        pending?.let { current = it }
        pending = null
        return current
    }

    fun cancel() {
        pending = null
    }
}

/** 与 SDK 解耦的混合模式描述，供单测断言，渲染层再映射到 BlendingMode。 */
enum class DomeBlending { ADD, TRANSPARENT, OPAQUE }

/**
 * 天球/地面的透明叠加参数。
 *
 * 透视模式：
 * - 天球用加色混合，黑色底图不贡献像素，不做全屏不透明底板；
 * - 地面改为「地平线处 alpha=0、越往下越暗」的渐变，淡出地下星空；
 * - 地平雾关闭，避免在真实地平线附近多一圈发光遮挡。
 *
 * 纯 VR 模式：恢复不透明天球、实心地面与地平雾。
 */
data class DomeOverlayParams(
    val mode: SkyDisplayMode,
    val skyBlending: DomeBlending,
    val skyDepthWrite: Boolean,
    val skyOpacity: Float,
    val groundBlending: DomeBlending,
    val groundDepthWrite: Boolean,
    val groundVisible: Boolean,
    val horizonFogVisible: Boolean,
    val horizonFadeMaxAlpha: Float,
    val horizonFadeStartDeg: Double,
    val horizonFadeFullDeg: Double,
) {
    companion object {
        fun forMode(mode: SkyDisplayMode): DomeOverlayParams = when (mode) {
            SkyDisplayMode.PASSTHROUGH -> DomeOverlayParams(
                mode = mode,
                skyBlending = DomeBlending.ADD,
                skyDepthWrite = false,
                skyOpacity = 0.95f,
                groundBlending = DomeBlending.TRANSPARENT,
                groundDepthWrite = false,
                groundVisible = true,
                horizonFogVisible = false,
                horizonFadeMaxAlpha = 0.60f,
                horizonFadeStartDeg = HorizonFade.HORIZON_DEG,
                horizonFadeFullDeg = HorizonFade.FULL_DEG,
            )

            SkyDisplayMode.VR -> DomeOverlayParams(
                mode = mode,
                skyBlending = DomeBlending.OPAQUE,
                skyDepthWrite = true,
                skyOpacity = 1f,
                groundBlending = DomeBlending.OPAQUE,
                groundDepthWrite = true,
                groundVisible = true,
                horizonFogVisible = true,
                horizonFadeMaxAlpha = 0f,
                horizonFadeStartDeg = HorizonFade.HORIZON_DEG,
                horizonFadeFullDeg = HorizonFade.FULL_DEG,
            )
        }
    }
}

/**
 * 地平线淡出曲线：高度 ≥ [startDeg] 完全透明；到 [fullDeg] 时达到 [maxAlpha]；
 * 中间用 smoothstep，避免地平线出现硬边。
 *
 * 只做世界坐标下的「往下压暗」，不改变星表/天文计算。
 */
object HorizonFade {
    const val HORIZON_DEG = 0.0
    const val FULL_DEG = -18.0

    fun alphaAt(
        altDeg: Double,
        maxAlpha: Float = 0.60f,
        startDeg: Double = HORIZON_DEG,
        fullDeg: Double = FULL_DEG,
    ): Float {
        if (!altDeg.isFinite()) return 0f
        val max = maxAlpha.coerceIn(0f, 1f)
        if (max == 0f) return 0f
        // 参数写反时退化成阶跃，不返回 NaN。
        if (startDeg <= fullDeg) return if (altDeg <= fullDeg) max else 0f
        if (altDeg >= startDeg) return 0f
        if (altDeg <= fullDeg) return max
        val t = ((startDeg - altDeg) / (startDeg - fullDeg)).coerceIn(0.0, 1.0)
        val smooth = t * t * (3.0 - 2.0 * t)
        return (max * smooth).toFloat()
    }

    /** 等距柱状贴图 v∈[0,1] → 高度：v=0 对应天顶 +90°，v=1 对应天底 -90°。 */
    fun altitudeForTextureV(v: Double): Double = 90.0 - 180.0 * v.coerceIn(0.0, 1.0)

    /** 高度 → 等距柱状贴图 v，与 [altitudeForTextureV] 互为逆运算。 */
    fun textureVForAltitude(altDeg: Double): Double =
        ((90.0 - altDeg.coerceIn(-90.0, 90.0)) / 180.0).coerceIn(0.0, 1.0)
}
