package com.mbdsdr.spatial

import com.google.gson.JsonParser
import com.mbdsdr.spatial.net.GatewayFormat
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** `/panorama` 站址消费：只接受合法经纬度，缺项/越界不拿 0,0 冒充。 */
class GatewaySiteTest {

    private fun json(body: String) = JsonParser.parseString(body).asJsonObject

    @Test
    fun parsesValidSite() {
        val site = GatewayFormat.siteFix(
            json("""{"site":{"lat_deg":43.78,"lon_deg":125.39,"alt_m":220.6}}"""),
        )
        assertEquals(43.78, site?.first ?: 0.0, 1e-9)
        assertEquals(125.39, site?.second ?: 0.0, 1e-9)
    }

    @Test
    fun missingSiteIsNull() {
        assertNull(GatewayFormat.siteFix(json("""{"site":null}""")))
        assertNull(GatewayFormat.siteFix(json("""{"site":{"lat_deg":43.78}}""")))
        assertNull(GatewayFormat.siteFix(json("""{}""")))
    }

    @Test
    fun outOfRangeOrNonNumberIsNull() {
        assertNull(GatewayFormat.siteFix(json("""{"site":{"lat_deg":91,"lon_deg":0}}""")))
        assertNull(GatewayFormat.siteFix(json("""{"site":{"lat_deg":0,"lon_deg":-181}}""")))
        assertNull(GatewayFormat.siteFix(
            json("""{"site":{"lat_deg":"43.78","lon_deg":125.39}}""")))
    }

    @Test(expected = IllegalArgumentException::class)
    fun siteWrongTypeIsProtocolFailure() {
        GatewayFormat.siteFix(json("""{"site":[]}"""))
    }
}
