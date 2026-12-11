package com.mbdsdr.spatial

import com.google.gson.JsonParser
import com.mbdsdr.spatial.net.GatewayFormat
import com.mbdsdr.spatial.net.PassTrack
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** `/passes` 的结构化消费：只挑还能追的过境，缺 AOS 方位不硬凑方向。 */
class PassTargetTest {

    private fun json(body: String) = JsonParser.parseString(body).asJsonObject

    @Test
    fun picksEarliestUpcomingPassWithAosAzimuth() {
        val payload = json(
            """
            {"schema":"mbdsdr.sat-passes/1","passes":[
              {"name":"ISS","rise_unix":1000,"peak_unix":1200,"rise_az_deg":10.0,"max_alt_deg":60.0},
              {"name":"NOAA 19","rise_unix":900,"peak_unix":980,"rise_az_deg":123.4,"max_alt_deg":48.2}
            ]}
            """,
        )
        val target = GatewayFormat.nextPass(payload, nowUnix = 800)
        assertEquals("NOAA 19", target?.name)
        assertEquals(900L, target?.riseUnix)
        assertEquals(123.4, target?.riseAzDeg ?: 0.0, 1e-9)
        assertEquals(48.2, target?.maxAltDeg ?: 0.0, 1e-9)
    }

    @Test
    fun skipsPassesWhosePeakAlreadyPassed() {
        val payload = json(
            """
            {"passes":[
              {"name":"OLD","rise_unix":100,"peak_unix":200,"rise_az_deg":10.0,"max_alt_deg":30.0}
            ]}
            """,
        )
        assertNull(GatewayFormat.nextPass(payload, nowUnix = 400))
    }

    @Test
    fun keepsPassUntilLosNotJustPeak() {
        val payload = json(
            """
            {"passes":[
              {"name":"STILL UP","rise_unix":1000,"peak_unix":1100,"set_unix":1300,
               "rise_az_deg":10.0,"max_alt_deg":30.0},
              {"name":"GONE","rise_unix":200,"peak_unix":300,"set_unix":400,
               "rise_az_deg":10.0,"max_alt_deg":30.0}
            ]}
            """,
        )
        // 1160 = 已过峰值 60 s，但离 LOS 还有两分钟：跟到一半的过境不能消失。
        assertEquals(
            listOf("STILL UP"),
            GatewayFormat.passTargets(payload, nowUnix = 1160).map { it.name },
        )
        // 1400 = 过 LOS 已 100 s（超出 60 s 容差）：这次才是真的走了。
        assertTrue(GatewayFormat.passTargets(payload, nowUnix = 1400).isEmpty())
    }

    @Test
    fun missingAosAzimuthIsNotGuessed() {
        val payload = json(
            """
            {"passes":[
              {"name":"NO AZ","rise_unix":1000,"peak_unix":1200,"max_alt_deg":60.0}
            ]}
            """,
        )
        assertNull(GatewayFormat.nextPass(payload, nowUnix = 800))
    }

    @Test
    fun emptyOrMissingPassesReturnNull() {
        assertNull(GatewayFormat.nextPass(json("""{"passes":[]}"""), 0))
        assertNull(GatewayFormat.nextPass(json("""{}"""), 0))
    }

    @Test
    fun carriesDownlinkFrequencyWhenCatalogHasIt() {
        val payload = json(
            """
            {"passes":[
              {"name":"ISS (ZARYA)","rise_unix":1000,"peak_unix":1200,
               "rise_az_deg":45.0,"max_alt_deg":62.0,
               "downlink_hz":145800000.0,"downlink_mode":"nfm"}
            ]}
            """,
        )
        val target = GatewayFormat.nextPass(payload, nowUnix = 800)
        assertEquals(145_800_000.0, target?.downlinkHz ?: 0.0, 1e-9)
        assertEquals("nfm", target?.downlinkMode)
    }

    @Test
    fun missingDownlinkStaysNullInsteadOfGuessing() {
        val payload = json(
            """
            {"passes":[
              {"name":"UNKNOWN SAT","rise_unix":1000,"peak_unix":1200,
               "rise_az_deg":45.0,"max_alt_deg":62.0}
            ]}
            """,
        )
        val target = GatewayFormat.nextPass(payload, nowUnix = 800)
        assertNull(target?.downlinkHz)
        assertEquals("", target?.downlinkMode)
    }

    @Test
    fun trackIsParsedSortedAndInterpolatedAcrossNorth() {
        val payload = json(
            """
            {"passes":[
              {"name":"ISS (ZARYA)","rise_unix":1000,"peak_unix":1100,
               "rise_az_deg":350.0,"max_alt_deg":60.0,
               "track":[
                 {"unix":1020,"az":10.0,"el":30.0},
                 {"unix":1000,"az":350.0,"el":10.0}
               ]}
            ]}
            """,
        )
        val target = GatewayFormat.nextPass(payload, nowUnix = 800)!!
        assertEquals(listOf(1000L, 1020L), target.track.map { it.unix })
        val mid = PassTrack.pointAt(target.track, 1010L)!!
        // 球面插值：350°/10° → 10°/30° 走大圆，跨 0° 不是 180°；
        // 两端高度不同，所以中点略偏 359.35°、高度 20.28°（不是 az/el 线性的 0°/20°）。
        assertEquals(359.3517, mid.first, 1e-3)
        assertEquals(20.2824, mid.second, 1e-3)
        // 超出首尾夹到端点，不外推。
        assertEquals(350.0, PassTrack.pointAt(target.track, 900L)!!.first, 1e-9)
        assertEquals(10.0, PassTrack.pointAt(target.track, 1200L)!!.first, 1e-9)
        assertNull(PassTrack.pointAt(emptyList(), 1000L))
    }

