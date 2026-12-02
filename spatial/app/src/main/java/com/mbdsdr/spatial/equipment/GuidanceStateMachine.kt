package com.mbdsdr.spatial.equipment

/** 设备自身报告的状态（不是几何对准结论）。 */
enum class DeviceState { IDLE, SLEWING, LOCKED, LOST, OFFLINE, UNKNOWN }

/** 空间指引状态机（design 2.11）的输出相位。 */
enum class GuidancePhase {
    NO_TARGET,
    TARGET_OFFLINE,
    POSE_UNKNOWN,
    POINTING,
    ALIGNED,
    LOST,
    DEVICE_LOCK_GEOMETRY_OFFSET,
}

/** 线性 RGBA，避免把 Android Color 带进纯函数与单测。 */
data class Rgba(val r: Float, val g: Float, val b: Float, val a: Float)

/**
 * 状态色的唯一来源（design 2.10 / 3.2）。
 *
 * 只上环/灯，不给整台设备染色；失锁用诚实金，不用红色；红色只留给故障/过载，
 * 本模块不产生红色。
 */
object EquipmentStatusColors {
    val Cyan = Rgba(0.349f, 0.890f, 1.000f, 1.0f)     // #59E3FF
    val Rose = Rgba(1.000f, 0.561f, 0.694f, 1.0f)     // #FF8FB1
    val Gold = Rgba(0.961f, 0.780f, 0.416f, 1.0f)     // #F5C76A
    val Gray = Rgba(0.420f, 0.447f, 0.502f, 1.0f)     // #6B7280

    fun forDeviceState(state: DeviceState): Rgba = when (state) {
        DeviceState.IDLE -> Cyan.copy(a = 0.6f)
        DeviceState.SLEWING, DeviceState.LOCKED -> Cyan
        DeviceState.LOST -> Gold
        DeviceState.OFFLINE, DeviceState.UNKNOWN -> Gray
    }

    fun forGuidancePhase(phase: GuidancePhase): Rgba = when (phase) {
        GuidancePhase.NO_TARGET -> Gray.copy(a = 0.35f)
        GuidancePhase.TARGET_OFFLINE -> Gray
        GuidancePhase.POSE_UNKNOWN -> Gray
        GuidancePhase.POINTING -> Rose
        GuidancePhase.ALIGNED -> Cyan
        GuidancePhase.LOST -> Gold
        GuidancePhase.DEVICE_LOCK_GEOMETRY_OFFSET -> Cyan
    }
}

/** 两轴云台一步转动后的结果。 */
data class MountStep(
    val azDeg: Double,
    val altDeg: Double,
    val state: DeviceState,
    /** 是否已进入容差（仅几何到位，不代表设备已锁定）。 */
    val arrived: Boolean,
    /** 当前指向与目标的夹角；无目标时为 null。 */
    val errorDeg: Double?,
)

/**
 * 两轴云台的转动模拟：纯函数式步进。
 *
 * 这是“设备报告状态”的替身：没有真机时，用角速度与到位判定得到一个可解释的
 * `IDLE/SLEWING/LOCKED/LOST`。设备锁定与几何对准仍是两件事，调用方要把
 * [GuidanceStateMachine] 的 `ALIGNED` 与这里的 `LOCKED` 分开显示。
 */
