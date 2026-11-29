package com.mbdsdr.spatial

import com.google.gson.JsonParser
import com.mbdsdr.spatial.net.GatewayFormat
import com.mbdsdr.spatial.net.PassTrack
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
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
        // 350°→10° 走最短路径，中点是 0° 而不是 180°。
        assertEquals(0.0, mid.first, 1e-9)
        assertEquals(20.0, mid.second, 1e-9)
        // 超出首尾夹到端点，不外推。
        assertEquals(350.0, PassTrack.pointAt(target.track, 900L)!!.first, 1e-9)
        assertEquals(10.0, PassTrack.pointAt(target.track, 1200L)!!.first, 1e-9)
        assertNull(PassTrack.pointAt(emptyList(), 1000L))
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
