package com.mbdsdr.spatial

import com.google.gson.JsonParser
import com.mbdsdr.spatial.net.GatewayFormat
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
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

    @Test
    fun weatherKnownShowsCloudAndTemperature() {
        val text = GatewayFormat.weatherLine(
            json("""{"weather":{"known":true,"cloud_cover_pct":25.0,"temperature_c":-3.2}}"""),
        )
        assertEquals("云量 25% · -3.2°C", text)
    }

    @Test
    fun weatherUnknownKeepsAuthorityReason() {
        val text = GatewayFormat.weatherLine(
            json("""{"weather":{"known":false,"cloud_cover_pct":null,"reason":"快照里没有 cloud_cover"}}"""),
        )
        assertEquals("云量缺测（快照里没有 cloud_cover）", text)
    }

    @Test
    fun tonightLineShowsShowersAndAurora() {
        val text = GatewayFormat.tonightLine(
            json(
                """{"tonight":{
                   "meteor_showers":{"known":true,"text":"狮子座流星雨"},
                   "aurora":{"known":true,"chance":20.0}}}""",
            ),
        )
        assertEquals("狮子座流星雨 · 极光 20%", text)
    }

    @Test
    fun tonightUnknownDoesNotInvent() {
        val text = GatewayFormat.tonightLine(
            json(
                """{"tonight":{
                   "meteor_showers":{"known":false},
                   "aurora":{"known":false}}}""",
            ),
        )
        assertEquals("流星雨 未知 · 极光 未知", text)
        assertEquals("", GatewayFormat.tonightLine(json("""{}""")))
    }

    @Test
    fun authorityClockLineStatesSourceAndRoughDrift() {
        val engine = json(
            """{"at_utc":"1970-01-01T00:00:10Z","time_source":"time_engine"}""",
        )
        assertEquals(
            "权威端 1970-01-01T00:00:10Z（权威端时基） · 取数时差 ≤5 s",
            GatewayFormat.authorityClockLine(engine, 13),
        )
        assertEquals(
            "权威端 1970-01-01T00:00:10Z（权威端时基） · 取数时差 +30 s",
            GatewayFormat.authorityClockLine(engine, 40),
        )
        assertEquals(
            "权威端 1970-01-01T00:00:10Z（权威端时基） · 取数时差 -9 s",
            GatewayFormat.authorityClockLine(engine, 1),
        )
        // 未知时基原样保留；本机时间未知（<=0）时不写时差，不编。
        val custom = json(
            """{"at_utc":"1970-01-01T00:00:10Z","time_source":"gnss"}""",
        )
        assertEquals(
            "权威端 1970-01-01T00:00:10Z（gnss） · 取数时差 +30 s",
            GatewayFormat.authorityClockLine(custom, 40),
        )
        assertFalse(GatewayFormat.authorityClockLine(engine, 0).contains("取数时差"))
        // 缺 at_utc 或时间串坏了就不写——不拿本机时间冒充权威端时间。
        assertEquals("", GatewayFormat.authorityClockLine(
            json("""{"time_source":"time_engine"}"""), 13))
        assertEquals("", GatewayFormat.authorityClockLine(
            json("""{"at_utc":"not-a-time"}"""), 13))
        assertTrue(GatewayFormat.authorityClockLine(
            json("""{"at_utc":"1970-01-01T00:00:10Z","time_source":"wall_clock"}"""), 13)
            .contains("（本机时钟）"))
    }

    @Test
    fun panoramaUsesChineseStargazingLevel() {        val text = GatewayFormat.panoramaSummary(
            json(
                """{"site":{"lat_deg":43.78,"lon_deg":125.39},
                   "sun":{"alt_deg":-20.0},"missing":[],
                   "tonight":{"index":{"known":true,"score":72.5,
                     "level_zh":"良好","text":"云少风小"}}}""",
            ),
        )
        // 权威端给 level_zh；不能因为查不到旧字段 level 就把已知说成未知。
        org.junit.Assert.assertTrue(text, text.contains("观星指数 72.5 · 良好 · 云少风小"))
    }
}
