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
            json("""{"site":{"lat_deg":10.0,"lon_deg":20.0,"alt_m":220.6}}"""),
        )
        assertEquals(10.0, site?.first ?: 0.0, 1e-9)
        assertEquals(20.0, site?.second ?: 0.0, 1e-9)
    }

    @Test
    fun missingSiteIsNull() {
        assertNull(GatewayFormat.siteFix(json("""{"site":null}""")))
        assertNull(GatewayFormat.siteFix(json("""{"site":{"lat_deg":10.0}}""")))
        assertNull(GatewayFormat.siteFix(json("""{}""")))
    }

    @Test
    fun outOfRangeOrNonNumberIsNull() {
        assertNull(GatewayFormat.siteFix(json("""{"site":{"lat_deg":91,"lon_deg":0}}""")))
        assertNull(GatewayFormat.siteFix(json("""{"site":{"lat_deg":0,"lon_deg":-181}}""")))
        assertNull(GatewayFormat.siteFix(
            json("""{"site":{"lat_deg":"10.0","lon_deg":20.0}}""")))
    }

    @Test(expected = IllegalArgumentException::class)
    fun siteWrongTypeIsProtocolFailure() {
        GatewayFormat.siteFix(json("""{"site":[]}"""))
    }

    @Test
    fun siteSourceUsesStrictKindAndNeverTranslatesNotes() {
        // 新字段 source_kind 优先：gnss/manual/none 三态。
        assertEquals(
            "gnss",
            GatewayFormat.siteSource(
                json("""{"site":{"lat_deg":1,"lon_deg":2,"source_kind":"gnss"}}"""),
            ),
        )
        // 老网关把说明文字放在 source；只有它本身是三态词时才采用。
        assertEquals(
            "manual",
            GatewayFormat.siteSource(
                json("""{"site":{"lat_deg":1,"lon_deg":2,"source":"manual"}}"""),
            ),
        )
        // 说明文字（桌面权威端/GNSS COM6/config）不翻译成来源，交给 HUD 写未知。
        assertNull(GatewayFormat.siteSource(
            json("""{"site":{"lat_deg":1,"lon_deg":2,"source":"桌面权威端"}}""")))
        assertNull(GatewayFormat.siteSource(
            json("""{"site":{"lat_deg":1,"lon_deg":2,"source":"GNSS COM6"}}""")))
        assertNull(GatewayFormat.siteSource(
            json("""{"site":{"lat_deg":1,"lon_deg":2,"source":"config"}}""")))
        // source_kind 给了不认识的值时退回说明文字；说明文字也不是三态 → null。
        assertNull(GatewayFormat.siteSource(
            json("""{"site":{"lat_deg":1,"lon_deg":2,
                     "source":"设备网关（权威端）","source_kind":"mystery"}}""")))
        // source_kind 不认识、source 是三态 → 仍可用。
        assertEquals(
            "gnss",
            GatewayFormat.siteSource(
                json("""{"site":{"lat_deg":1,"lon_deg":2,
                         "source":"gnss","source_kind":"mystery"}}"""),
            ),
        )
        assertNull(GatewayFormat.siteSource(json("""{"site":{"lat_deg":1,"lon_deg":2}}""")))
        assertNull(GatewayFormat.siteSource(json("""{}""")))
        assertNull(GatewayFormat.siteSource(json("""{"site":null}""")))
    }

    @Test
    fun siteSourceWrongTypeIsProtocolFailure() {
        val failure = runCatching { GatewayFormat.siteSource(json("""{"site":[]}""")) }
        assertTrue("site 类型错误必须显式失败", failure.isFailure)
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
    fun cloudPercentSharesWeatherValidation() {
        // 数字必须是真数字：叙事层要拿它写「云量 25%」，不能从字符串反解。
        assertEquals(
            Integer.valueOf(25),
            GatewayFormat.cloudPercent(
                json("""{"weather":{"known":true,"cloud_cover_pct":25.4}}"""),
            ),
        )
        // 与 weatherLine 同一套校验：known=false / 缺字段 / 越界 / 非数字一律 null。
        assertNull(GatewayFormat.cloudPercent(
            json("""{"weather":{"known":false,"cloud_cover_pct":25.0}}""")))
        assertNull(GatewayFormat.cloudPercent(json("""{"weather":{"known":true}}""")))
        assertNull(GatewayFormat.cloudPercent(
            json("""{"weather":{"known":true,"cloud_cover_pct":120.0}}""")))
        assertNull(GatewayFormat.cloudPercent(
            json("""{"weather":{"known":true,"cloud_cover_pct":"25"}}""")))
        assertNull(GatewayFormat.cloudPercent(json("""{}""")))
    }

    @Test
    fun astroLineRelaysAuthoritativeForecastWithoutRecomputing() {
        val text = GatewayFormat.astroLine(
            json("""{"tonight":{"astro":{"known":true,
               "text":"视宁度 0.5–0.75″（越小越好）；透明度 0.85–1（单位：星等/大气质量）",
               "at":"2026-11-23T12:00:00Z","source":"7Timer! ASTRO (GFS)"}}}"""),
        )
        assertEquals(
            "天文天气 视宁度 0.5–0.75″（越小越好）；透明度 0.85–1" +
                "（单位：星等/大气质量）（预报 2026-11-23T12:00:00Z，" +
                "来源 7Timer! ASTRO (GFS)，非实测）",
            text,
        )
    }

    @Test
    fun astroLineUnknownOrMalformedKeepsReasonAndNeverInventsScore() {
        val unknown = GatewayFormat.astroLine(
            json("""{"tonight":{"astro":{"known":false,
               "reason":"7Timer 预报没有可用视宁度分档"}}}"""),
        )
        assertEquals("视宁度/透明度 未知 · 7Timer 预报没有可用视宁度分档", unknown)
        val malformed = GatewayFormat.astroLine(
            json("""{"tonight":{"astro":{"known":true,"text":99,"score":88.0}}}"""),
        )
        assertEquals("视宁度/透明度 未知", malformed)
        assertFalse(malformed.contains("88.0"))
        assertEquals("视宁度/透明度 未知（回执格式错误）",
            GatewayFormat.astroLine(json("""{"tonight":{"astro":[]}}""")))
        assertEquals("", GatewayFormat.astroLine(json("""{}""")))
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
    fun tonightLineAppendsAstroWhenPresent() {
        val text = GatewayFormat.tonightLine(
            json("""{"tonight":{
               "meteor_showers":{"known":true,"text":"狮子座流星雨"},
               "aurora":{"known":true,"chance":20.0},
               "astro":{"known":true,"text":"视宁度 0.75–1″（越小越好）",
                        "at":"2026-11-23T12:00:00Z","source":"7Timer"}}}"""),
        )
        assertEquals(
            "狮子座流星雨 · 极光 20% · 天文天气 视宁度 0.75–1″（越小越好）" +
                "（预报 2026-11-23T12:00:00Z，来源 7Timer，非实测）",
            text,
        )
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
                """{"site":{"lat_deg":10.0,"lon_deg":20.0},
                   "sun":{"alt_deg":-20.0},"missing":[],
                   "tonight":{"index":{"known":true,"score":72.5,
                     "level_zh":"良好","text":"云少风小"}}}""",
            ),
        )
        // 权威端给 level_zh；不能因为查不到旧字段 level 就把已知说成未知。
        org.junit.Assert.assertTrue(text, text.contains("观星指数 72.5 · 良好 · 云少风小"))
    }
}
