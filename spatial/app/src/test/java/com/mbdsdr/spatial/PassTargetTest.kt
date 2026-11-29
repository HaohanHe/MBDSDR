package com.mbdsdr.spatial

import com.google.gson.JsonParser
import com.mbdsdr.spatial.net.GatewayFormat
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
}
