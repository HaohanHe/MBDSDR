package com.mbdsdr.spatial

import com.mbdsdr.spatial.data.ObsTime
import com.mbdsdr.spatial.data.Site
import com.mbdsdr.spatial.data.Sky
import com.mbdsdr.spatial.data.SpatialBundle
import com.mbdsdr.spatial.data.Spectrum
import com.mbdsdr.spatial.data.StationFormat
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class StationFormatTest {

    private fun bundle(
        site: Site = Site(null, null, null, null),
        time: ObsTime = ObsTime(null, null, null),
        evidence: String? = null,
        blockers: List<String> = emptyList(),
    ) = SpatialBundle(
        schema = "mbdsdr.spatial/1",
        observationId = "obs-test",
        site = site,
        time = time,
        sky = Sky(emptyList(), emptyList(), 0, false, null, null, null),
        spectrum = Spectrum(null, null, emptyList(), null, null, null),
        audio = emptyList(),
        timeline = emptyList(),
        evidence = evidence,
        blockers = blockers,
    )

    @Test
    fun sourceLabelIsSharedByBundleAndAuthorityPaths() {
        assertEquals("GNSS", StationFormat.sourceLabel("gnss"))
        assertEquals("手填", StationFormat.sourceLabel("manual"))
        assertEquals("未知", StationFormat.sourceLabel("none"))
        assertEquals("未知", StationFormat.sourceLabel(null))
        assertEquals("未知", StationFormat.sourceLabel("  "))
        // 不认识的来源原样保留，不臆造归类。
        assertEquals("config", StationFormat.sourceLabel("config"))
    }

    @Test
    fun authorityLabelDowngradesGnssWithoutFix() {
        // GNSS 在线但没定位：坐标是上一次解留下的，只能写「未定位」。
        assertEquals(
            "权威端站址 · GNSS（未定位）",
            StationFormat.authorityLabel("gnss", gnssFix = false, stale = false),
        )
        assertEquals(
            "权威端站址 · GNSS（未定位） · 上次",
            StationFormat.authorityLabel("gnss", gnssFix = false, stale = true),
        )
        assertEquals(
            "权威端站址 · GNSS",
            StationFormat.authorityLabel("gnss", gnssFix = true, stale = false),
        )
        // 没取到 /status 时不额外加字，也不猜成已定位。
        assertEquals(
            "权威端站址 · GNSS",
            StationFormat.authorityLabel("gnss", gnssFix = null, stale = false),
        )
        // 手填/未知与 fix 无关：手填站址不会因为 GNSS 丢 fix 被写成未定位。
        assertEquals(
            "权威端站址 · 手填",
            StationFormat.authorityLabel("manual", gnssFix = false, stale = false),
        )
        assertEquals(
            "权威端站址 · 未知",
            StationFormat.authorityLabel(null, gnssFix = false, stale = false),
        )
    }

    @Test
    fun authorityLabelCarriesGnssFixAge() {
        // 已定位还要看「这个解多旧」：串口停出 NMEA 后 fix 仍为 true，年龄一直涨。
        assertEquals(
            "权威端站址 · GNSS · 刚刚定位",
            StationFormat.authorityLabel(
                "gnss", gnssFix = true, stale = false, fixAgeSeconds = 0.4),
        )
        assertEquals(
            "权威端站址 · GNSS · 定位 12 s 前",
            StationFormat.authorityLabel(
                "gnss", gnssFix = true, stale = false, fixAgeSeconds = 12.7),
        )
        assertEquals(
            "权威端站址 · GNSS · 定位 5 分钟前",
            StationFormat.authorityLabel(
                "gnss", gnssFix = true, stale = false, fixAgeSeconds = 317.0),
        )
        // 陈旧与年龄是两个维度，同时出现时两者都写。
        assertEquals(
            "权威端站址 · GNSS · 定位 5 分钟前 · 上次",
            StationFormat.authorityLabel(
                "gnss", gnssFix = true, stale = true, fixAgeSeconds = 317.0),
        )
        // 负数=权威端时钟回拨：照实说时刻异常，绝不写成「0 s 前」冒充新鲜。
        assertEquals(
            "权威端站址 · GNSS · 定位时刻异常（时钟回拨）",
            StationFormat.authorityLabel(
                "gnss", gnssFix = true, stale = false, fixAgeSeconds = -3.0),
        )
        // 缺值/NaN 不占位（老网关），也不猜成刚刚定位。
        assertEquals(
            "权威端站址 · GNSS",
            StationFormat.authorityLabel(
                "gnss", gnssFix = true, stale = false, fixAgeSeconds = null),
        )
        assertEquals(
            "权威端站址 · GNSS",
            StationFormat.authorityLabel(
                "gnss", gnssFix = true, stale = false,
                fixAgeSeconds = Double.NaN),
        )
        // 没定位时年龄无意义：只写「未定位」，不拼一个可能更旧的年龄。
        assertEquals(
            "权威端站址 · GNSS（未定位）",
            StationFormat.authorityLabel(
                "gnss", gnssFix = false, stale = false, fixAgeSeconds = 317.0),
        )
        // 手填站址不因传入年龄而多字。
        assertEquals(
            "权威端站址 · 手填",
            StationFormat.authorityLabel(
                "manual", gnssFix = true, stale = false, fixAgeSeconds = 12.0),
        )
    }

    @Test
    fun nullBundleIsHonestEmptyState() {
        val lines = StationFormat.lines(null)

        assertEquals("还没有加载观测包", lines.site)
        assertEquals("—", lines.time)
        assertEquals("—", lines.evidence)
        assertTrue(lines.blockers.isEmpty())
        assertFalse(lines.hasSite)
    }

    @Test
    fun unknownSourceNeverRendersZeroCoordinates() {
        val lines = StationFormat.lines(
            bundle(site = Site(latDeg = null, lonDeg = null, altM = null, source = "none")),
        )

        assertFalse(lines.hasSite)
        assertTrue(lines.site, lines.site.contains("不知道你在哪"))
        assertTrue(lines.site, lines.site.contains("来源：未知"))
        assertFalse(lines.site, lines.site.contains("none"))
        assertFalse(lines.site, lines.site.contains("0.0000"))
    }

    @Test
    fun unrecognizedSourceKeepsItsRealName() {
        val lines = StationFormat.lines(
            bundle(site = Site(latDeg = null, lonDeg = null, altM = null, source = "gps")),
        )

        assertTrue(lines.site, lines.site.contains("来源：gps"))
        assertFalse(lines.site, lines.site.contains("0.0000"))
    }

    @Test
    fun knownSourceWithoutCoordinatesIsStillUnknown() {
        val lines = StationFormat.lines(
            bundle(site = Site(latDeg = null, lonDeg = 20.0, altM = null, source = "gnss")),
        )

        assertFalse(lines.hasSite)
        assertTrue(lines.site, lines.site.contains("不知道你在哪"))
        assertFalse(lines.site, lines.site.contains("0.0000"))
    }

    @Test
    fun knownSiteFormatsFourDecimalsWithAltitudeAndSource() {
        val lines = StationFormat.lines(
            bundle(site = Site(latDeg = 10.0, lonDeg = 20.0, altM = 100.0, source = "gnss")),
        )

        assertTrue(lines.hasSite)
        assertEquals("10.0000, 20.0000 · 100 m（GNSS）", lines.site)
    }

    @Test
    fun knownSiteWithoutAltitudeOmitsAltitude() {
        val lines = StationFormat.lines(
            bundle(site = Site(latDeg = 10.0, lonDeg = 20.0, altM = null, source = "manual")),
        )

        assertTrue(lines.hasSite)
        assertEquals("10.0000, 20.0000（手填）", lines.site)
    }

    @Test
    fun missingTimeIsDashAndPartialTimeKeepsMissingSlot() {
        assertEquals("—", StationFormat.lines(bundle()).time)

        val partial = StationFormat.lines(
            bundle(time = ObsTime(utc = "2026-11-20T12:00:00+00:00", source = "system", precision = null)),
        )
        assertTrue(partial.time, partial.time.startsWith("2026-11-20T12:00:00+00:00"))
        assertTrue(partial.time, partial.time.endsWith("—"))
    }

    @Test
    fun evidenceAndBlockersPassThrough() {
        val blockers = listOf("没有可用站址（source=none）", "时间未授时")
        val lines = StationFormat.lines(
            bundle(evidence = "real_hw", blockers = blockers),
        )

        assertEquals("真实硬件采集（real_hw）", lines.evidence)
        assertEquals(blockers, lines.blockers)
    }

    @Test
    fun localGnssSourceIsKnownAndLabeled() {
        val lines = StationFormat.lines(
            bundle(site = Site(latDeg = 10.0, lonDeg = 20.0, altM = null, source = "gnss-local")),
        )

        assertTrue(lines.hasSite)
        assertEquals("10.0000, 20.0000（本地 GNSS 直插）", lines.site)
    }
}
