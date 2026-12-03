package com.mbdsdr.spatial

import com.mbdsdr.spatial.sky.BaseSky
import com.mbdsdr.spatial.sky.SkyOrientation
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * 沉浸天球的坐标契约：世界系 X=右、Y=上、Z=后；北在 -Z。
 * 这些是与 PICO Stage 旋转对接的唯一约定，写反会让星空整体镜像/颠倒。
 */
class SkyOrientationTest {

    private val eps = 1e-6

    @Test
    fun northHorizonIsMinusZEastIsPlusXZenithIsPlusY() {
        val north = SkyOrientation.worldDir(0.0, 0.0)
        assertEquals(0.0, north.x.toDouble(), eps)
        assertEquals(0.0, north.y.toDouble(), eps)
        assertEquals(-1.0, north.z.toDouble(), eps)

        val east = SkyOrientation.worldDir(90.0, 0.0)
        assertEquals(1.0, east.x.toDouble(), eps)
        assertEquals(0.0, east.y.toDouble(), eps)
        assertEquals(0.0, east.z.toDouble(), eps)

        val zenith = SkyOrientation.worldDir(321.0, 90.0)
        assertEquals(0.0, zenith.x.toDouble(), eps)
        assertEquals(1.0, zenith.y.toDouble(), eps)
        assertEquals(0.0, zenith.z.toDouble(), eps)
    }

    @Test
    fun atNorthPoleAltitudeEqualsDeclinationRegardlessOfTime() {
        // 极点几何：高度角恒等于赤纬，与恒星时/经度无关；时角公式写错会在这里露馅。
        for (unix in longArrayOf(0L, 1_700_000_000L, 1_800_000_000L)) {
            val (alt, _) = BaseSky.altAz(123.0, 45.0, 90.0, 0.0, unix)
            assertEquals(45.0, alt, 1e-9)
            val (south, _) = BaseSky.altAz(0.0, -89.0, 90.0, 0.0, unix)
            assertEquals(-89.0, south, 1e-9)
        }
    }

    @Test
    fun worldDirectionRoundTripsThroughEquatorialAndBack() {
        val unix = 1_700_000_000L
        val lat = 31.2
        val lon = 121.5
        for (az in doubleArrayOf(0.0, 37.0, 90.0, 180.0, 271.0)) {
            for (alt in doubleArrayOf(5.0, 30.0, 62.5)) {
                val (ra, dec) = SkyOrientation.eqFromWorld(
                    SkyOrientation.worldDir(az, alt), unix, lat, lon,
                )
                val (backAlt, backAz) = BaseSky.altAz(ra, dec, lat, lon, unix)
                // Vector3 是 Float，往返精度上限约 1e-6 度，阈值取 1e-4 度（≈0.36″）。
                assertEquals("az=$az alt=$alt", alt, backAlt, 1e-4)
                assertEquals("az=$az alt=$alt", az, backAz, 1e-4)
            }
        }
    }

    @Test
    fun gmstAtJ2000EpochMatchesStandardFormula() {
        // 2000-01-01 12:00:00 UTC（J2000 历元），GMST 标准值 280.46061837°。
        val unix = 946_728_000L
        assertEquals(280.46061837, BaseSky.gmstDeg(unix), 1e-9)
        assertEquals(100.46061837, BaseSky.lstDeg(unix, 180.0), 1e-9)
    }

    @Test
    fun worldVectorConvertsBackToAzAltForHandAim() {
        for (az in doubleArrayOf(0.0, 45.0, 123.0, 270.0, 359.0)) {
            for (alt in doubleArrayOf(-5.0, 0.0, 33.0, 88.0)) {
                val (backAlt, backAz) = SkyOrientation.azAltFromWorld(
                    SkyOrientation.worldDir(az, alt),
                )
                assertEquals("az=$az alt=$alt", alt, backAlt, 1e-4)
                assertEquals("az=$az alt=$alt", az, backAz, 1e-4)
            }
        }
    }
}
