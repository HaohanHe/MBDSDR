package com.mbdsdr.spatial

import com.mbdsdr.spatial.data.Dso
import com.mbdsdr.spatial.data.ObsTime
import com.mbdsdr.spatial.data.Site
import com.mbdsdr.spatial.data.Sky
import com.mbdsdr.spatial.data.SkyFormat
import com.mbdsdr.spatial.data.SpatialBundle
import com.mbdsdr.spatial.data.Spectrum
import com.mbdsdr.spatial.data.Star
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SkyFormatTest {

    private fun star(visible: Boolean? = true) = Star(
        name = "Sirius",
        raDeg = 101.287,
        decDeg = -16.716,
        mag = -1.46,
        altDeg = 30.0,
        azDeg = 120.0,
        visible = visible,
    )

    private fun dso(visible: Boolean? = true) = Dso(
        name = "TEST-DSO", nameEn = null, zhName = null, dsoType = "galaxy",
        raDeg = null, decDeg = null, mag = null, sizeArcmin = null,
        sizeMinorArcmin = null, axisRatio = null, positionAngleDeg = null,
        constellation = null, distancePc = null, altDeg = 30.0, azDeg = 0.0,
        visible = visible,
    )

    private fun bundle(
        stars: List<Star> = listOf(star()),
        dsos: List<Dso> = emptyList(),
        site: Site = Site(latDeg = 10.0, lonDeg = 20.0, altM = null, source = "gnss"),
        utc: String? = "2026-11-20T12:00:00Z",
    ) = SpatialBundle(
        schema = "mbdsdr.spatial/1",
        observationId = "obs-test",
        site = site,
        time = ObsTime(utc = utc, source = "gnss", precision = "s"),
        sky = Sky(
            stars = stars,
            passes = emptyList(),
            totalStars = stars.size,
            truncated = false,
            source = null,
            altazSource = null,
            altazRefraction = null,
            dso = dsos,
        ),
        spectrum = Spectrum(null, null, emptyList(), null, null, null),
        audio = emptyList(),
        timeline = emptyList(),
        evidence = null,
        blockers = emptyList(),
    )

    @Test
    fun visibleDsoWithoutStarsNeedsNoEmptyHint() {
        assertEquals(null, SkyFormat.emptyHint(bundle(stars = emptyList(), dsos = listOf(dso()))))
    }

    @Test
    fun nullBundleNeedsNoHint() {
        assertNull(SkyFormat.emptyHint(null))
    }

    @Test
    fun emptyStarTableSaysStarTableMissing() {
        assertEquals(
            "包里没有星表（导出时可能跳过了星星）",
            SkyFormat.emptyHint(bundle(stars = emptyList())),
        )
    }

    @Test
    fun missingSiteSaysCannotPlaceStars() {
        assertEquals(
            "不知道你在哪，无法把星放到头顶",
            SkyFormat.emptyHint(
                bundle(site = Site(latDeg = null, lonDeg = null, altM = null, source = "gnss")),
            ),
        )
    }

    @Test
    fun missingTimeSaysCannotPlaceStars() {
        assertEquals(
            "不知道观测时刻，无法把星放到头顶",
            SkyFormat.emptyHint(bundle(utc = null)),
        )
    }

    @Test
    fun noVisibleStarsSaysAllBelowHorizon() {
        assertEquals(
            "这次没有可见的星（都在地平线下）",
            SkyFormat.emptyHint(bundle(stars = listOf(star(visible = false)))),
        )
    }

    @Test
    fun visibleStarNeedsNoHint() {
        assertNull(SkyFormat.emptyHint(bundle()))
    }

    @Test
    fun unknownSiteWithVisibleStarsProducesNoRenderableContent() {
        val content = SkyFormat.renderableContent(
            bundle(site = Site(latDeg = null, lonDeg = null, altM = null, source = "gnss")),
        )

        assertTrue(content.stars.isEmpty())
        assertTrue(content.dsos.isEmpty())
    }

    @Test
    fun missingTimeWithVisibleStarsProducesNoRenderableContent() {
        val content = SkyFormat.renderableContent(bundle(utc = null))

        assertTrue(content.stars.isEmpty())
        assertTrue(content.dsos.isEmpty())
    }

    @Test
    fun unknownSiteWithVisibleDsoProducesNoRenderableContent() {
        val content = SkyFormat.renderableContent(
            bundle(
                stars = emptyList(),
                dsos = listOf(dso()),
                site = Site(latDeg = null, lonDeg = null, altM = null, source = "gnss"),
            ),
        )

        assertTrue(content.dsos.isEmpty())
    }

    @Test
    fun missingTimeWithVisibleDsoProducesNoRenderableContent() {
        val content = SkyFormat.renderableContent(
            bundle(stars = emptyList(), dsos = listOf(dso()), utc = null),
        )

        assertTrue(content.dsos.isEmpty())
    }

    @Test
    fun nullBundleCannotRenderSky() {
        assertTrue(!SkyFormat.canRenderSky(null))
        assertTrue(SkyFormat.renderableContent(null).stars.isEmpty())
        assertTrue(SkyFormat.renderableContent(null).dsos.isEmpty())
    }

    @Test
    fun knownSiteAndTimeKeepOnlyVisibleContent() {
        val content = SkyFormat.renderableContent(
            bundle(
                stars = listOf(star(visible = true), star(visible = false), star(visible = null)),
                dsos = listOf(dso(visible = true), dso(visible = false), dso(visible = null)),
            ),
        )

        assertTrue(SkyFormat.canRenderSky(bundle()))
        assertEquals(1, content.stars.size)
        assertEquals(true, content.stars.single().visible)
        assertEquals(listOf("TEST-DSO"), content.dsos.map { it.name })
    }

    @Test
    fun unknownSourceWithCoordinatesStillSaysUnknownSite() {
        val unknownSite = bundle(
            site = Site(latDeg = 10.0, lonDeg = 20.0, altM = null, source = "none"),
        )
        assertEquals(
            "不知道你在哪，无法把星放到头顶",
            SkyFormat.emptyHint(unknownSite),
        )
        assertTrue(SkyFormat.renderableContent(unknownSite).stars.isEmpty())
    }

    @Test
    fun incompleteOrNonFiniteSiteCannotRenderSky() {
        val invalidSites = listOf(
            Site(latDeg = null, lonDeg = 20.0, altM = null, source = "manual"),
            Site(latDeg = 10.0, lonDeg = null, altM = null, source = "gnss"),
            Site(latDeg = Double.NaN, lonDeg = 20.0, altM = null, source = "gnss"),
            Site(latDeg = 10.0, lonDeg = Double.POSITIVE_INFINITY, altM = null, source = "manual"),
            Site(latDeg = Double.NEGATIVE_INFINITY, lonDeg = 20.0, altM = null, source = "gnss"),
        )

        for (site in invalidSites) {
            val candidate = bundle(site = site)
            assertTrue(!SkyFormat.canRenderSky(candidate))
            assertTrue(SkyFormat.renderableContent(candidate).stars.isEmpty())
        }
    }

    @Test
    fun completeManualSiteCanRenderSky() {
        val candidate = bundle(
            site = Site(latDeg = 0.0, lonDeg = 0.0, altM = null, source = "manual"),
        )

        assertTrue(SkyFormat.canRenderSky(candidate))
        assertEquals(1, SkyFormat.renderableContent(candidate).stars.size)
    }

    @Test
    fun blankObservationTimeCannotRenderSky() {
        val candidate = bundle(stars = emptyList(), dsos = listOf(dso()), utc = "   ")

        assertTrue(!SkyFormat.canRenderSky(candidate))
        assertTrue(SkyFormat.renderableContent(candidate).dsos.isEmpty())
    }
}