class MountMotion(
    private val maxRateDegPerSec: Double = 12.0,
    private val settleToleranceDeg: Double = 0.3,
) {
    var azDeg: Double = 0.0
        private set
    var altDeg: Double = 0.0
        private set

    fun reset(azDeg: Double = 0.0, altDeg: Double = 0.0) {
        this.azDeg = normalizeAzimuth(azDeg)
        this.altDeg = altDeg.coerceIn(-10.0, 90.0)
    }

    fun step(targetAzDeg: Double?, targetAltDeg: Double?, dtMs: Long, offline: Boolean = false): MountStep {
        if (offline) {
            return MountStep(azDeg, altDeg, DeviceState.OFFLINE, arrived = false, errorDeg = null)
        }
        if (targetAzDeg == null || targetAltDeg == null ||
            !targetAzDeg.isFinite() || !targetAltDeg.isFinite()
        ) {
            return MountStep(azDeg, altDeg, DeviceState.IDLE, arrived = false, errorDeg = null)
        }
        if (targetAltDeg < -1.0) {
            return MountStep(azDeg, altDeg, DeviceState.LOST, arrived = false, errorDeg = null)
        }
        val dt = (dtMs.coerceIn(0L, 1_000L) / 1000.0)
        val maxStep = maxRateDegPerSec * dt
        val dAz = shortestAzDeltaDeg(azDeg, targetAzDeg)
        val dAlt = targetAltDeg - altDeg
        azDeg = normalizeAzimuth(azDeg + dAz.coerceIn(-maxStep, maxStep))
        altDeg = (altDeg + dAlt.coerceIn(-maxStep, maxStep)).coerceIn(-10.0, 90.0)
        val error = angularSeparationDeg(worldDirection(azDeg, altDeg), worldDirection(targetAzDeg, targetAltDeg))
        val arrived = error != null && error <= settleToleranceDeg
        return MountStep(
            azDeg = azDeg,
            altDeg = altDeg,
            state = if (arrived) DeviceState.LOCKED else DeviceState.SLEWING,
            arrived = arrived,
            errorDeg = error,
        )
    }

    private fun normalizeAzimuth(value: Double): Double = ((value % 360.0) + 360.0) % 360.0
}

/** 指引状态机一次采样；所有时间都是单调毫秒。 */
data class GuidanceSample(
    val nowMs: Long,
    val targetAzDeg: Double?,
    val targetAltDeg: Double?,
    val poseAzDeg: Double?,
    val poseAltDeg: Double?,
    val poseAtMs: Long,
    val toleranceDeg: Double?,
    val deviceState: DeviceState,
    val deviceStateAtMs: Long,
)

data class GuidanceDecision(
    val phase: GuidancePhase,
    /** 几何误差（度）；方向/容差未知时为 null，不写 0。 */
    val errorDeg: Double?,
    /** 归一化误差 e = error / max(tolerance, 0.05)。 */
    val normalizedError: Double?,
    val reason: String?,
    val label: String,
)

/**
 * 空间指引状态机（design 2.11）。
 *
 * 硬规则：
 * - 设备 `LOCKED` 不能推导 `ALIGNED`；必须几何误差 ≤ 容差并保持 300 ms。
 * - 几何 `ALIGNED` 不能推导设备 `LOCKED`；文字写“已对准 · 设备未锁定”。
 * - 设备 `LOCKED` 且归一化误差 > 1.0：立即返回 `DEVICE_LOCK_GEOMETRY_OFFSET`，
 *   不进入 1.25× 滞后带、不等待 200 ms（几何偏移是故障，不是抖动）。
 * - 设备非 `LOCKED` 时，1.0 < e ≤ 1.25 仍保持 `ALIGNED`（滞后带）；
 *   e > 1.25 持续 200 ms 才失锁。
 * - 容差为 null 时永不进入 `ALIGNED`，只写“方向指引（无精度指标）”。
 * - 姿态/target/设备数据陈旧时退出 `ALIGNED`，不沿用上一次结论。
 */
