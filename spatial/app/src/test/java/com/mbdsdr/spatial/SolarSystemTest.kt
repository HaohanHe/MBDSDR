package com.mbdsdr.spatial

import com.mbdsdr.spatial.sky.SolarSystem
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * 低精度太阳/月亮：用 skyfield de421 的参考值钉住量级与坐标口径。
 * 太阳 0.05°；月亮只保留主项，容差 2.5°（诚实边界写在 SolarSystem 注释里）。
 */
class SolarSystemTest {

    private val j2000 = 946_728_000L          // 2000-01-01T12:00:00Z
    private val sample = 1_795_910_400L       // 2026-11-29T00:00:00Z

    @Test
    fun sunAtJ2000MatchesReference() {
        val (ra, dec) = SolarSystem.sunRaDec(j2000)
        assertEquals(281.2827, ra, 0.05)
        assertEquals(-23.0337, dec, 0.05)
    }

    @Test
    fun sunAtSampleDateMatchesReference() {
        val (ra, dec) = SolarSystem.sunRaDec(sample)
        assertEquals(244.5246, ra, 0.05)
        assertEquals(-21.3718, dec, 0.05)
    }

    @Test
    fun moonAtSampleDateIsWithinLowPrecisionBudget() {
        val (ra, dec) = SolarSystem.moonRaDec(sample)
        assertEquals(130.0267, ra, 2.5)
        assertEquals(19.8256, dec, 2.5)
    }

    @Test
    fun moonMovesForwardAboutThirteenDegreesPerDay() {
        val (ra0, _) = SolarSystem.moonRaDec(sample)
        val (ra1, _) = SolarSystem.moonRaDec(sample + 86400)
        var delta = ra1 - ra0
        if (delta < -180.0) delta += 360.0
        if (delta > 180.0) delta -= 360.0
        assertEquals(13.2, delta, 1.5)
    }

    @Test
    fun moonPhaseAtSampleDateMatchesReference() {
        // 2026-11-29T00:00Z：日月角距约 119.1°，照亮约 74.3%，亏凸月。
        val phase = SolarSystem.moonPhase(sample)
        assertEquals(0.743, phase.illumination, 0.03)
        assertFalse(phase.waxing)
        assertEquals("亏凸月", phase.zh)
    }

    @Test
    fun nearestBodyFindsSunAndRejectsFarAim() {        val (sunRa, sunDec) = SolarSystem.sunRaDec(sample)
        assertEquals("sun",
            SolarSystem.nearestBody(sunRa, sunDec, sample, 4.0)?.id)
        assertNull(SolarSystem.nearestBody(sunRa + 20.0, sunDec, sample, 4.0))
    }

    @Test
    fun planetsMatchReferenceWithinLowPrecisionBudget() {
        // skyfield de421 @ 2026-11-29T00:00Z，容差 1.5°（Schlyter 低精度）。
        val expected = mapOf(
            "mercury" to (226.853 to -15.718),
            "venus" to (205.061 to -9.147),
            "mars" to (153.675 to 13.300),
            "jupiter" to (148.840 to 13.487),
            "saturn" to (8.080 to 0.664),
        )
        val got = SolarSystem.planets(sample).associateBy { it.id }
        assertEquals(5, got.size)
        for ((id, pair) in expected) {
            val body = got[id] ?: error("缺 $id")
            assertEquals("$id RA", pair.first, body.raDeg, 1.5)
            assertEquals("$id Dec", pair.second, body.decDeg, 1.5)
        }
    }
}
