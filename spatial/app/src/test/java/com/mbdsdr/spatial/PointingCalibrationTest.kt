package com.mbdsdr.spatial

import com.mbdsdr.spatial.sky.CalibrationStatus
import com.mbdsdr.spatial.sky.PointingCalibration
import com.mbdsdr.spatial.sky.PointingCalibrationMath
import com.mbdsdr.spatial.sky.SkyOrientation
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.acos
import kotlin.math.max
import kotlin.math.min

/**
 * 指向校准防线：stage 的 -Z 不是真北，注入 ±5° 偏航必须被校准压到 0.2° 内。
 *
 * 这里用纯数学注入 stage 偏航：真方位 A 在物理 stage 系里出现在 `A + yaw`。
 * 校准只观测一个已知真方位（北极星/正北），解出 `observedStageAz - trueAz`，
 * 之后所有目标方向都按同一残差旋转，残差应接近 0（阈值 0.2° 留浮点/量化余量）。
 */
class PointingCalibrationTest {

    private fun worldDir(az: Double, alt: Double, yaw: Double) =
        SkyOrientation.worldDirWithOffset(az, alt, yaw)

    private fun separationDeg(a: com.pico.spatial.core.math.Vector3, b: com.pico.spatial.core.math.Vector3): Double {
        val ax = a.x.toDouble(); val ay = a.y.toDouble(); val az = a.z.toDouble()
        val bx = b.x.toDouble(); val by = b.y.toDouble(); val bz = b.z.toDouble()
        val dot = (ax * bx + ay * by + az * bz).coerceIn(-1.0, 1.0)
        return Math.toDegrees(acos(dot))
    }

    @Test
    fun calibrationCancelsInjectedFiveDegreeStageYaw() {
        val targets = listOf(
            0.0 to 5.0,
            37.0 to 20.0,
            90.0 to 45.0,
            180.0 to 10.0,
            271.0 to 70.0,
        )
        for (injectedYaw in doubleArrayOf(+5.0, -5.0)) {
            // 用户对真北（0°）按下确认；物理 stage 观测到 0 + yaw。
            val referenceTrueAz = 0.0
            val observedStageAz = PointingCalibrationMath.normalize360(referenceTrueAz + injectedYaw)
            val solved = PointingCalibrationMath.solveYawOffset(referenceTrueAz, observedStageAz)
            assertEquals("注入 ${injectedYaw}° 应解出同号残差", injectedYaw, solved, 1e-9)

            for ((targetAz, targetAlt) in targets) {
                // 物理上该目标在 stage 系里的真实方向。
                val physical = worldDir(targetAz, targetAlt, injectedYaw)
                // 校准后系统渲染的方向。
                val rendered = worldDir(targetAz, targetAlt, solved)
                val residual = separationDeg(rendered, physical)
                assertTrue(
                    "注入 ${injectedYaw}° / 目标 az=$targetAz alt=$targetAlt 残差 $residual° 应 <0.2°",
                    residual < 0.2,
                )

                // 反向链路：从物理方向反解 stage 方位，再换算真方位，也应回到目标。
                val (altBack, stageAzBack) = SkyOrientation.stageAzAltFromWorld(physical)
                val trueAzBack = PointingCalibrationMath.trueAzForStageAz(stageAzBack, solved)
                val backResidual = angularSep(targetAz, targetAlt, trueAzBack, altBack)
                assertTrue(
                    "反向链路 注入 ${injectedYaw}° / az=$targetAz 残差 $backResidual° 应 <0.2°",
                    backResidual < 0.2,
                )
            }
        }
    }

    @Test
    fun solvesAcrossNorthOnShortestPath() {
        assertEquals(3.0, PointingCalibrationMath.solveYawOffset(359.0, 2.0), 1e-9)
        assertEquals(-3.0, PointingCalibrationMath.solveYawOffset(2.0, 359.0), 1e-9)
        assertEquals(0.0, PointingCalibrationMath.solveYawOffset(37.0, 37.0), 1e-9)
    }

    @Test
    fun calibrationExpiresOnStationChangeAndAge() {
        val now = 1_800_000_000L
        val cal = PointingCalibration(
            yawOffsetDeg = 5.0,
            stationLatDeg = 39.9,
            stationLonDeg = 116.4,
            calibratedAtUnix = now,
            referenceLabel = "正北",
        )
        assertEquals(
            CalibrationStatus.VALID,
            PointingCalibrationMath.status(cal, 39.9, 116.4, now),
        )
        assertEquals(
            CalibrationStatus.STATION_CHANGED,
            PointingCalibrationMath.status(cal, 39.92, 116.4, now),
        )
        assertEquals(
            CalibrationStatus.STATION_CHANGED,
            PointingCalibrationMath.status(cal, 39.9, 116.42, now),
        )
        assertEquals(
            CalibrationStatus.EXPIRED,
            PointingCalibrationMath.status(
                cal, 39.9, 116.4, now + PointingCalibrationMath.MAX_AGE_SECONDS + 1,
            ),
        )
        assertEquals(
            CalibrationStatus.STATION_CHANGED,
            PointingCalibrationMath.status(cal, Double.NaN, 116.4, now),
        )
        assertEquals(
            CalibrationStatus.NONE,
            PointingCalibrationMath.status(null, 39.9, 116.4, now),
        )
    }

    @Test
    fun zeroOffsetKeepsStageNorthAtMinusZ() {
        val north = worldDir(0.0, 0.0, 0.0)
        assertEquals(0.0, north.x.toDouble(), 1e-6)
        assertEquals(0.0, north.y.toDouble(), 1e-6)
        assertEquals(-1.0, north.z.toDouble(), 1e-6)

        // +5° 残差把「真北」映射到 stage 的 +5° 方位（即绕 +Y 顺时针 5°）。
        val compensated = worldDir(0.0, 0.0, 5.0)
        assertEquals(Math.sin(Math.toRadians(5.0)), compensated.x.toDouble(), 1e-6)
        assertEquals(0.0, compensated.y.toDouble(), 1e-6)
        assertEquals(-Math.cos(Math.toRadians(5.0)), compensated.z.toDouble(), 1e-6)
    }

    private fun angularSep(az1: Double, el1: Double, az2: Double, el2: Double): Double {
        val e1 = Math.toRadians(el1); val a1 = Math.toRadians(az1)
        val e2 = Math.toRadians(el2); val a2 = Math.toRadians(az2)
        val c = Math.sin(e1) * Math.sin(e2) +
            Math.cos(e1) * Math.cos(e2) * Math.cos(a1 - a2)
        return Math.toDegrees(acos(max(-1.0, min(1.0, c))))
    }
}
