package com.mbdsdr.spatial.pointing

import kotlin.math.acos
import kotlin.math.asin
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.sqrt

/** 指向输入来自哪只手。右手优先是确定性策略，不是物理约束。 */
enum class Hand {
    LEFT,
    RIGHT;

    fun other(): Hand = if (this == LEFT) RIGHT else LEFT
}

/** 当前可被指认的目标类型。 */
enum class TargetKind { STAR, PLANET, SATELLITE }

/**
 * 某一时刻的一个可指认目标（地平坐标）。
 *
 * 方位/高度是「此刻」的快照；恒星/行星会随时间移动，调用方必须按分钟重算。
 * id 必须稳定（`star:Vega`、`body:jupiter`、`sat:ISS`），用于保持/冲突判断。
 */
data class PointingTarget(
    val id: String,
    val name: String,
    val kind: TargetKind,
    val altDeg: Double,
    val azDeg: Double,
    val mag: Double? = null,
    val raDeg: Double? = null,
    val decDeg: Double? = null,
)

/** 站址。NaN 表示未知，共享标记不得把未知站址写成 0,0。 */
data class SkySite(val latDeg: Double, val lonDeg: Double) {
    val known: Boolean get() = latDeg.isFinite() && lonDeg.isFinite()
}

/**
 * 指向曲线的可调参数。所有时间都是毫秒、所有角度都是度。
 *
 * [holdMillis] 是「松手后旁人看」的窗口，不是动画时长；
 * [sampleTimeoutMillis] 是手部追踪掉帧/离视野后视为松开的宽限。
 */
data class PointingConfig(
    val coneDeg: Double = 4.0,
    val ambiguityGapDeg: Double = 0.15,
    val holdMillis: Long = 3_000L,
    val sampleTimeoutMillis: Long = 500L,
)

/** 一次指向的判定结果。 */
sealed interface PointingSelection {
    data class Selected(
        val target: PointingTarget,
        val separationDeg: Double,
    ) : PointingSelection

    /** 两个目标都在锥内且彼此太近，无法诚实地说「我指的是哪一个」。 */
    data class Ambiguous(
        val first: PointingTarget,
        val second: PointingTarget,
        val firstSeparationDeg: Double,
        val secondSeparationDeg: Double,
        val mutualSeparationDeg: Double,
    ) : PointingSelection

    /** 手指向地平线以下，不当作「看天上」。 */
    data object BelowHorizon : PointingSelection

    /** 锥内没有可选目标（不硬凑最近星）。 */
    data object NoTarget : PointingSelection

    /** 输入方向本身无效（NaN/Inf）。 */
    data object Invalid : PointingSelection
}

/** 纯角度工具，不依赖 Android / PICO。 */
object SkyAngles {
    fun normalizeAz(deg: Double): Double {
        if (!deg.isFinite()) return Double.NaN
        return ((deg % 360.0) + 360.0) % 360.0
    }

    /** 两点在球面上的角距（度）。 */
    fun separationDeg(az1: Double, alt1: Double, az2: Double, alt2: Double): Double {
        if (!az1.isFinite() || !alt1.isFinite() || !az2.isFinite() || !alt2.isFinite()) {
            return Double.NaN
        }
        val a1 = Math.toRadians(alt1)
        val a2 = Math.toRadians(alt2)
        val dAz = Math.toRadians(normalizeAz(az1) - normalizeAz(az2))
        val cosSep = sin(a1) * sin(a2) + cos(a1) * cos(a2) * cos(dAz)
        return Math.toDegrees(acos(cosSep.coerceIn(-1.0, 1.0)))
    }

    /** 单位方向（东, 北, 上）→ 世界/天球方向（X 东、Y 上、-Z 北）。 */
    fun unitVector(azDeg: Double, altDeg: Double): Triple<Double, Double, Double> {
        val a = Math.toRadians(altDeg)
        val z = Math.toRadians(normalizeAz(azDeg))
        return Triple(sin(z) * cos(a), sin(a), -cos(z) * cos(a))
    }

    fun altOf(x: Double, y: Double, z: Double): Double {
        val len = sqrt(x * x + y * y + z * z)
        if (!len.isFinite() || len <= 1e-12) return Double.NaN
        return Math.toDegrees(asin((y / len).coerceIn(-1.0, 1.0)))
    }

    fun azOf(x: Double, y: Double, z: Double): Double {
        if (!x.isFinite() || !z.isFinite()) return Double.NaN
        return normalizeAz(Math.toDegrees(atan2(x, -z)))
    }
}

/**
 * 指向选中：在给定锥角内选角距最近的目标；两个目标彼此太近时返回歧义。
 *
 * 规则（顺序不可交换）：
 * 1. 输入无效 → Invalid；
 * 2. 射线高度 < 0 → BelowHorizon；
 * 3. 过滤地平线以下的目标（星表/轨迹可能带入瞬时低于 0 的点）；
 * 4. 锥内无目标 → NoTarget；
 * 5. 最近两个目标彼此角距 < ambiguityGapDeg → Ambiguous；
 * 6. 否则选最近的一个。
 */
object PointingSelector {
    fun select(
        azDeg: Double,
        altDeg: Double,
        targets: List<PointingTarget>,
        config: PointingConfig = PointingConfig(),
    ): PointingSelection {
        if (!azDeg.isFinite() || !altDeg.isFinite()) return PointingSelection.Invalid
        if (altDeg < 0.0) return PointingSelection.BelowHorizon

        val inside = ArrayList<Pair<PointingTarget, Double>>(targets.size)
        for (target in targets) {
            if (!target.altDeg.isFinite() || !target.azDeg.isFinite()) continue
            if (target.altDeg < 0.0) continue
            val sep = SkyAngles.separationDeg(azDeg, altDeg, target.azDeg, target.altDeg)
            if (!sep.isFinite() || sep > config.coneDeg) continue
            inside.add(target to sep)
        }
        if (inside.isEmpty()) return PointingSelection.NoTarget
        inside.sortBy { it.second }

        val best = inside[0]
        val second = inside.getOrNull(1)
        if (second != null) {
            val mutual = SkyAngles.separationDeg(
                best.first.azDeg, best.first.altDeg,
                second.first.azDeg, second.first.altDeg,
            )
            if (mutual.isFinite() && mutual < config.ambiguityGapDeg) {
                return PointingSelection.Ambiguous(
                    first = best.first,
                    second = second.first,
                    firstSeparationDeg = best.second,
                    secondSeparationDeg = second.second,
                    mutualSeparationDeg = mutual,
                )
            }
        }
        return PointingSelection.Selected(target = best.first, separationDeg = best.second)
    }
}
