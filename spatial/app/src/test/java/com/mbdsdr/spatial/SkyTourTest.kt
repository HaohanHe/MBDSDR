package com.mbdsdr.spatial

import com.mbdsdr.spatial.sky.SkyTour
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 今夜导览的纯选择逻辑：高度门槛、顺序、上限。 */
class SkyTourTest {

    private fun candidate(
        name: String,
        kind: String,
        alt: Double,
        mag: Double? = null,
        order: Int,
    ) = SkyTour.Candidate(
        name = name,
        zh = name,
        kind = kind,
        altDeg = alt,
        azDeg = 0.0,
        mag = mag,
        order = order,
    )

    @Test
    fun filtersBelowHorizonThresholds() {
        val stops = SkyTour.compose(
            listOf(
                candidate("moon-low", "月亮", 4.9, order = 0),
                candidate("moon-ok", "月亮", 5.0, order = 0),
                candidate("planet-low", "行星", 9.9, order = 10),
                candidate("planet-ok", "行星", 10.0, order = 10),
                candidate("star-low", "恒星", 19.9, mag = 0.5, order = 100),
                candidate("star-ok", "恒星", 20.0, mag = 0.5, order = 100),
            ),
        )
        assertEquals(listOf("moon-ok", "planet-ok", "star-ok"), stops.map { it.name })
    }

    @Test
    fun ordersMoonThenPlanetsThenStarsAndBreaksTiesByAltitude() {
        val stops = SkyTour.compose(
            listOf(
                candidate("star", "恒星", 30.0, mag = 0.5, order = 100),
                candidate("jupiter", "行星", 20.0, order = 11),
                candidate("moon", "月亮", 15.0, order = 0),
                candidate("venus", "行星", 12.0, order = 10),
                candidate("planet-high", "行星", 40.0, order = 10),
            ),
        )
        assertEquals(
            listOf("moon", "planet-high", "venus", "jupiter", "star"),
            stops.map { it.name },
        )
    }

    @Test
    fun brighterStarsComeFirstWithinSameOrder() {
        val stops = SkyTour.compose(
            listOf(
                candidate("faint", "恒星", 45.0, mag = 1.0, order = 120),
                candidate("bright", "恒星", 25.0, mag = 0.1, order = 102),
            ),
        )
        assertEquals(listOf("bright", "faint"), stops.map { it.name })
    }

    @Test
    fun capsAtMaxStopsAndRejectsNonPositive() {
        val many = (0 until 10).map {
            candidate("s$it", "恒星", 30.0, mag = 0.1, order = 100 + it)
        }
        assertEquals(4, SkyTour.compose(many, maxStops = 4).size)
        assertTrue(SkyTour.compose(many, maxStops = 0).isEmpty())
        assertTrue(SkyTour.compose(emptyList()).isEmpty())
    }

    @Test
    fun dropsNonFiniteAltitudeInsteadOfGuessing() {
        val stops = SkyTour.compose(
            listOf(candidate("bad", "恒星", Double.NaN, mag = 0.1, order = 100)),
        )
        assertTrue(stops.isEmpty())
    }

    @Test
    fun repositionMovesMoonAsTimeAdvancesWithoutChangingIdentity() {
        val stop = SkyTour.Stop("moon", "月亮", "月亮", 10.0, 90.0)
        val t0 = 1_796_000_000L
        val a = SkyTour.reposition(stop, t0, 43.77, 125.39)
        val b = SkyTour.reposition(stop, t0 + 6 * 3600, 43.77, 125.39)
        assertNotNull(a)
        assertNotNull(b)
        assertEquals("moon", a!!.name)
        assertEquals("月亮", a.kind)
        assertEquals("月亮", a.zh)
        assertTrue(
            "六小时后月亮方位/高度应变化，不能沿用旧坐标",
            kotlin.math.abs(a.altDeg - b!!.altDeg) > 1.0 ||
                kotlin.math.abs(a.azDeg - b.azDeg) > 1.0,
        )
    }

    @Test
    fun repositionResolvesPlanetByIdAndRejectsUnknown() {
        val jupiter = SkyTour.Stop("jupiter", "木星", "行星", 0.0, 0.0)
        val moved = SkyTour.reposition(jupiter, 1_796_000_000L, 43.77, 125.39)
        assertNotNull(moved)
        assertTrue(moved!!.altDeg.isFinite() && moved.azDeg.isFinite())
        val unknown = SkyTour.Stop("pluto", "冥王星", "行星", 0.0, 0.0)
        assertNull(SkyTour.reposition(unknown, 1_796_000_000L, 43.77, 125.39))
    }

    @Test
    fun repositionRejectsNonFiniteSiteAndMissingStarCatalog() {
        val moon = SkyTour.Stop("moon", "月亮", "月亮", 10.0, 90.0)
        assertNull(SkyTour.reposition(moon, 1_796_000_000L, Double.NaN, 125.39))
        assertNull(SkyTour.reposition(moon, 1_796_000_000L, 43.77, Double.NaN))
        // 单测没有 Context、星表未加载：宁可不给坐标，也不猜一颗星的位置。
        val star = SkyTour.Stop("sirius", "天狼", "恒星", 30.0, 120.0)
        assertNull(SkyTour.reposition(star, 1_796_000_000L, 43.77, 125.39))
    }
}