class GuidanceStateMachine(
    private val alignHoldMs: Long = 300,
    private val breakHoldMs: Long = 200,
    private val poseStaleMs: Long = 200,
    private val targetStaleMs: Long = 2_000,
    private val deviceStaleMs: Long = 2_000,
) {
    private var alignedSinceMs: Long? = null
    private var misalignedSinceMs: Long? = null
    private var alignedLatched = false
    private var lostLatched = false

    fun reset() {
        alignedSinceMs = null
        misalignedSinceMs = null
        alignedLatched = false
        lostLatched = false
    }

    fun update(sample: GuidanceSample): GuidanceDecision {
        val targetAz = sample.targetAzDeg
        val targetAlt = sample.targetAltDeg
        if (targetAz == null || targetAlt == null || !targetAz.isFinite() || !targetAlt.isFinite()) {
            reset()
            return dec(GuidancePhase.NO_TARGET, null, null, null, "未选目标")
        }
        if (sample.deviceState == DeviceState.OFFLINE ||
            sample.nowMs - sample.deviceStateAtMs > deviceStaleMs
        ) {
            reset()
            return dec(GuidancePhase.TARGET_OFFLINE, null, null, "设备离线或数据过期", "离线 · 数据过期")
        }
        val poseAz = sample.poseAzDeg
        val poseAlt = sample.poseAltDeg
        if (poseAz == null || poseAlt == null || !poseAz.isFinite() || !poseAlt.isFinite() ||
            sample.nowMs - sample.poseAtMs > poseStaleMs
        ) {
            reset()
            return dec(GuidancePhase.POSE_UNKNOWN, null, null, "姿态未知或过期", "姿态未知，无法判断对准")
        }
        if (sample.deviceState == DeviceState.LOST) {
            reset()
            return dec(GuidancePhase.LOST, null, null, "设备报告失锁", "失锁 · 设备未响应")
        }
        if (targetAlt < -1.0) {
            reset()
            return dec(GuidancePhase.LOST, null, null, "目标低于地平线", "失锁 · 目标低于地平线")
        }
        val error = angularSeparationDeg(
            worldDirection(poseAz, poseAlt),
            worldDirection(targetAz, targetAlt),
        ) ?: return dec(GuidancePhase.POSE_UNKNOWN, null, null, "姿态未知", "姿态未知，无法判断对准")
        val tolerance = sample.toleranceDeg
        if (tolerance == null || !tolerance.isFinite() || tolerance <= 0.0) {
            reset()
            return dec(GuidancePhase.POINTING, error, null, "无精度指标", "方向指引（无精度指标）· 还差 ${fmt(error)}°")
        }
        val normalized = error / tolerance.coerceAtLeast(0.05)
        if (sample.deviceState == DeviceState.LOCKED && normalized > 1.0) {
            alignedSinceMs = null
            misalignedSinceMs = null
            lostLatched = false
            return dec(
                GuidancePhase.DEVICE_LOCK_GEOMETRY_OFFSET,
                error,
                normalized,
                "设备已锁定但几何误差超差",
                "云台锁定 · 几何偏差 ${fmt(error)}°（检查标定）",
            )
        }
        if (normalized <= 1.0) {
            lostLatched = false
            misalignedSinceMs = null
            if (alignedSinceMs == null) alignedSinceMs = sample.nowMs
            if (sample.nowMs - (alignedSinceMs ?: sample.nowMs) < alignHoldMs) {
                return dec(GuidancePhase.POINTING, error, normalized, "进入容差，等待稳定",
                    "指向中 · 还差 ${fmt(error)}°")
            }
            val label = if (sample.deviceState == DeviceState.LOCKED) {
                "已对准 · 云台锁定（±${fmt(tolerance ?: 0.0)}°）"
            } else {
                "已对准 · 设备未锁定（±${fmt(tolerance ?: 0.0)}°）"
            }
            alignedLatched = true
            return dec(GuidancePhase.ALIGNED, error, normalized, null, label)
        }
        alignedSinceMs = null
        if (lostLatched) {
            return dec(GuidancePhase.LOST, error, normalized, "曾对准后偏离",
                "失锁 · 几何偏差 ${fmt(error)}°")
        }
        if (normalized > 1.25) {
            if (misalignedSinceMs == null) misalignedSinceMs = sample.nowMs
            if (sample.nowMs - (misalignedSinceMs ?: sample.nowMs) >= breakHoldMs) {
                alignedLatched = false
                lostLatched = true
                return dec(GuidancePhase.LOST, error, normalized, "曾对准后偏离",
                    "失锁 · 几何偏差 ${fmt(error)}°")
            }
        } else {
            // 1.0 < e <= 1.25 是滞后带：已经对准就继续保持，避免来回跳变。
            misalignedSinceMs = null
            if (alignedLatched) {
                val label = if (sample.deviceState == DeviceState.LOCKED) {
                    "已对准 · 云台锁定（±${fmt(tolerance ?: 0.0)}°）"
                } else {
                    "已对准 · 设备未锁定（±${fmt(tolerance ?: 0.0)}°）"
                }
                return dec(GuidancePhase.ALIGNED, error, normalized, null, label)
            }
        }
        return dec(GuidancePhase.POINTING, error, normalized, "指向意图存在",
            "指向中 · 还差 ${fmt(error)}°")
    }

    private fun dec(
        phase: GuidancePhase,
        errorDeg: Double?,
        normalized: Double?,
        reason: String?,
        label: String,
    ) = GuidanceDecision(phase, errorDeg, normalized, reason, label)

    private fun fmt(value: Double): String = String.format(java.util.Locale.US, "%.1f", value)
}
