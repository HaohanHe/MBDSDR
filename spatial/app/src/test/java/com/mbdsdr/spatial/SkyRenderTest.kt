package com.mbdsdr.spatial

import com.mbdsdr.spatial.data.Dso
import com.mbdsdr.spatial.data.Star
import com.mbdsdr.spatial.sky.SkyRender
import com.mbdsdr.spatial.sky.countText
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class SkyRenderTest {

    private fun dso(
        name: String = "TEST-DSO",
        type: String? = "galaxy",
        visible: Boolean? = true,
        altDeg: Double? = 45.0,
        azDeg: Double? = 0.0,
    ) = Dso(
        name = name,
        nameEn = null,
        zhName = null,
        dsoType = type,
        raDeg = null,
        decDeg = null,
        mag = null,
        sizeArcmin = null,
        sizeMinorArcmin = null,
        axisRatio = null,
        positionAngleDeg = null,
        constellation = null,
        distancePc = null,
        altDeg = altDeg,
        azDeg = azDeg,
        visible = visible,
    )

    private fun star(
        name: String? = null,
        mag: Double? = 1.0,
        altDeg: Double? = 45.0,
        azDeg: Double? = 0.0,
    ) = Star(
        name = name,
        raDeg = null,
        decDeg = null,
        mag = mag,
        altDeg = altDeg,
        azDeg = azDeg,
        visible = null,
    )

    @Test
    fun sixDsoTypesGetDistinctSymbolsAtProjectedPositions() {
        val types = listOf(
            "galaxy", "nebula", "cluster", "supernova_remnant",
            "cluster_nebula", "double_star",
        )
        val markers = SkyRender.planDsos(
            types.mapIndexed { index, type ->
                dso(name = type, type = type, altDeg = 20.0 + index * 5.0)
            },
            400,
            300,
        )

        assertEquals(types, markers.map { it.dsoType })
        assertEquals(6, markers.map { it.symbol }.toSet().size)
        assertEquals(200f, markers[0].x, 0.01f)
        assertTrue(markers[0].y < 150f)
        assertTrue(markers.all { it.radiusPx > 0f })
    }

    @Test
    fun dsoPlannerSkipsUnknownVisibilityAndInvalidGeometry() {
        val markers = SkyRender.planDsos(
            listOf(
                dso(name = "below", visible = false),
                dso(name = "unknown", visible = null),
                dso(name = "no-alt", altDeg = null),
                dso(name = "no-az", azDeg = null),
                dso(name = "bad-alt", altDeg = Double.NaN),
                dso(name = "known-type", type = "not-a-type"),
            ),
            400,
            300,
        )

        assertEquals(listOf("known-type"), markers.map { it.name })
        assertEquals("?", markers.single().symbol)
        assertTrue(SkyRender.planDsos(listOf(dso()), 0, 300).isEmpty())
    }

    @Test
    fun countLabelDistinguishesCatalogEntriesFromDrawnObjects() {
        assertEquals(
            "包内标记可见 2/117 颗（已按星等截断） · 深空目录 3",
            countText(shown = 2, totalStars = 117, truncated = true, dsoCount = 3),
        )
        assertEquals(
            "包内标记可见 0/117 颗",
            countText(shown = 0, totalStars = 117, truncated = false, dsoCount = 0),
        )
    }

    @Test
    fun emptyInputPlansNothing() {
        assertTrue(SkyRender.plan(emptyList(), 400, 300).isEmpty())
    }

    @Test
    fun zenithLandsAtCanvasCenter() {
        val dots = SkyRender.plan(listOf(star(altDeg = 90.0, azDeg = 0.0)), 400, 300)
        assertEquals(1, dots.size)
        assertEquals(200f, dots[0].x, 0.01f)
        assertEquals(150f, dots[0].y, 0.01f)
    }

    @Test
    fun northIsUpAndEastIsRight() {
        val north = SkyRender.plan(listOf(star(altDeg = 0.0, azDeg = 0.0)), 400, 300)[0]
        assertEquals(200f, north.x, 0.01f)
        assertTrue(north.y < 150f)

        val east = SkyRender.plan(listOf(star(altDeg = 0.0, azDeg = 90.0)), 400, 300)[0]
        assertTrue(east.x > 200f)
        assertEquals(150f, east.y, 0.01f)
    }

    @Test
    fun brighterMagnitudeGetsLargerRadiusAndMissingMagnitudeUsesMinimum() {
        val bright = SkyRender.plan(listOf(star(mag = -1.0)), 400, 300)[0]
        val faint = SkyRender.plan(listOf(star(mag = 5.0)), 400, 300)[0]
        val unknown = SkyRender.plan(listOf(star(mag = null)), 400, 300)[0]

        assertTrue(bright.radiusPx > faint.radiusPx)
        assertEquals(1.5f, unknown.radiusPx, 0.0f)
    }

    @Test
    fun invalidStarsAreSkippedWithoutThrowing() {
        val dots = SkyRender.plan(
            listOf(
                star(mag = 1.0, altDeg = null, azDeg = 0.0),
                star(mag = 1.0, altDeg = 30.0, azDeg = null),
                star(mag = Double.NaN, altDeg = 30.0, azDeg = 0.0),
                star(mag = 1.0, altDeg = -10.0, azDeg = 0.0),
                star(name = "valid", mag = 2.0, altDeg = 30.0, azDeg = 180.0),
            ),
            400,
            300,
        )
        assertEquals(1, dots.size)
        assertEquals("valid", dots[0].star.name)

        assertTrue(
            SkyRender.plan(
                listOf(
                    star(altDeg = null),
                    star(azDeg = null),
                    star(mag = Double.POSITIVE_INFINITY),
                    star(altDeg = -1.0),
                ),
                400,
                300,
            ).isEmpty()
        )
    }

    @Test
    fun outputOrderMatchesInputOrder() {
        val dots = SkyRender.plan(
            listOf(
                star(name = "a", altDeg = 10.0, azDeg = 0.0),
                star(name = "b", altDeg = 20.0, azDeg = 90.0),
                star(name = "c", altDeg = 30.0, azDeg = 180.0),
            ),
            400,
            300,
        )
        assertEquals(listOf("a", "b", "c"), dots.map { it.star.name })
    }
}