    @Test
    fun dopplerInterpolatesRangeRateAndKeepsPhysicalSign() {
        val payload = json(
            """
            {"passes":[
              {"name":"ISS (ZARYA)","rise_unix":1000,"peak_unix":1100,
               "rise_az_deg":10.0,"max_alt_deg":60.0,"downlink_hz":145800000.0,
               "track":[
                 {"unix":1000,"az":10.0,"el":10.0,"range_rate_km_s":-6.0},
                 {"unix":1100,"az":90.0,"el":60.0,"range_rate_km_s":0.0},
                 {"unix":1200,"az":170.0,"el":10.0,"range_rate_km_s":6.0}
               ]}
            ]}
            """,
        )
        val target = GatewayFormat.nextPass(payload, nowUnix = 800)!!
        assertEquals(-6.0, target.track.first().rangeRateKmS ?: 0.0, 1e-9)
        assertEquals(-3.0, PassTrack.rangeRateAt(target.track, 1050L) ?: 0.0, 1e-9)
        // AOS 接近 → 正多普勒；LOS 远离 → 负多普勒；中天附近过零。
        assertTrue((PassTrack.dopplerHz(target.track, 1000L, 145_800_000.0) ?: 0.0) > 0.0)
        assertTrue((PassTrack.dopplerHz(target.track, 1200L, 145_800_000.0) ?: 0.0) < 0.0)
        assertEquals(0.0, PassTrack.dopplerHz(target.track, 1100L, 145_800_000.0) ?: 1.0, 1e-9)
        assertNull(PassTrack.dopplerHz(target.track, 1000L, 0.0))
    }

    @Test
    fun missingRangeRateMeansUnknownDoppler() {
        val payload = json(
            """
            {"passes":[
              {"name":"NO RR","rise_unix":1000,"peak_unix":1100,
               "rise_az_deg":10.0,"max_alt_deg":60.0,"downlink_hz":145800000.0,
               "track":[{"unix":1000,"az":10.0,"el":10.0}]}
            ]}
            """,
        )
        val target = GatewayFormat.nextPass(payload, nowUnix = 800)!!
        assertNull(target.track.first().rangeRateKmS)
        assertNull(PassTrack.rangeRateAt(target.track, 1000L))
        assertNull(PassTrack.dopplerHz(target.track, 1000L, 145_800_000.0))
    }

    @Test
    fun passTargetsListsUpcomingInRiseOrderAndHonoursLimit() {
        val payload = json(
            """
            {"passes":[
              {"name":"B","rise_unix":2000,"peak_unix":2100,"rise_az_deg":10.0,"max_alt_deg":30.0},
              {"name":"OLD","rise_unix":100,"peak_unix":200,"rise_az_deg":10.0,"max_alt_deg":30.0},
              {"name":"A","rise_unix":1500,"peak_unix":1600,"rise_az_deg":20.0,"max_alt_deg":40.0},
              {"name":"NOAZ","rise_unix":1200,"peak_unix":1300,"max_alt_deg":40.0}
            ]}
            """,
        )
        assertEquals(listOf("A", "B"), GatewayFormat.passTargets(payload, nowUnix = 1000).map { it.name })
        assertEquals(
            listOf("A"),
            GatewayFormat.passTargets(payload, nowUnix = 1000, limit = 1).map { it.name },
        )
        assertTrue(GatewayFormat.passTargets(payload, nowUnix = 1000, limit = 0).isEmpty())
        assertTrue(GatewayFormat.passTargets(json("""{}"""), nowUnix = 1000).isEmpty())
        // nextPass 仍是「第一条」，与列表口径一致。
        assertEquals("A", GatewayFormat.nextPass(payload, nowUnix = 1000)?.name)
    }

    @Test
    fun phaseSaysBeforeLiveAfterAtExactBoundaries() {
        val track = listOf(
            com.mbdsdr.spatial.net.TrackPoint(1000L, 10.0, 10.0),
            com.mbdsdr.spatial.net.TrackPoint(1200L, 90.0, 60.0),
        )
        assertEquals(PassTrack.Phase.BEFORE, PassTrack.phase(track, 999L))
        assertEquals(PassTrack.Phase.LIVE, PassTrack.phase(track, 1000L))
        assertEquals(PassTrack.Phase.LIVE, PassTrack.phase(track, 1100L))
        assertEquals(PassTrack.Phase.LIVE, PassTrack.phase(track, 1200L))
        assertEquals(PassTrack.Phase.AFTER, PassTrack.phase(track, 1201L))
        assertNull(PassTrack.phase(emptyList(), 1100L))
        // 首尾倒挂视为不可信时间，不猜阶段。
        val reversed = listOf(
            com.mbdsdr.spatial.net.TrackPoint(1200L, 10.0, 10.0),
            com.mbdsdr.spatial.net.TrackPoint(1000L, 90.0, 60.0),
        )
        assertNull(PassTrack.phase(reversed, 1100L))
    }

