package com.mbdsdr.spatial.sky

import android.content.Context

/**
 * 一次「指向校准」的结果：stage 坐标系相对真北的偏航残差。
 *
 * 约定
 * ----
 * - 世界系（Stage）把 -Z 当北、+X 当东；开台时用户朝向由系统决定，**不是真北**。
 * - [yawOffsetDeg] = 观测到的 stage 方位 − 已知真方位。
 *   因此「真方位 → stage 方位」的映射是 `stageAz = trueAz + yawOffsetDeg`，
 *   反向是 `trueAz = stageAz − yawOffsetDeg`。
 * - 校准只解一个绕 +Y 的旋转自由度；横滚/俯仰由 PICO Stage 保证，不在本校准范围。
 *
 * 校准值带站址与时间：换站址或超过 [PointingCalibrationMath.MAX_AGE_SECONDS]
 * 就判失效，UI 必须显式提示并停止补偿，**不能静默沿用旧值**。
 */
data class PointingCalibration(
    val yawOffsetDeg: Double,
    val stationLatDeg: Double,
    val stationLonDeg: Double,
    val calibratedAtUnix: Long,
    val referenceLabel: String,
)

/** 校准值相对「当前站址/当前时刻」的可用性。 */
enum class CalibrationStatus { NONE, VALID, STATION_CHANGED, EXPIRED }

object PointingCalibrationMath {
    /** 超过这个年龄就不再自动沿用；头显 stage 可能在重新开台后重建。 */
    const val MAX_AGE_SECONDS = 24L * 3600L

    /**
     * 站址允许的漂移（度）。0.01° 约 1.1 km；GNSS 抖动远小于它，
     * 而换城市/换站点一定超过它。
     */
    const val STATION_TOLERANCE_DEG = 0.01

    fun normalize360(deg: Double): Double {
        if (!deg.isFinite()) return Double.NaN
        return ((deg % 360.0) + 360.0) % 360.0
    }

    /** 归一到 [-180, 180)，用于显示「偏了多少」。 */
    fun normalizeSigned(deg: Double): Double {
        if (!deg.isFinite()) return Double.NaN
        return ((deg + 180.0) % 360.0 + 360.0) % 360.0 - 180.0
    }

    /**
     * 由「已知真方位」与「用户指向时观测到的 stage 方位」解出偏航残差。
     * 观测到 +5° 说明 stage 的北比真北顺时针多转了 5°。
     */
    fun solveYawOffset(referenceTrueAzDeg: Double, observedStageAzDeg: Double): Double {
        if (!referenceTrueAzDeg.isFinite() || !observedStageAzDeg.isFinite()) {
            return Double.NaN
        }
        return normalizeSigned(observedStageAzDeg - referenceTrueAzDeg)
    }

    fun stageAzForTrueAz(trueAzDeg: Double, yawOffsetDeg: Double): Double =
        normalize360(trueAzDeg + yawOffsetDeg)

    fun trueAzForStageAz(stageAzDeg: Double, yawOffsetDeg: Double): Double =
        normalize360(stageAzDeg - yawOffsetDeg)

    /** 校准后，一个「真目标方位」在 stage 系里还差多少（正常应为 0）。 */
    fun residualDeg(
        calibration: PointingCalibration?,
        targetTrueAzDeg: Double,
        observedStageAzDeg: Double,
    ): Double {
        if (calibration == null) return Double.NaN
        val expectedStageAz = stageAzForTrueAz(targetTrueAzDeg, calibration.yawOffsetDeg)
        return normalizeSigned(observedStageAzDeg - expectedStageAz)
    }

    /**
     * 当前能否用这条校准。站址未知（NaN）时不下「有效」结论，按站址已变处理，
     * 让 UI 明确提示，而不是在 0,0 站址上继续用旧残差。
     */
    fun status(
        calibration: PointingCalibration?,
        stationLatDeg: Double,
        stationLonDeg: Double,
        nowUnix: Long,
    ): CalibrationStatus {
        if (calibration == null) return CalibrationStatus.NONE
        if (!calibration.yawOffsetDeg.isFinite()) return CalibrationStatus.NONE
        if (!stationLatDeg.isFinite() || !stationLonDeg.isFinite()) {
            return CalibrationStatus.STATION_CHANGED
        }
        if (Math.abs(calibration.stationLatDeg - stationLatDeg) > STATION_TOLERANCE_DEG ||
            Math.abs(normalizeSigned(calibration.stationLonDeg - stationLonDeg))
            > STATION_TOLERANCE_DEG
        ) {
            return CalibrationStatus.STATION_CHANGED
        }
        val age = (nowUnix - calibration.calibratedAtUnix).coerceAtLeast(0L)
        if (age > MAX_AGE_SECONDS) return CalibrationStatus.EXPIRED
        return CalibrationStatus.VALID
    }
}

/**
 * 进程内当前生效的 stage 偏航补偿。SkyOrientation 的每个世界方向映射都读它；
 * 未校准或校准失效时必须回到 0，避免「看起来校准过」的假象。
 */
object StageYaw {
    @Volatile
    var offsetDeg: Double = 0.0

    /** 安全读取：未校准、NaN/Inf 一律按 0，禁止把非有限值传进三角函数。 */
    fun safeOffsetDeg(): Double = if (offsetDeg.isFinite()) offsetDeg else 0.0
}

/** 校准值落盘；与网关配对一样只存非凭据数据。 */
interface PointingCalibrationStore {
    fun load(): PointingCalibration?
    fun save(calibration: PointingCalibration)
    fun clear()
}

class SharedPrefsPointingCalibrationStore(context: Context) : PointingCalibrationStore {
    private val prefs = context.applicationContext
        .getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    override fun load(): PointingCalibration? {
        val rawOffset = prefs.getString(KEY_OFFSET, null) ?: return null
        val rawLat = prefs.getString(KEY_LAT, null) ?: return null
        val rawLon = prefs.getString(KEY_LON, null) ?: return null
        val offset = rawOffset.toDoubleOrNull() ?: return null
        val lat = rawLat.toDoubleOrNull() ?: return null
        val lon = rawLon.toDoubleOrNull() ?: return null
        if (!offset.isFinite() || !lat.isFinite() || !lon.isFinite()) return null
        return PointingCalibration(
            yawOffsetDeg = offset,
            stationLatDeg = lat,
            stationLonDeg = lon,
            calibratedAtUnix = prefs.getLong(KEY_AT, 0L),
            referenceLabel = prefs.getString(KEY_REFERENCE, "").orEmpty(),
        )
    }

    override fun save(calibration: PointingCalibration) {
        prefs.edit()
            .putString(KEY_OFFSET, calibration.yawOffsetDeg.toString())
            .putString(KEY_LAT, calibration.stationLatDeg.toString())
            .putString(KEY_LON, calibration.stationLonDeg.toString())
            .putLong(KEY_AT, calibration.calibratedAtUnix)
            .putString(KEY_REFERENCE, calibration.referenceLabel)
            .apply()
    }

    override fun clear() {
        prefs.edit().clear().apply()
    }

    private companion object {
        const val PREFS_NAME = "mbdsdr_pointing_calibration"
        const val KEY_OFFSET = "yaw_offset_deg"
        const val KEY_LAT = "station_lat_deg"
        const val KEY_LON = "station_lon_deg"
        const val KEY_AT = "calibrated_at_unix"
        const val KEY_REFERENCE = "reference"
    }
}