    @Test
    fun visiblePointOnlyInsideTrackWindowAndAboveHorizon() {
        val payload = json(
            """
            {"passes":[
              {"name":"ISS","rise_unix":1000,"peak_unix":1100,"rise_az_deg":10.0,
               "max_alt_deg":60.0,
               "track":[
                 {"unix":1000,"az":10.0,"el":-2.0},
                 {"unix":1100,"az":90.0,"el":60.0},
                 {"unix":1200,"az":170.0,"el":-3.0}
               ]}
            ]}
            """,
        )
        val track = GatewayFormat.nextPass(payload, nowUnix = 800)!!.track
        // 窗口内、地平线以上：给真实插值位置。
        val mid = PassTrack.visiblePoint(track, 1100L)!!
        assertEquals(90.0, mid.first, 1e-9)
        assertEquals(60.0, mid.second, 1e-9)
        // 还在窗口内但在地平线以下：不可见，不画到天上。
        assertNull(PassTrack.visiblePoint(track, 1000L))
        assertNull(PassTrack.visiblePoint(track, 1200L))
        // 窗口外：null，而不是夹在端点冒充「停在那里」。
        assertNull(PassTrack.visiblePoint(track, 999L))
        assertNull(PassTrack.visiblePoint(track, 1201L))
        assertNull(PassTrack.visiblePoint(emptyList(), 1100L))
    }

    @Test
    fun visiblePointHonoursCustomHorizonAndRejectsBadSamples() {
        val track = listOf(
            com.mbdsdr.spatial.net.TrackPoint(1000L, 45.0, 1.0),
            com.mbdsdr.spatial.net.TrackPoint(1100L, 90.0, 3.0),
        )
        assertNull(PassTrack.visiblePoint(track, 1050L, minAltDeg = 5.0))
        assertEquals(45.0, PassTrack.visiblePoint(track, 1000L, minAltDeg = 0.5)!!.first, 1e-9)
        val bad = listOf(
            com.mbdsdr.spatial.net.TrackPoint(1000L, Double.NaN, 10.0),
            com.mbdsdr.spatial.net.TrackPoint(1100L, 90.0, 10.0),
        )
        assertNull(PassTrack.visiblePoint(bad, 1000L))
    }

    @Test
    fun visibleArcKeepsOrderAndDropsBelowHorizonSamples() {
        val track = listOf(
            com.mbdsdr.spatial.net.TrackPoint(1000L, 10.0, -2.0),
            com.mbdsdr.spatial.net.TrackPoint(1010L, 20.0, 5.0),
            com.mbdsdr.spatial.net.TrackPoint(1020L, 40.0, 30.0),
            com.mbdsdr.spatial.net.TrackPoint(1030L, 60.0, 1.0),
            com.mbdsdr.spatial.net.TrackPoint(1040L, 80.0, -5.0),
        )
        val arc = PassTrack.visibleArc(track)
        assertEquals(listOf(20.0, 40.0, 60.0), arc.map { it.first })
        assertEquals(listOf(5.0, 30.0, 1.0), arc.map { it.second })
        assertEquals(2, PassTrack.visibleArc(track, horizonDeg = 2.0).size)
        assertTrue(PassTrack.visibleArc(emptyList()).isEmpty())
    }

    @Test
    fun visibleArcSkipsNonFiniteSamplesAndHorizon() {
        val track = listOf(
            com.mbdsdr.spatial.net.TrackPoint(1000L, Double.NaN, 20.0),
            com.mbdsdr.spatial.net.TrackPoint(1010L, 30.0, Double.POSITIVE_INFINITY),
            com.mbdsdr.spatial.net.TrackPoint(1020L, 45.0, 15.0),
        )
        assertEquals(listOf(45.0), PassTrack.visibleArc(track).map { it.first })
        assertTrue(PassTrack.visibleArc(track, horizonDeg = Double.NaN).isEmpty())
    }

    @Test
    fun trackRejectsOutOfRangeSamples() {
        val payload = json(
            """
            {"passes":[
              {"name":"BAD TRACK","rise_unix":1000,"peak_unix":1100,
               "rise_az_deg":45.0,"max_alt_deg":60.0,
               "track":[
                 {"unix":1000,"az":400.0,"el":10.0},
                 {"unix":1010,"az":45.0,"el":95.0},
                 {"unix":1020,"az":45.0,"el":20.0}
               ]}
            ]}
            """,
        )
        val target = GatewayFormat.nextPass(payload, nowUnix = 800)!!
        assertEquals(1, target.track.size)
        assertEquals(1020L, target.track[0].unix)
    }
}
