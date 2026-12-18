package com.mbdsdr.spatial

import com.google.gson.JsonParser
import com.mbdsdr.spatial.net.DeviceGatewayClient
import com.mbdsdr.spatial.net.DeviceGatewayException
import com.mbdsdr.spatial.net.DiscoveredGateway
import com.mbdsdr.spatial.net.GatewayController
import com.mbdsdr.spatial.net.GatewayFormat
import com.mbdsdr.spatial.net.GatewayResponse
import com.mbdsdr.spatial.net.GatewayTransport
import com.mbdsdr.spatial.net.GatewayUiState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.junit.runners.Parameterized
import java.io.IOException
import java.time.Instant
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference

/**
 * 头显网关状态机（M4.1 UI 数据层）：配对、全景/过境摘要与诚实错误。
 * 全部走假传输，离线。
 */
class GatewayControllerTest {

    private data class Call(
        val path: String,
        val method: String,
        val headers: Map<String, String>,
        val body: String?,
    )

    private class FakeGateway(
        private val responder: (Call) -> GatewayResponse,
    ) : GatewayTransport {
        val calls = mutableListOf<Call>()

        override fun send(
            url: String,
            method: String,
            headers: Map<String, String>,
            body: String?,
        ): GatewayResponse {
            val call = Call(url.substringAfter(":8771"), method, headers.toMap(), body)
            calls.add(call)
            return responder(call)
        }
    }

    private fun controller(
        fake: FakeGateway,
        clock: () -> Long = { 1_000L },
        elapsedClock: () -> Long = { 10_000L },
    ): GatewayController =
        GatewayController(
            clock = clock,
            elapsedClock = elapsedClock,
            // 生产默认不再指向 127.0.0.1；测试显式给一个本机地址，保持原有用例语义。
            initialHost = "127.0.0.1",
        ) { host, port ->
            DeviceGatewayClient(host, port, fake)
        }

    private fun statusPayload(
        station: String = """{"lat_deg":45.0,"lon_deg":120.0,"source_kind":"gnss"}""",
        atUtc: String = "1970-01-01T00:00:01Z",
        sdr: String = """{"connected":true,"stalled":false,"last_update_utc":"$atUtc"}""",
        gnss: String = """{"connected":true,"fix":true,"last_update_utc":"$atUtc"}""",
        missing: String = "[]",
    ): String = """{"schema":"mbdsdr.desktop-status/1",
        "at_utc":"$atUtc","authority":"desktop",
        "station":$station,"sdr":$sdr,"gnss":$gnss,"missing":$missing}"""

    @Test
    fun pairStoresTokenAndMarksPaired() {
        val fake = FakeGateway { call ->
            assertEquals("/pair", call.path)
            val sent = JsonParser.parseString(call.body).asJsonObject
            assertEquals("123456", sent.get("code").asString)
            assertEquals("headset", sent.get("role").asString)
            GatewayResponse(200, """{"token":"tok-h","device":{"role":"headset"}}""")
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()

        assertTrue(c.state.paired)
        assertEquals("tok-h", c.state.token)
        assertTrue(c.state.status.startsWith("已配对"))
        assertFalse(c.state.busy)
    }

    @Test
    fun oldSdrSession401CannotClearNewerPairing() {
        var pairCalls = 0
        val fake = FakeGateway { call ->
            if (call.path == "/pair") {
                pairCalls++
                GatewayResponse(200, """{"token":"tok-$pairCalls","device":{"id":"dev-$pairCalls"}}""")
            } else {
                GatewayResponse(200, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        val oldSdrGeneration = c.currentConnectionGeneration()
        c.pair()
        assertEquals("tok-2", c.state.token)

        val handled = c.handleAuthenticationFailure(
            DeviceGatewayException("old SDR token rejected", 401),
            oldSdrGeneration,
        )

        assertFalse(handled)
        assertEquals("tok-2", c.state.token)
        assertTrue(c.state.paired)
        assertFalse(c.state.authInvalid)
        assertEquals("dev-2", c.state.deviceId)
    }

    @Test
    fun generationCapturedDuringRePairCannotClearCommittedToken() {
        lateinit var c: GatewayController
        var pairCalls = 0
        val secondPairEntered = CountDownLatch(1)
        val secondPairRelease = CountDownLatch(1)
        val responderFailure = AtomicReference<Throwable?>()
        val fake = FakeGateway { call ->
            try {
                assertEquals("/pair", call.path)
                pairCalls++
                if (pairCalls == 2) {
                    secondPairEntered.countDown()
                    check(secondPairRelease.await(5, TimeUnit.SECONDS)) {
                        "timed out waiting to release re-pair response"
                    }
                }
                GatewayResponse(200,
                    """{"token":"tok-$pairCalls","device":{"id":"dev-$pairCalls"}}""")
            } catch (t: Throwable) {
                responderFailure.set(t)
                throw t
            }
        }
        c = controller(fake)
        c.updateCode("123456")
        c.pair()
        assertEquals("tok-1", c.state.token)

        val workerFailure = AtomicReference<Throwable?>()
        val worker = Thread({
            try {
                c.pair()
            } catch (t: Throwable) {
                workerFailure.set(t)
            }
        }, "gateway-re-pair").apply { isDaemon = true; start() }
        val capturedGeneration: Long
        try {
            assertTrue("re-pair request did not start",
                secondPairEntered.await(5, TimeUnit.SECONDS))
            assertTrue("old credentials should remain visible while re-pairing", c.state.paired)
            assertEquals("tok-1", c.state.token)
            capturedGeneration = c.currentConnectionGeneration()
        } finally {
            secondPairRelease.countDown()
            worker.join(5_000)
        }

        assertFalse("re-pair worker did not finish", worker.isAlive)
        assertNull("pair responder failed", responderFailure.get())
        assertNull("re-pair worker failed", workerFailure.get())
        assertEquals("tok-2", c.state.token)
        assertTrue(c.state.paired)

        val handled = c.handleAuthenticationFailure(
            DeviceGatewayException("old SDR token rejected", 401),
            capturedGeneration,
        )

        assertFalse("generation captured with old token cleared committed replacement", handled)
        assertEquals("tok-2", c.state.token)
        assertTrue(c.state.paired)
        assertFalse(c.state.authInvalid)
        assertEquals("dev-2", c.state.deviceId)
    }

    @Test
    fun currentGeneration401StillClearsPairing() {
        val fake = FakeGateway { call ->
            if (call.path == "/pair") {
                GatewayResponse(200, """{"token":"tok-h","device":{"id":"dev-h"}}""")
            } else {
                GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        val generation = c.currentConnectionGeneration()

        val handled = c.handleAuthenticationFailure(
            DeviceGatewayException("current token rejected", 401),
            generation,
        )

        assertTrue(handled)
        assertEquals("", c.state.token)
        assertEquals("", c.state.deviceId)
        assertFalse(c.state.paired)
        assertTrue(c.state.authInvalid)
        assertEquals("鉴权失效，请重新配对", c.state.status)
    }

    @Test
    fun invalidCodeFailsLocallyWithoutRequest() {
        val fake = FakeGateway { GatewayResponse(200, "{}") }
        val c = controller(fake)
        c.updateCode("12")
        c.pair()
        assertTrue(c.state.status.contains("6 位"))
        assertFalse(c.state.paired)
        assertTrue(fake.calls.isEmpty())
    }

    @Test
    fun publicHostFailsLocallyWithoutRequestOrStuckBusy() {
        val fake = FakeGateway { GatewayResponse(200, "{}") }
        val c = controller(fake)
        c.updateHost("8.8.8.8")
        c.updateCode("123456")
        c.pair()
        assertTrue(c.state.status.contains("局域网 IPv4"))
        assertFalse(c.state.paired)
        assertFalse(c.state.busy)
        assertTrue(fake.calls.isEmpty())
    }

    @Test
    fun changingHostAfterPairingFailsReadWithoutRequest() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h","device":{"id":"dev-h"}}""")
                else -> GatewayResponse(200, """{"schema":"mbdsdr.sky-panorama/1"}""")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        assertEquals(1, fake.calls.size)
        c.updateHost("192.0.2.10")
        c.refreshPanorama()
        assertTrue(c.state.status.contains("局域网 IPv4"))
        assertFalse(c.state.busy)
        assertEquals(1, fake.calls.size)
    }

    @Test
    fun wrongCodeSurfacesServerReason() {
        val fake = FakeGateway {
            GatewayResponse(403, """{"reason":"配对码错误或已轮换"}""")
        }
        val c = controller(fake)
        c.updateCode("000000")
        c.pair()
        assertFalse(c.state.paired)
        assertTrue(c.state.status.contains("配对码错误"))
    }

    @Test
    fun refreshBeforePairingIsRejected() {
        val fake = FakeGateway { GatewayResponse(200, "{}") }
        val c = controller(fake)
        c.refreshPanorama()
        assertTrue(c.state.status.contains("未配对"))
        assertTrue(fake.calls.isEmpty())
    }

    @Test
    fun panoramaSummaryKeepsMissingHonest() {
        val json = JsonParser.parseString(
            """{"schema":"mbdsdr.sky-panorama/1",
               "site":{"lat_deg":40.5,"lon_deg":-100.25},
               "sun":{"alt_deg":-18.4},
               "missing":["cloud_cover","kp_index"]}""").asJsonObject
        assertEquals(
            "站址 40.50, -100.25 · 太阳高度 -18.4° · 观星指数 未知 · 缺项 cloud_cover, kp_index",
            GatewayFormat.panoramaSummary(json),
        )
        val empty = JsonParser.parseString(
            """{"site":{},"sun":{},"missing":[]}""").asJsonObject
        assertEquals("站址 — · 太阳高度 — · 观星指数 未知 · 缺项 —",
            GatewayFormat.panoramaSummary(empty))
    }

    @Test
    fun panoramaSummaryShowsAuthoritativeStargazingIndex() {
        val json = JsonParser.parseString(
            """{"site":{},"sun":{},"missing":[],
               "tonight":{"index":{"known":true,"score":88.0,
                  "level":"excellent","text":"云量 12%；月亮在地平线下"}}}"""
        ).asJsonObject
        assertEquals(
            "站址 — · 太阳高度 — · 观星指数 88.0 · 极佳 · 云量 12%；月亮在地平线下 · 缺项 —",
            GatewayFormat.panoramaSummary(json),
        )
    }

    @Test
    fun stargazingIndexSummaryIsReusableForHud() {
        val known = JsonParser.parseString(
            """{"tonight":{"index":{"known":true,"score":88.0,
               "level_zh":"极佳","text":"云量 12%；月亮在地平线下"}}}"""
        ).asJsonObject
        assertEquals(
            "观星指数 88.0 · 极佳 · 云量 12%；月亮在地平线下",
            GatewayFormat.stargazingIndexSummary(known),
        )
        val unknown = JsonParser.parseString(
            """{"tonight":{"index":{"known":false,
               "reason":"缺少云量实况，不给观星指数"}}}"""
        ).asJsonObject
        assertEquals(
            "观星指数 未知 · 缺少云量实况，不给观星指数",
            GatewayFormat.stargazingIndexSummary(unknown),
        )
    }

    @Test
    fun panoramaSummaryShowsAuthoritativeAstroWhenPresent() {
        val json = JsonParser.parseString(
            """{"site":{},"sun":{},"missing":["astro.transparency"],
               "tonight":{"index":{"known":false},
                  "astro":{"known":true,
                     "text":"视宁度 0.5–0.75″（越小越好）；透明度未取到",
                     "at":"2026-11-23T12:00:00Z","source":"7Timer! ASTRO (GFS)"}}}"""
        ).asJsonObject
        assertEquals(
            "站址 — · 太阳高度 — · 观星指数 未知 · 缺项 astro.transparency · " +
                "天文天气 视宁度 0.5–0.75″（越小越好）；透明度未取到" +
                "（预报 2026-11-23T12:00:00Z，来源 7Timer! ASTRO (GFS)，非实测）",
            GatewayFormat.panoramaSummary(json),
        )
    }

    @Test
    fun panoramaSummaryRejectsUnknownOrMalformedStargazingIndex() {
        val cases = listOf(
            """{"site":{},"sun":{},"missing":[],
               "tonight":{"index":{"known":false,"score":99.0,
                  "reason":"缺少云量实况，不给观星指数"}}}""",
            """{"site":{},"sun":{},"missing":[],
               "tonight":{"index":{"known":true,"score":"bad",
                  "level":"excellent"}}}""",
            """{"site":{},"sun":{},"missing":[],
               "tonight":{"index":{"known":true,"score":101.0,
                  "level":"excellent"}}}""",
            """{"site":{},"sun":{},"missing":[],
               "tonight":{"index":{"known":true,"score":88.0,
                  "level":"invented"}}}""",
            """{"site":{},"sun":{},"missing":[],"tonight":{"index":[]}}""",
            """{"site":{},"sun":{},"missing":[],"tonight":[]}""",
        )
        for (payload in cases) {
            val json = JsonParser.parseString(payload).asJsonObject
            val summary = GatewayFormat.panoramaSummary(json)
            assertTrue(summary, summary.contains("观星指数 未知"))
            assertFalse(summary, summary.contains("99.0"))
            assertFalse(summary, summary.contains("101.0"))
            assertFalse(summary, summary.contains("bad"))
        }
        val unknown = JsonParser.parseString(
            """{"tonight":{"index":{"known":false,
                  "reason":"缺少云量实况，不给观星指数"}}}"""
        ).asJsonObject
        assertTrue(GatewayFormat.panoramaSummary(unknown).contains(
            "观星指数 未知 · 缺少云量实况，不给观星指数"))
    }

    @Test
    fun rosterSummaryListsRolesAndKeepsUnknownRole() {
        val json = JsonParser.parseString(
            """{"schema":"mbdsdr.device-roster/1","authority":"desktop",
               "devices":[
                 {"id":"d1","role":"lens","name":"手机A"},
                 {"id":"d2","role":"eyepiece","name":"手机B"},
                 {"id":"d3","role":"camera","name":"外设"}
               ]}""").asJsonObject
        assertEquals(
            "名册 3 台：镜头·手机A / 目镜·手机B / camera·外设",
            GatewayFormat.rosterSummary(json),
        )
        val empty = JsonParser.parseString(
            """{"devices":[]}""").asJsonObject
        assertEquals("名册为空", GatewayFormat.rosterSummary(empty))
        val bad = JsonParser.parseString("""{}""").asJsonObject
        assertEquals("名册：回执缺 devices", GatewayFormat.rosterSummary(bad))
    }

    @Test
    fun refreshRosterStoresSummaryAndBearer() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/roster" -> {
                    assertEquals("Bearer tok-h", call.headers["Authorization"])
                    GatewayResponse(200,
                        """{"devices":[{"role":"lens","name":"手机A"}]}""")
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshRoster()

        assertEquals("名册 1 台：镜头·手机A", c.state.rosterText)
        assertEquals("名册已更新", c.state.status)
        assertFalse(c.state.busy)
    }

    @Test
    fun refreshRosterFailureClearsOldList() {
        var failRoster = false
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/roster" -> if (failRoster) {
                    GatewayResponse(503, """{"reason":"名册暂不可用"}""")
                } else {
                    GatewayResponse(200,
                        """{"devices":[{"role":"lens","name":"手机A"}]}""")
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshRoster()
        assertTrue(c.state.rosterText.isNotBlank())

        failRoster = true
        c.refreshRoster()
        assertEquals("", c.state.rosterText)
        assertTrue(c.state.status.contains("名册读取失败"))
        assertTrue(c.state.status.contains("名册暂不可用"))
    }

    @Test
    fun posesSummaryListsDevicesAndIdentification() {
        val json = JsonParser.parseString(
            """{"schema":"mbdsdr.sky-poses/1","poses":[
                 {"role":"lens","az_deg":76.94,"alt_deg":0.0,"accuracy_deg":1.0},
                 {"role":"eyepiece","az_deg":78.0,"alt_deg":1.5,"accuracy_deg":0.8,
                  "identification":{"name":"织女一","hip":91262,"separation_deg":0.35}}
               ]}""").asJsonObject
        assertEquals(
            "位姿 2 条：镜头·方位 76.9° 高度 0.0° ±1.0° / " +
                "目镜·方位 78.0° 高度 1.5° ±0.8°·织女一 HIP 91262 0.35°",
            GatewayFormat.posesSummary(json),
        )
        val empty = JsonParser.parseString("""{"poses":[]}""").asJsonObject
        assertEquals("位姿：没有上报", GatewayFormat.posesSummary(empty))
        val bad = JsonParser.parseString("""{}""").asJsonObject
        assertEquals("位姿：回执缺 poses", GatewayFormat.posesSummary(bad))
    }

    @Test
    fun refreshPosesStoresSummaryAndBearer() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/poses" -> {
                    assertEquals("Bearer tok-h", call.headers["Authorization"])
                    GatewayResponse(200,
                        """{"poses":[{"role":"lens","az_deg":65.0,
                           "alt_deg":12.0,"accuracy_deg":1.0}]}""")
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshPoses()

        assertEquals("位姿 1 条：镜头·方位 65.0° 高度 12.0° ±1.0°", c.state.posesText)
        assertEquals("位姿已更新", c.state.status)
        assertFalse(c.state.busy)
    }

    @Test
    fun refreshPosesFailureClearsOldList() {
        var failPoses = false
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/poses" -> if (failPoses) {
                    GatewayResponse(500, """{"reason":"位姿状态不可用"}""")
                } else {
                    GatewayResponse(200,
                        """{"poses":[{"role":"lens","az_deg":10.0,
                           "alt_deg":1.0,"accuracy_deg":2.0}]}""")
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshPoses()
        assertTrue(c.state.posesText.isNotBlank())

        failPoses = true
        c.refreshPoses()
        assertEquals("", c.state.posesText)
        assertTrue(c.state.status.contains("位姿读取失败"))
        assertTrue(c.state.status.contains("位姿状态不可用"))
    }

    @Test
    fun passesSummaryListsFirstRowsAndCount() {
        val json = JsonParser.parseString(
            """{"schema":"mbdsdr.sat-passes/1","count":2,
               "passes":[
                 {"name":"ISS (ZARYA)","rise_utc":"2026-11-23T12:31:00+00:00","max_alt_deg":62.4},
                 {"name":"NOAA 15","rise_utc":"2026-11-23T14:05:00+00:00","max_alt_deg":31.0}
               ]}""").asJsonObject
        val text = GatewayFormat.passesSummary(json)
        assertTrue(text.startsWith("过境 2 条："))
        // 摘要里的时刻是权威端给的 UTC，必须带 Z 才不会被读成本地时间。
        assertTrue(text, text.contains("ISS (ZARYA) 12:31Z 最高 62°"))
        assertTrue(text, text.contains("NOAA 15 14:05Z 最高 31°"))
    }

    @Test
    fun passesSummaryStatesFiltersWhenReceiptHasThem() {
        val json = JsonParser.parseString(
            """{"schema":"mbdsdr.sat-passes/1","count":1,"hours":24.0,
               "min_alt_deg":10.0,"passes":[
                 {"name":"ISS","rise_utc":"2026-11-23T12:31:00+00:00","max_alt_deg":62.4}
               ]}""").asJsonObject
        val text = GatewayFormat.passesSummary(json)
        assertTrue(
            text,
            text.startsWith("过境 1 条（未来 24 小时 · 仰角 ≥10°）："),
        )
        // 只给窗口时只写窗口，不替网关补最低仰角。
        val onlyWindow = JsonParser.parseString(
            """{"schema":"mbdsdr.sat-passes/1","count":1,"hours":6.5,"passes":[
                 {"name":"ISS","max_alt_deg":62.4}]}""").asJsonObject
        val windowText = GatewayFormat.passesSummary(onlyWindow)
        assertTrue(windowText, windowText.startsWith("过境 1 条（未来 6.5 小时）："))
        assertFalse(windowText, windowText.contains("仰角"))
    }

    @Test
    fun tleAgeHoursReadsOnlyFiniteGatewayValue() {
        fun json(text: String) = JsonParser.parseString(text).asJsonObject
        assertEquals(2.5, GatewayFormat.tleAgeHours(json("""{"tle_age_hours":2.5}""")) ?: 0.0, 1e-9)
        assertNull("老网关没给龄就只能是未知", GatewayFormat.tleAgeHours(json("{}")))
        assertNull(
            "字符串不是数，不能当年龄读",
            GatewayFormat.tleAgeHours(json("""{"tle_age_hours":"2.5"}""")),
        )
        assertNull(
            "null 不等于 0 小时",
            GatewayFormat.tleAgeHours(json("""{"tle_age_hours":null}""")),
        )
    }

    @Test
    fun passesSummaryKeepsDashWhenRiseMissing() {
        val json = JsonParser.parseString(
            """{"schema":"mbdsdr.sat-passes/1","count":1,"passes":[
                 {"name":"NO RISE","max_alt_deg":20.0}]}""").asJsonObject
        val text = GatewayFormat.passesSummary(json)
        assertTrue(text, text.contains("NO RISE — 最高 20°"))
        assertTrue("缺时刻不能补出 UTC 标记", !text.contains("—Z"))
    }

    @Test
    fun passesSummaryMarksTruncationWhenCountExceedsRows() {
        val json = JsonParser.parseString(
            """{"schema":"mbdsdr.sat-passes/1","count":5,
               "passes":[
                 {"name":"ISS (ZARYA)","rise_utc":"2026-11-23T12:31:00+00:00","max_alt_deg":62.4},
                 {"name":"NOAA 15","rise_utc":"2026-11-23T14:05:00+00:00","max_alt_deg":31.0},
                 {"name":"NOAA 19","rise_utc":"2026-11-23T15:10:00+00:00","max_alt_deg":20.0}
               ]}""").asJsonObject
        val text = GatewayFormat.passesSummary(json)
        assertTrue(text, text.startsWith("过境 5 条："))
        assertTrue(
            "总数大于列出条数时必须省略号，别让人以为今晚只有 3 次",
            text.endsWith("…"),
        )
    }

    @Test
    fun emptyPassesSaysSo() {
        val json = JsonParser.parseString(
            """{"schema":"mbdsdr.sat-passes/1","count":0,"passes":[]}""").asJsonObject
        assertEquals("过境 0 条（检查 TLE 与站址）", GatewayFormat.passesSummary(json))
    }

    @Test
    fun emptyPassesStatesWindowFromReceipt() {
        // 「未来 6 小时没有」与「未来 24 小时没有」不是一句话：窗口跟回执走。
        val six = JsonParser.parseString(
            """{"schema":"mbdsdr.sat-passes/1","count":0,"hours":6.0,"passes":[]}"""
        ).asJsonObject
        assertEquals(
            "未来 6 小时 0 条过境（检查 TLE 与站址）",
            GatewayFormat.passesSummary(six),
        )
        val day = JsonParser.parseString(
            """{"schema":"mbdsdr.sat-passes/1","count":0,"hours":24.0,"passes":[]}"""
        ).asJsonObject
        assertEquals(
            "未来 24 小时 0 条过境（检查 TLE 与站址）",
            GatewayFormat.passesSummary(day),
        )
    }

    @Test
    fun refreshPassesKeepsChoicesAndCyclesWithoutLeftovers() {
        val payload = """{"schema":"mbdsdr.sat-passes/1","count":2,"tle_age_hours":2.5,
            "passes":[
            {"name":"B","rise_unix":2000,"peak_unix":2100,"rise_az_deg":30.0,
             "max_alt_deg":50.0,"downlink_hz":145800000.0,"downlink_mode":"nfm",
             "track":[{"unix":2000,"az":30.0,"el":10.0}]},
            {"name":"A","rise_unix":1500,"peak_unix":1600,"rise_az_deg":20.0,
             "max_alt_deg":40.0}]}"""
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/passes" -> GatewayResponse(200, payload)
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshPasses()

        assertEquals(listOf("A", "B"), c.state.passChoices.map { it.name })
        assertEquals("A", c.state.nextPassName)
        assertEquals(0, c.state.passChoiceIndex)
        assertEquals("过境已更新", c.state.status)
        assertFalse(c.state.busy)
        assertNull(c.state.nextPassDownlinkHz)
        // TLE 龄只转述网关给的值：知道多旧才敢写「距今」。
        assertEquals(2.5, c.state.tleAgeHours ?: 0.0, 1e-9)

        c.selectNextPass()
        assertEquals("B", c.state.nextPassName)
        assertEquals(1, c.state.passChoiceIndex)
        assertEquals(145_800_000.0, c.state.nextPassDownlinkHz ?: 0.0, 1e-9)
        assertEquals(1, c.state.nextPassTrack.size)

        // 循环回 A：B 的下行频点/轨迹不能留在状态里。
        c.selectNextPass()
        assertEquals("A", c.state.nextPassName)
        assertEquals(0, c.state.passChoiceIndex)
        assertNull(c.state.nextPassDownlinkHz)
        assertTrue(c.state.nextPassTrack.isEmpty())

        // 再切一次回到 B，证明是循环而不是一次性。
        c.selectNextPass()
        assertEquals("B", c.state.nextPassName)
        assertEquals(1, c.state.passChoiceIndex)
    }

    @Test
    fun refreshPassesKeepsDownlinkCountSoMultipleLinksAreNotReadAsMissing() {
        // 网关对多下行卫星不给频点（不替用户选），但会给条数；
        // 「没有频点」与「有很多条、没替你选」必须能分开，否则界面只能写缺测。
        val payload = """{"schema":"mbdsdr.sat-passes/1","count":3,"passes":[
            {"name":"ISS","rise_unix":2000,"peak_unix":2100,"rise_az_deg":30.0,
             "max_alt_deg":50.0,"downlink_hz":null,"downlink_count":3,
             "downlink_options":[{"mode":"nfm","freq_hz":145800000.0},
                                 {"mode":"packet","freq_hz":145825000.0},
                                 {"mode":"sstv","freq_hz":145800000.0}]},
            {"name":"NOAA","rise_unix":1500,"peak_unix":1600,"rise_az_deg":20.0,
             "max_alt_deg":40.0,"downlink_hz":137100000.0,"downlink_mode":"apt",
             "downlink_count":1},
            {"name":"OLD","rise_unix":2500,"peak_unix":2600,"rise_az_deg":10.0,
             "max_alt_deg":30.0}]}"""
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/passes" -> GatewayResponse(200, payload)
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshPasses()

        assertEquals(listOf("NOAA", "ISS", "OLD"), c.state.passChoices.map { it.name })
        // NOAA 只有一条下行：频点照给，条数=1。
        assertEquals(1, c.state.nextPassDownlinkCount)
        assertEquals(137_100_000.0, c.state.nextPassDownlinkHz ?: 0.0, 1e-9)

        c.selectNextPass()
        assertEquals("ISS", c.state.nextPassName)
        assertNull(c.state.nextPassDownlinkHz)
        assertEquals(3, c.state.nextPassDownlinkCount)
        // 候选清单要带过来：界面得能说出「哪三条」，不只是「三条」。
        assertEquals(
            listOf("nfm", "packet", "sstv"),
            c.state.nextPassDownlinkOptions.map { it.mode },
        )
        assertEquals(145_825_000.0, c.state.nextPassDownlinkOptions[1].freqHz ?: 0.0, 1e-9)

        // 老网关没有 downlink_count：null（不是 0），不把「没说」写成「没有」。
        c.selectNextPass()
        assertEquals("OLD", c.state.nextPassName)
        assertNull(c.state.nextPassDownlinkCount)
    }

    @Test
    fun selectNextPassSkipsEndedPassesAndKeepsSelectionWhenAllEnded() {
        var nowMs = 1_000_000L
        val payload = """{"schema":"mbdsdr.sat-passes/1","count":3,"passes":[
            {"name":"EARLY","rise_unix":1500,"peak_unix":1600,"set_unix":1800,
             "rise_az_deg":10.0,"max_alt_deg":30.0},
            {"name":"MID","rise_unix":2500,"peak_unix":2600,"set_unix":2800,
             "rise_az_deg":10.0,"max_alt_deg":40.0},
            {"name":"LATE","rise_unix":3500,"peak_unix":3600,"set_unix":3800,
             "rise_az_deg":10.0,"max_alt_deg":50.0}]}"""
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/passes" -> GatewayResponse(200, payload)
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake, clock = { nowMs })
        c.updateCode("123456")
        c.pair()
        c.refreshPasses()
        assertEquals(listOf("EARLY", "MID", "LATE"), c.state.passChoices.map { it.name })
        assertTrue(c.selectPass(c.state.passChoices.first { it.name == "LATE" }))
        assertEquals(2, c.state.passChoiceIndex)

        // 时间推进到 EARLY 已落地（LOS 1800 + 容差 60 < 2000）：
        // 「换过境」应跳过它，落到 MID，而不是把用户带回一颗已结束的星。
        nowMs = 2_000_000L
        c.selectNextPass()
        assertEquals("MID", c.state.nextPassName)
        assertEquals(1, c.state.passChoiceIndex)

        // 全部结束：保持现选中项不动（界面按行状态如实标注）。
        nowMs = 9_000_000L
        c.selectNextPass()
        assertEquals("MID", c.state.nextPassName)
        assertEquals(1, c.state.passChoiceIndex)
    }

    @Test
    fun refreshPassesRecordsReturnedAndCountEvenWhenNothingIsUsable() {
        var nowMs = 1_000_000L
        val payload = """{"schema":"mbdsdr.sat-passes/1","count":5,"hours":6.0,
            "min_alt_deg":10.0,"passes":[
            {"name":"GONE","rise_unix":1500,"peak_unix":1600,"set_unix":1800,
             "rise_az_deg":10.0,"max_alt_deg":30.0}]}"""
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/passes" -> GatewayResponse(200, payload)
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake, clock = { nowMs })
        c.updateCode("123456")
        c.pair()
        c.refreshPasses()
        assertEquals(1, c.state.passChoices.size)
        assertEquals("回执条数要记下来，不能只留可追列表", 1, c.state.passesReturned)
        assertEquals(5, c.state.passesCount)
        // 筛选口径也要留下：否则「今晚」说不清这份列表是按什么筛的。
        assertEquals(6.0, c.state.passesHours ?: 0.0, 1e-9)
        assertEquals(10.0, c.state.passesMinAltDeg ?: 0.0, 1e-9)

        // 时间推进到这条已落地平线：回执仍有 1 条，但一条都不可追。
        nowMs = 2_000_000L
        c.refreshPasses()
        assertTrue(c.state.passChoices.isEmpty())
        assertEquals("", c.state.nextPassName)
        assertEquals("可追列表空了，回执条数不能跟着丢", 1, c.state.passesReturned)
        assertEquals(5, c.state.passesCount)
        assertTrue(c.state.status, c.state.status.contains("已不可追"))
    }

    @Test
    fun selectPassSwitchesTheClickedRowAndIgnoresGhosts() {
        val payload = """{"schema":"mbdsdr.sat-passes/1","count":2,"passes":[
            {"name":"B","rise_unix":2000,"peak_unix":2100,"rise_az_deg":30.0,
             "max_alt_deg":50.0,"downlink_hz":145800000.0,"downlink_mode":"nfm",
             "track":[{"unix":2000,"az":30.0,"el":10.0}]},
            {"name":"A","rise_unix":1500,"peak_unix":1600,"rise_az_deg":20.0,
             "max_alt_deg":40.0}]}"""
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/passes" -> GatewayResponse(200, payload)
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshPasses()
        assertEquals("A", c.state.nextPassName)

        // 用户在「今晚」里点第 2 条「收听」：选中项必须整体跟过去，
        // 否则会变成「用 B 的频点跟 A 的轨迹」。
        val b = c.state.passChoices.first { it.name == "B" }
        assertTrue(c.selectPass(b))
        assertEquals("B", c.state.nextPassName)
        assertEquals(1, c.state.passChoiceIndex)
        assertEquals(145_800_000.0, c.state.nextPassDownlinkHz ?: 0.0, 1e-9)
        assertEquals(1, c.state.nextPassTrack.size)

        // 列表里没有的过境（刷新后已被替换）不得凭空写进状态。
        assertFalse(c.selectPass(b.copy(name = "C")))
        assertEquals("B", c.state.nextPassName)
        assertEquals(1, c.state.passChoiceIndex)
    }

    @Test
    fun refreshKeepsSelectedPassAndFallsBackOnlyWhenItDisappears() {
        val withBoth = """{"schema":"mbdsdr.sat-passes/1","count":2,"passes":[
            {"name":"B","rise_unix":2000,"peak_unix":2100,"rise_az_deg":30.0,
             "max_alt_deg":50.0,"downlink_hz":145800000.0,"downlink_mode":"nfm",
             "track":[{"unix":2000,"az":30.0,"el":10.0}]},
            {"name":"A","rise_unix":1500,"peak_unix":1600,"rise_az_deg":20.0,
             "max_alt_deg":40.0}]}"""
        val withoutB = """{"schema":"mbdsdr.sat-passes/1","count":1,"passes":[
            {"name":"A","rise_unix":1500,"peak_unix":1600,"rise_az_deg":20.0,
             "max_alt_deg":40.0}]}"""
        var payload = withBoth
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/passes" -> GatewayResponse(200, payload)
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshPasses()
        assertTrue(c.selectPass(c.state.passChoices.first { it.name == "B" }))
        assertEquals(1, c.state.passChoiceIndex)

        // 刷新不能把「当前选中过境」重置回第一条——用户可能正用它跟多普勒。
        c.refreshPasses()
        assertEquals("B", c.state.nextPassName)
        assertEquals(1, c.state.passChoiceIndex)
        assertEquals(145_800_000.0, c.state.nextPassDownlinkHz ?: 0.0, 1e-9)
        assertTrue(c.state.status, c.state.status.contains("仍选中 B"))

        // 这条过境真的从新列表里消失：才退回第一条，并说明原来那条不在。
        payload = withoutB
        c.refreshPasses()
        assertEquals("A", c.state.nextPassName)
        assertEquals(0, c.state.passChoiceIndex)
        assertNull(c.state.nextPassDownlinkHz)
        assertTrue(c.state.status, c.state.status.contains("不在新列表里"))
    }

    @Test
    fun refreshPanoramaStoresSummaryAndBearer() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/panorama" -> {
                    assertEquals("Bearer tok-h", call.headers["Authorization"])
                    GatewayResponse(200,
                        """{"site":{"lat_deg":1.0,"lon_deg":2.0},
                           "sun":{"alt_deg":-5.0},"missing":["cloud"]}""")
                }
                else -> GatewayResponse(404, """{"reason":"not found"}""")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshPanorama()

        assertTrue(c.state.panoramaText.startsWith("站址 1.00, 2.00"))
        assertEquals("全景已更新", c.state.status)
        assertFalse(c.state.busy)
    }

    @Test
    fun silentPanoramaUpdatesAuthoritySiteWithoutTouchingStatus() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/panorama" -> GatewayResponse(
                    200,
                    """{"site":{"lat_deg":45.0,"lon_deg":120.0,
                               "source":"桌面权威端","source_kind":"gnss"},
                       "sun":{"alt_deg":-20.0},"missing":[]}""",
                )
                else -> GatewayResponse(404, """{"reason":"not found"}""")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        val statusBefore = c.state.status
        c.refreshPanorama(silent = true)

        // 站址必须自动流到头显：配对后不点「刷新全景」也能拿到权威端 GNSS/手填站址。
        assertEquals(45.0, c.state.authorityLatDeg!!, 1e-9)
        assertEquals(120.0, c.state.authorityLonDeg!!, 1e-9)
        assertEquals("gnss", c.state.authoritySiteSource)
        assertTrue(c.state.panoramaText.contains("45.00"))
        // 后台轮询不得把用户刚看到的操作提示刷成「全景已更新」。
        assertEquals(statusBefore, c.state.status)
        assertFalse(c.state.panoramaStale)
        assertFalse(c.state.busy)
    }

    @Test
    fun silentPanoramaFailureKeepsLastSiteAndOnlyMarksStale() {
        var healthy = true
        val fake = FakeGateway { call ->
            when {
                call.path == "/pair" ->
                    GatewayResponse(200, """{"token":"tok-h"}""")
                call.path == "/panorama" && healthy -> GatewayResponse(
                    200, """{"site":{"lat_deg":10.0,"lon_deg":20.0},"missing":[]}""",
                )
                call.path == "/panorama" ->
                    GatewayResponse(503, """{"reason":"desktop offline"}""")
                else -> GatewayResponse(404, """{"reason":"not found"}""")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshPanorama()
        assertEquals(10.0, c.state.authorityLatDeg!!, 1e-9)

        healthy = false
        val statusBefore = c.state.status
        c.refreshPanorama(silent = true)
        // 失败不清空上次站址，只标陈旧；状态行仍属于用户正在做的事。
        assertEquals(10.0, c.state.authorityLatDeg!!, 1e-9)
        assertTrue(c.state.panoramaStale)
        assertEquals(statusBefore, c.state.status)
        assertFalse(c.state.busy)
    }

    @Test
    fun refreshPanoramaStoresAuthorityClockWithInjectedNow() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/panorama" -> GatewayResponse(
                    200,
                    """{"site":{"lat_deg":1.0,"lon_deg":2.0},
                       "sun":{"alt_deg":-5.0},
                       "at_utc":"1970-01-01T00:00:10Z","time_source":"time_engine",
                       "missing":[]}""",
                )
                else -> GatewayResponse(404, "{}")
            }
        }
        // 注入「本机现在 = 40 s」，权威端 at_utc = 10 s → 取数时差 +30 s。
        val c = controller(fake, clock = { 40_000L })
        c.updateCode("123456")
        c.pair()
        c.refreshPanorama()
        assertEquals(
            "权威端 1970-01-01T00:00:10Z（权威端时基） · 取数时差 +30 s",
            c.state.authorityClockText,
        )
    }

    @Test
    fun refreshSkyStoresViewSummaryAndBearer() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/sky" -> {
                    assertEquals("Bearer tok-h", call.headers["Authorization"])
                    GatewayResponse(
                        200,
                        """{"ok":true,"schema":"mbdsdr.sky-view/1",
                           "at_unix":1763900000.0,
                           "view":{"center_az":45.0,"center_alt":30.0,
                                   "fov_deg":60.0,"rotation":0.0},
                           "stars":[{"name":"Vega","az_deg":10.0,"alt_deg":80.0,
                                     "mag":0.0}],
                           "bodies":[
                             {"name":"Sun","type":"sun","az_deg":1.0,
                              "alt_deg":2.0,"visible":true},
                             {"name":"Moon","type":"moon","az_deg":3.0,
                              "alt_deg":4.0,"visible":true}],
                           "counts":{"stars":1200,"stars_available":83479,
                                     "bodies":2,"objects":0},
                           "missing":[],"age_s":2.5,"stale":false}""",
                    )
                }
                else -> GatewayResponse(404, """{"reason":"not found"}""")
            }
        }
        // 本机现在 = 100 s，快照年龄 2.5 s → 快照时刻 98 s（年龄取整秒）。
        val c = controller(fake, clock = { 100_000L })
        c.updateCode("123456")
        c.pair()
        c.refreshSky()

        val text = c.state.skyText
        assertTrue(text.startsWith("权威端天空"))
        assertTrue(text.contains("视角 45.0°/30.0°"))
        assertTrue(text.contains("FOV 60.0°"))
        assertTrue(text.contains("星 1200/83479"))
        assertTrue(text.contains("天体 太阳、月亮"))
        assertTrue(text.contains("快照 2.5 s 前"))
        assertFalse(c.state.skyStale)
        assertEquals(98L, c.state.skyUpdatedUnix)
        assertEquals("天空快照已更新", c.state.status)
        assertFalse(c.state.busy)
    }

    @Test
    fun refreshSkyHonoursProviderStaleFlag() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/sky" -> GatewayResponse(
                    200,
                    """{"ok":true,"schema":"mbdsdr.sky-view/1",
                       "view":{"center_az":0.0,"center_alt":10.0,"fov_deg":60.0},
                       "stars":[],"bodies":[],"counts":{"stars":0},
                       "missing":[],"age_s":9.0,"stale":true}""",
                )
                else -> GatewayResponse(404, "{}")
            }
        }
        // 本机现在 = 100 s，权威端快照年龄 9 s → 快照时刻应为 91 s。
        val c = controller(fake, clock = { 100_000L })
        c.updateCode("123456")
        c.pair()
        c.refreshSky()
        // 回执陈旧 ≠ 断网：不置 skyStale，年龄标签按真实快照时刻计算。
        assertFalse(c.state.skyStale)
        assertEquals(91L, c.state.skyUpdatedUnix)
        assertTrue(c.state.skyText.contains("快照 9.0 s 前"))
        assertTrue(c.state.status.contains("标陈旧"))
    }

    @Test
    fun skyFailureKeepsLastGoodAndMarksStale() {
        var offline = false
        val (c, _) = pairThen {
            if (offline) throw IOException("Connection refused")
            GatewayResponse(
                200,
                """{"ok":true,"schema":"mbdsdr.sky-view/1",
                   "view":{"center_az":12.0,"center_alt":34.0,"fov_deg":60.0},
                   "stars":[],"bodies":[],"counts":{"stars":0},
                   "missing":[],"age_s":1.0,"stale":false}""",
            )
        }
        c.refreshSky()
        val before = c.state.skyText
        assertTrue(before.contains("视角 12.0°/34.0°"))
        assertFalse(c.state.skyStale)

        offline = true
        c.refreshSky()
        assertEquals(before, c.state.skyText)
        assertTrue(c.state.skyStale)
        assertTrue(c.state.status.startsWith("未联网"))
        assertTrue(c.state.status.contains("上次结果"))
        assertFalse(c.state.busy)
    }

    @Test
    fun skyRejectsTruncatedEnvelope() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                // 缺 view/stars：不能把截断回执显示成天空。
                "/sky" -> GatewayResponse(200, """{"ok":true}""")
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshSky()
        assertEquals("", c.state.skyText)
        assertTrue(c.state.status.contains("天空失败"))
        assertTrue(c.state.status.contains("schema"))
    }

    @Test
    fun skyLineHintsThenShowsSnapshotWithStaleTag() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/sky" -> GatewayResponse(
                    200,
                    """{"ok":true,"schema":"mbdsdr.sky-view/1",
                       "view":{"center_az":5.0,"center_alt":15.0,"fov_deg":60.0},
                       "stars":[],"bodies":[],"counts":{"stars":0},
                       "missing":[],"age_s":1.0,"stale":false}""",
                )
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        // 尚未取过：明确说去哪取，不显示空天空。
        assertTrue(GatewayFormat.skyLine(c.state).contains("天空快照"))
        assertTrue(GatewayFormat.skyLine(c.state).contains("未取"))

        c.refreshSky()
        val line = GatewayFormat.skyLine(c.state)
        assertTrue(line.startsWith("权威端天空"))
        assertFalse(line.contains("未联网"))

        // 断网后保留摘要并加陈旧标签（不重复前缀）。
        val offline = GatewayFormat.skyLine(c.state.copy(skyStale = true))
        assertTrue(offline.endsWith(GatewayFormat.STALE_OFFLINE_TAG))
    }

    @Test
    fun refreshPassesSurfacesUnavailable() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/passes" -> GatewayResponse(
                    503, """{"reason":"权威端尚未接入过境数据提供者"}""")
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshPasses()
        assertTrue(c.state.status.contains("过境失败"))
        assertTrue(c.state.status.contains("尚未接入"))
        assertEquals("", c.state.passesText)
    }

    @Test
    fun networkFailureIsVisible() {
        val fake = FakeGateway { call ->
            if (call.path == "/pair") GatewayResponse(200, """{"token":"tok-h"}""")
            else throw IOException("Connection refused")
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshPanorama()
        assertTrue(c.state.status.contains("全景失败"))
        assertTrue(c.state.status.contains("127.0.0.1"))
    }

    // ---- M4.3 断网回退：旧摘要保留且如实标注 ----

    private fun pairThen(
        responder: (Call) -> GatewayResponse,
    ): Pair<GatewayController, MutableList<String>> {
        val paths = mutableListOf<String>()
        val fake = FakeGateway { call ->
            paths.add(call.path)
            if (call.path == "/pair") GatewayResponse(200, """{"token":"tok-h"}""")
            else responder(call)
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        return c to paths
    }

    @Test
    fun panoramaFailureKeepsLastGoodAndMarksStale() {
        var offline = false
        val (c, _) = pairThen {
            if (offline) throw IOException("Connection refused")
            GatewayResponse(200,
                """{"site":{"lat_deg":30.0,"lon_deg":120.0},
                   "sun":{"alt_deg":-10.0},"missing":[],
                   "tonight":{"index":{"known":true,"score":82.4,
                      "level":"good","text":"云量 18%"}}}""")
        }
        c.refreshPanorama()
        val before = c.state.panoramaText
        assertTrue(before.startsWith("站址 30.00, 120.00"))
        assertTrue(before.contains("观星指数 82.4 · 良好"))
        assertFalse(c.state.panoramaStale)

        offline = true
        c.refreshPanorama()
        assertEquals(before, c.state.panoramaText)
        assertTrue(c.state.panoramaStale)
        assertTrue(c.state.status.startsWith("未联网"))
        assertTrue(c.state.status.contains("上次结果"))
        assertFalse(c.state.busy)

        // 再次失败不重复「未联网」，改说「仍未联网」。
        c.refreshPanorama()
        assertTrue(c.state.status.startsWith("仍未联网"))
        assertEquals(before, c.state.panoramaText)

        // 恢复后清掉 stale 标记。
        offline = false
        c.refreshPanorama()
        assertFalse(c.state.panoramaStale)
        assertEquals("全景已更新", c.state.status)
    }

    @Test
    fun panoramaFailureWithoutHistorySaysSo() {
        val (c, _) = pairThen { throw IOException("Connection refused") }
        c.refreshPanorama()
        assertEquals("", c.state.panoramaText)
        assertFalse(c.state.panoramaStale)
        assertTrue(c.state.status.contains("全景失败"))
        assertTrue(c.state.status.contains("无上次结果"))
        assertTrue(c.state.status.contains("包内内容"))
    }

    @Test
    fun passesFailureFallsBackToLastGood() {
        var offline = false
        val (c, _) = pairThen {
            if (offline) throw IOException("Connection refused")
            GatewayResponse(200,
                """{"schema":"mbdsdr.sat-passes/1","count":1,
                   "passes":[{"name":"ISS (ZARYA)",
                              "rise_utc":"2026-11-23T12:31:00+00:00",
                              "max_alt_deg":62.4}]}""")
        }
        c.refreshPasses()
        val before = c.state.passesText
        assertTrue(before.startsWith("过境 1 条："))

        offline = true
        c.refreshPasses()
        assertEquals(before, c.state.passesText)
        assertTrue(c.state.passesStale)
        assertFalse(c.state.panoramaStale)
        assertTrue(c.state.status.startsWith("未联网"))
    }

    // ---- M4.1 收尾：「此刻」窗口的网关一行 ----

    @Test
    fun stationLineBeforeAnyRefreshPointsToPanel() {
        val line = GatewayFormat.stationLine(
            GatewayUiState(host = "192.168.1.20", portText = "8771"))
        assertEquals("未取（在「头顶」配对后刷新全景）· 192.168.1.20:8771", line)
    }

    @Test
    fun stationLineRelaysPanoramaAndStaleTag() {
        val fresh = GatewayUiState(
            host = "192.168.1.20",
            portText = "8771",
            panoramaText = "站址 40.50, -100.25 · 太阳高度 -18.4° · 缺项 cloud_cover",
        )
        assertEquals(
            "192.168.1.20:8771 · 站址 40.50, -100.25 · 太阳高度 -18.4° · 缺项 cloud_cover",
            GatewayFormat.stationLine(fresh),
        )
        val stale = fresh.copy(panoramaStale = true)
        assertTrue(GatewayFormat.stationLine(stale).endsWith("（未联网·上次结果）"))
    }

    @Test
    fun hardwareLineIsAbsentBeforeStatusRefresh() {
        assertEquals(null, GatewayFormat.hardwareLine(GatewayUiState()))
        assertEquals(null, GatewayFormat.hardwareLine(GatewayUiState(statusStale = true)))
    }

    @Test
    fun hardwareLineRelaysHardwareTextUnchanged() {
        val status = "SDR 在线 · GNSS 在线·已定位"
        val state = GatewayUiState(hardwareText = status)
        assertEquals(status, GatewayFormat.hardwareLine(state))
    }

    @Test
    fun hardwareLineMarksStaleWithoutDiscardingLastStatus() {
        val status = "SDR 离线 · GNSS 在线·等待定位"
        val state = GatewayUiState(hardwareText = status, statusStale = true)
        assertEquals("（状态已陈旧）$status", GatewayFormat.hardwareLine(state, 0L))
        assertEquals(status, state.hardwareText)
    }

    @Test
    fun hardwareSummaryExcludesStationCoordinates() {
        val json = JsonParser.parseString(
            """{"station":{"lat_deg":12.345678,"lon_deg":23.456789},
               "sdr":{"connected":true,"stalled":false},
               "gnss":{"connected":true,"fix":true},"missing":[]}""").asJsonObject
        val summary = GatewayFormat.hardwareSummary(json)
        assertTrue(summary.contains("SDR 在线"))
        assertTrue(summary.contains("GNSS 在线·已定位"))
        assertFalse(summary.contains("站址"))
        assertFalse(summary.contains("12.345678"))
        assertFalse(summary.contains("23.456789"))
    }

    @Test
    fun partialStatusPayloadCannotBecomeFreshHealthySnapshot() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> GatewayResponse(200,
                    """{"sdr":{"connected":true},"gnss":{"connected":true}}""")
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake, clock = { 1_000L }, elapsedClock = { 10_000L })
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()

        assertEquals("", c.state.statusText)
        assertEquals("", c.state.hardwareText)
        assertNull(c.state.statusUpdatedAtMs)
        assertTrue(c.state.status.contains("桌面状态失败"))
    }

    @Test
    fun replayedOldStatusCannotRefreshTtl() {
        var now = 1_000L
        val payload = """{"schema":"mbdsdr.desktop-status/1",
            "at_utc":"1970-01-01T00:00:01Z","authority":"desktop",
            "station":null,"sdr":{"connected":true,"stalled":false,
            "last_update_utc":"1970-01-01T00:00:01Z"},
            "gnss":{"connected":false,"fix":false},"missing":[]}"""
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> GatewayResponse(200, payload)
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake, clock = { now }, elapsedClock = { 10_000L })
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()
        assertFalse(c.state.statusStale)
        val firstUpdatedAt = c.state.statusUpdatedAtMs

        now += GatewayController.STATUS_TTL_MS + 1L
        c.refreshStatus()

        assertTrue(c.state.statusStale)
        assertEquals(firstUpdatedAt, c.state.statusUpdatedAtMs)
        assertTrue(c.state.status.contains("上次结果"))
    }

    @Test
    fun freshEnvelopeWithStaleHardwareDataCannotRefreshTtl() {
        val payload = statusPayload(
            sdr = """{"connected":true,"stalled":false,"last_update_utc":"1969-12-31T23:59:00Z"}""",
        )
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> GatewayResponse(200, payload)
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()

        assertEquals("", c.state.statusText)
        assertNull(c.state.statusUpdatedAtMs)
        assertTrue(c.state.status.contains("硬件数据时间缺失"))
    }

    @Test
    fun modestClockSkewIsAcceptedWithoutExtendingLocalTtl() {
        val payload = statusPayload(
            atUtc = "1970-01-01T00:00:11Z",
            sdr = """{"connected":true,"stalled":false,"last_update_utc":"1970-01-01T00:00:11Z"}""",
            gnss = """{"connected":true,"fix":true,"last_update_utc":"1970-01-01T00:00:11Z"}""",
        )
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> GatewayResponse(200, payload)
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()

        assertTrue(c.state.statusText.isNotBlank())
        assertFalse(c.state.statusStale)
        assertEquals(1_000L, c.state.statusUpdatedAtMs)
    }

    @Test
    fun malformedOfflineHardwareTimestampsAreRejected() {
        val payload = statusPayload(
            sdr = """{"connected":false,"stalled":false,"last_update_utc":"bad"}""",
            gnss = """{"connected":false,"fix":false,"last_update_utc":"bad"}""",
        )
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> GatewayResponse(200, payload)
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()

        assertEquals("", c.state.statusText)
        assertNull(c.state.statusUpdatedAtMs)
        assertTrue(c.state.status.contains("硬件数据时间缺失"))
    }

    @Test
    fun futureDatedStatusCannotBecomeFresh() {
        val payload = """{"schema":"mbdsdr.desktop-status/1",
            "at_utc":"1970-01-01T00:00:32Z","authority":"desktop",
            "station":null,"sdr":{"connected":true,"stalled":false,
            "last_update_utc":"1970-01-01T00:00:01Z"},
            "gnss":null,"missing":[]}"""
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> GatewayResponse(200, payload)
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()

        assertEquals("", c.state.statusText)
        assertNull(c.state.statusUpdatedAtMs)
        assertTrue(c.state.status.contains("源时间不新鲜"))
    }

    @Test
    fun hardwareLineExpiresAfterTtlAndRefreshRestoresFreshness() {
        var now = 1_000L
        var nowElapsed = 10_000L
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> GatewayResponse(200,
                    statusPayload(
                        station = """{"lat_deg":12.345678,"lon_deg":23.456789}""",
                        atUtc = Instant.ofEpochMilli(now).toString(),
                    ))
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake, clock = { now }, elapsedClock = { nowElapsed })
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()

        val fresh = GatewayFormat.hardwareLine(
            c.state,
            now + GatewayController.STATUS_TTL_MS - 1,
            nowElapsed + GatewayController.STATUS_TTL_MS - 1,
        )
        assertFalse(fresh!!.startsWith("（状态已陈旧）"))
        assertFalse(fresh.contains("12.345678"))
        val stale = GatewayFormat.hardwareLine(
            c.state,
            now + GatewayController.STATUS_TTL_MS + 1,
            nowElapsed + GatewayController.STATUS_TTL_MS + 1,
        )
        assertTrue(stale!!.startsWith("（状态已陈旧）"))

        now += GatewayController.STATUS_TTL_MS + 1
        nowElapsed += GatewayController.STATUS_TTL_MS + 1
        c.refreshStatus()
        val recovered = GatewayFormat.hardwareLine(c.state, now, nowElapsed)
        assertFalse(recovered!!.startsWith("（状态已陈旧）"))
    }

    @Test
    fun suspendResumeWithUnchangedWallTimeExpiresSnapshotByElapsedClock() {
        var now = 1_000L
        var nowElapsed = 10_000L
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> GatewayResponse(200,
                    statusPayload(station = "{}", gnss = "null"))
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake, clock = { now }, elapsedClock = { nowElapsed })
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()
        val snapshot = c.state

        // 休眠期间墙钟可以完全不变；只有包含深睡的 elapsedRealtime 会推进。
        assertEquals(1_000L, now)
        nowElapsed += GatewayController.STATUS_TTL_MS + 1
        assertEquals(
            "（状态已陈旧）${snapshot.statusText}",
            GatewayFormat.statusLine(snapshot, now, nowElapsed),
        )
        assertEquals(
            "（状态已陈旧）${snapshot.hardwareText}",
            GatewayFormat.hardwareLine(snapshot, now, nowElapsed),
        )
    }

    @Test
    fun elapsedClockRollbackMakesSnapshotStale() {
        val status = "桌面状态：SDR 在线"
        val hardware = "SDR 在线"
        val state = GatewayUiState(
            statusText = status,
            hardwareText = hardware,
            statusUpdatedAtMs = 10_000L,
            statusUpdatedElapsedMs = 20_000L,
        )

        assertEquals(
            "（状态已陈旧）$status",
            GatewayFormat.statusLine(state, nowMs = 10_000L, nowElapsedMs = 19_999L),
        )
        assertEquals(
            "（状态已陈旧）$hardware",
            GatewayFormat.hardwareLine(state, nowMs = 10_000L, nowElapsedMs = 19_999L),
        )
    }

    @Test
    fun refreshStatusRecordsBothClocksAndRestoresFreshness() {
        var now = 1_000L
        var nowElapsed = 10_000L
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> GatewayResponse(200,
                    statusPayload(station = "{}", gnss = "null"))
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake, clock = { now }, elapsedClock = { nowElapsed })
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()
        assertEquals(now, c.state.statusUpdatedAtMs)
        assertEquals(nowElapsed, c.state.statusUpdatedElapsedMs)

        nowElapsed += GatewayController.STATUS_TTL_MS + 1
        assertTrue(
            GatewayFormat.statusLine(c.state, now, nowElapsed)!!
                .startsWith("（状态已陈旧）"),
        )

        now = 500L
        nowElapsed += 1L
        c.refreshStatus()
        assertEquals(now, c.state.statusUpdatedAtMs)
        assertEquals(nowElapsed, c.state.statusUpdatedElapsedMs)
        assertFalse(c.state.statusStale)
        assertEquals(c.state.statusText, GatewayFormat.statusLine(c.state, now, nowElapsed))

        c.updateHost("192.0.2.20")
        assertNull(c.state.statusUpdatedAtMs)
        assertNull(c.state.statusUpdatedElapsedMs)
        c.refreshStatus()
        c.updatePortText("8772")
        assertNull(c.state.statusUpdatedAtMs)
        assertNull(c.state.statusUpdatedElapsedMs)
    }

    @Test
    fun hardwareLineShowsAuthInvalidWhenNoStatusText() {
        assertEquals(
            "鉴权失效，请重新配对",
            GatewayFormat.hardwareLine(GatewayUiState(authInvalid = true)),
        )
    }

    @Test
    fun statusLineIsAbsentForBlankStatusText() {
        assertNull(GatewayFormat.statusLine(GatewayUiState(), nowMs = 0L))
        assertNull(GatewayFormat.statusLine(
            GatewayUiState(statusText = " \n", statusStale = true),
            nowMs = GatewayController.STATUS_TTL_MS + 1L,
        ))
    }

    @Test
    fun statusLineExpiresAfterTtlWithoutMutatingState() {
        val status = "桌面状态：站址 40.50, -100.25 · SDR 在线"
        val updatedAt = 1_000L
        val state = GatewayUiState(
            statusText = status,
            statusUpdatedAtMs = updatedAt,
        )

        assertEquals(
            status,
            GatewayFormat.statusLine(
                state,
                updatedAt + GatewayController.STATUS_TTL_MS - 1,
            ),
        )
        assertEquals(
            status,
            GatewayFormat.statusLine(
                state,
                updatedAt + GatewayController.STATUS_TTL_MS,
            ),
        )
        assertEquals(
            "（状态已陈旧）$status",
            GatewayFormat.statusLine(
                state,
                updatedAt + GatewayController.STATUS_TTL_MS + 1,
            ),
        )
        assertEquals(status, state.statusText)
        assertEquals(updatedAt, state.statusUpdatedAtMs)
        assertFalse(state.statusStale)
    }

    @Test
    fun statusLineMarksExplicitStaleWithoutDiscardingLastStatus() {
        val status = "桌面状态：SDR 离线"
        val state = GatewayUiState(
            statusText = status,
            statusUpdatedAtMs = 0L,
            statusStale = true,
        )
        assertEquals("（状态已陈旧）$status", GatewayFormat.statusLine(state, 0L))
        assertEquals(status, state.statusText)
        assertTrue(state.statusStale)
    }

    @Test
    fun statusLineAuthInvalidPrecedesBlankStaleAndExpiry() {
        val authInvalid = GatewayUiState(
            authInvalid = true,
            statusText = "桌面状态：旧快照",
            statusUpdatedAtMs = 0L,
            statusStale = true,
        )
        assertEquals(
            "鉴权失效，请重新配对",
            GatewayFormat.statusLine(authInvalid, GatewayController.STATUS_TTL_MS + 1L),
        )
        assertEquals(
            "鉴权失效，请重新配对",
            GatewayFormat.statusLine(authInvalid.copy(statusText = ""), 0L),
        )
    }

    @Test
    fun statusLineExpiresAfterTtlAndRefreshRestoresFreshness() {
        var now = 1_000L
        var nowElapsed = 10_000L
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> GatewayResponse(200,
                    statusPayload(
                        station = """{"lat_deg":12.345678,"lon_deg":23.456789}""",
                        atUtc = Instant.ofEpochMilli(now).toString(),
                    ))
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake, clock = { now }, elapsedClock = { nowElapsed })
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()
        val status = c.state.statusText

        val fresh = GatewayFormat.statusLine(
            c.state,
            now + GatewayController.STATUS_TTL_MS - 1,
            nowElapsed + GatewayController.STATUS_TTL_MS - 1,
        )
        assertEquals(status, fresh)
        val stale = GatewayFormat.statusLine(
            c.state,
            now + GatewayController.STATUS_TTL_MS + 1,
            nowElapsed + GatewayController.STATUS_TTL_MS + 1,
        )
        assertEquals("（状态已陈旧）$status", stale)
        assertEquals(1_000L, c.state.statusUpdatedAtMs)
        assertEquals(10_000L, c.state.statusUpdatedElapsedMs)
        assertFalse(c.state.statusStale)

        now += GatewayController.STATUS_TTL_MS + 1
        nowElapsed += GatewayController.STATUS_TTL_MS + 1
        c.refreshStatus()
        assertEquals(now, c.state.statusUpdatedAtMs)
        assertEquals(nowElapsed, c.state.statusUpdatedElapsedMs)
        assertFalse(c.state.statusStale)
        assertTrue(GatewayFormat.statusLine(c.state, now, nowElapsed)!!.contains("SDR 在线"))
    }

    @Test
    fun elapsedTimestampWithoutCurrentElapsedClockFailsClosed() {
        val updatedElapsedMs = System.nanoTime() / 1_000_000
        val state = GatewayUiState(
            statusText = "桌面状态：SDR 在线",
            hardwareText = "SDR 在线",
            statusUpdatedAtMs = 1_000L,
            statusUpdatedElapsedMs = updatedElapsedMs,
        )

        assertEquals(
            "（状态已陈旧）${state.statusText}",
            GatewayFormat.statusLine(state, nowMs = 1_000L),
        )
        assertEquals(
            "（状态已陈旧）${state.hardwareText}",
            GatewayFormat.hardwareLine(state, nowMs = 1_000L),
        )
    }

    @Test
    fun statusResponseFromOldHostCannotRepopulateClearedSnapshot() {
        assertStatusResponseAfterEndpointChange(changePort = false)
    }

    @Test
    fun statusResponseFromOldPortCannotRepopulateClearedSnapshot() {
        assertStatusResponseAfterEndpointChange(changePort = true)
    }

    private fun assertStatusResponseAfterEndpointChange(changePort: Boolean) {
        lateinit var c: GatewayController
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-old"}""")
                "/status" -> {
                    assertEquals("Bearer tok-old", call.headers["Authorization"])
                    if (changePort) c.updatePortText("8772") else c.updateHost("192.168.1.20")
                    assertFalse(c.state.busy)
                    GatewayResponse(200,
                        statusPayload(gnss = "null"))
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        c = controller(fake, clock = { 1_000L }, elapsedClock = { 10_000L })
        c.updateCode("123456")
        c.pair()

        c.refreshStatus()

        assertEquals(if (changePort) "8772" else "192.168.1.20",
            if (changePort) c.state.portText else c.state.host)
        assertEquals("", c.state.statusText)
        assertEquals("", c.state.hardwareText)
        assertNull(c.state.statusUpdatedAtMs)
        assertNull(c.state.statusUpdatedElapsedMs)
        assertFalse(c.state.statusStale)
        assertFalse(c.state.busy)
        assertFalse(c.state.status.contains("桌面状态已更新"))
    }

    @Test
    fun statusClientCreatedBeforeEndpointChangeCannotCommitOldResponse() {
        lateinit var c: GatewayController
        var clientCreations = 0
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-old","device":{"id":"dev-h"}}""")
                "/status" -> GatewayResponse(200,
                    statusPayload(gnss = "null"))
                else -> GatewayResponse(404, "{}")
            }
        }
        c = GatewayController(
            clock = { 1_000L },
            elapsedClock = { 10_000L },
            initialHost = "127.0.0.1",
        ) { host, port ->
            clientCreations++
            if (clientCreations == 2) c.updateHost("192.168.1.20")
            DeviceGatewayClient(host, port, fake)
        }
        c.updateCode("123456")
        c.pair()

        c.refreshStatus()

        assertEquals(2, clientCreations)
        assertEquals("192.168.1.20", c.state.host)
        assertEquals(listOf("/pair"), fake.calls.map { it.path })
        assertEquals("", c.state.statusText)
        assertEquals("", c.state.hardwareText)
        assertNull(c.state.statusUpdatedAtMs)
        assertNull(c.state.statusUpdatedElapsedMs)
        assertFalse(c.state.statusStale)
        assertFalse(c.state.busy)
        assertFalse(c.state.status.contains("桌面状态已更新"))
    }

    @Test
    fun workerStatusResponseAfterEndpointChangeCommitsNothing() {
        lateinit var c: GatewayController
        val statusEntered = CountDownLatch(1)
        val statusRelease = CountDownLatch(1)
        val responderFailure = AtomicReference<Throwable?>()
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-old","device":{"id":"dev-h"}}""")
                "/status" -> {
                    try {
                        assertEquals("Bearer tok-old", call.headers["Authorization"])
                        statusEntered.countDown()
                        check(statusRelease.await(5, TimeUnit.SECONDS)) {
                            "timed out waiting to release old status response"
                        }
                        GatewayResponse(200,
                            statusPayload(gnss = "null"))
                    } catch (t: Throwable) {
                        responderFailure.set(t)
                        throw t
                    }
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        c = controller(fake, clock = { 1_000L }, elapsedClock = { 10_000L })
        c.updateCode("123456")
        c.pair()
        val workerFailure = AtomicReference<Throwable?>()
        val worker = Thread({
            try {
                c.refreshStatus()
            } catch (t: Throwable) {
                workerFailure.set(t)
            }
        }, "gateway-old-status").apply { isDaemon = true }
        worker.start()
        try {
            assertTrue("old status request did not start",
                statusEntered.await(5, TimeUnit.SECONDS))
            assertTrue(c.state.busy)
            c.updateHost("192.168.1.20")
            assertFalse(c.state.busy)
        } finally {
            statusRelease.countDown()
            worker.join(5_000)
        }

        assertFalse("status worker did not finish", worker.isAlive)
        assertNull("status responder failed", responderFailure.get())
        assertNull("status worker failed", workerFailure.get())
        assertEquals("192.168.1.20", c.state.host)
        assertEquals("", c.state.statusText)
        assertEquals("", c.state.hardwareText)
        assertNull(c.state.statusUpdatedAtMs)
        assertNull(c.state.statusUpdatedElapsedMs)
        assertFalse(c.state.statusStale)
        assertFalse(c.state.busy)
        assertFalse(c.state.status.contains("桌面状态已更新"))
    }

    @Test
    fun changingHostClearsAllEndpointScopedState() {
        assertEndpointChangeClearsScopedState(changePort = false)
    }

    @Test
    fun changingPortClearsAllEndpointScopedState() {
        assertEndpointChangeClearsScopedState(changePort = true)
    }

    private fun assertEndpointChangeClearsScopedState(changePort: Boolean) {
        var offline = false
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-a","device":{"id":"dev-a"}}""")
                "/panorama" -> endpointDataResponse(offline,
                    """{"site":{"lat_deg":1.0,"lon_deg":2.0},"missing":[]}""")
                "/passes" -> endpointDataResponse(offline,
                    """{"count":1,"passes":[{"name":"A-pass"}]}""")
                "/roster" -> endpointDataResponse(offline,
                    """{"devices":[{"role":"lens","name":"A-roster"}]}""")
                "/poses" -> endpointDataResponse(offline,
                    """{"poses":[{"role":"lens","az_deg":1.0}]}""")
                "/fuse" -> endpointDataResponse(offline,
                    """{"valid":true,"az_deg":1.0,"alt_deg":2.0}""")
                "/spectrum" -> endpointDataResponse(offline,
                    """{"center_freq_hz":100000000.0,"powers_db":[-20.0]}""")
                "/status" -> endpointDataResponse(offline,
                    statusPayload(
                        station = """{"lat_deg":1.0,"lon_deg":2.0}""",
                        sdr = """{"connected":true,"last_update_utc":"1970-01-01T00:00:01Z"}""",
                        gnss = "null",
                    ))
                "/sdr/lease/v2" -> if (call.body != null) {
                    endpointDataResponse(offline,
                        """{"schema":"mbdsdr.sdr-lease/2","ok":true,"renewed":false,"exclusive":true,
                           "lease":{"lease_id":"sdr-a","device_id":"dev-a","role":"headset","name":"头显",
                                    "expires_utc":"2026-11-23T15:40:00Z"},
                           "rtl_tcp":{"host":"127.0.0.1","port":1234}}""")
                } else {
                    endpointDataResponse(offline, """{"active":false,"ttl_s":300}""")
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshPanorama()
        c.refreshPasses()
        c.refreshRoster()
        c.refreshPoses()
        c.refreshFuse()
        c.refreshSpectrum()
        c.refreshStatus()
        c.requestSdrLease()
        offline = true
        c.refreshPanorama()
        c.refreshPasses()
        c.refreshStatus()

        assertTrue(c.state.panoramaText.contains("1.00, 2.00"))
        assertTrue(c.state.panoramaStale)
        assertTrue(c.state.passesText.contains("A-pass"))
        assertTrue(c.state.passesStale)
        assertTrue(c.state.rosterText.contains("A-roster"))
        assertTrue(c.state.posesText.contains("位姿 1 条"))
        assertTrue(c.state.fuseText.contains("融合位姿"))
        assertTrue(c.state.spectrumText.contains("100.000 MHz"))
        assertEquals(listOf(0.8f), c.state.spectrumLevels)
        assertTrue(c.state.statusText.contains("1.00, 2.00"))
        assertTrue(c.state.hardwareText.isNotBlank())
        assertEquals(1_000L, c.state.statusUpdatedAtMs)
        assertEquals(10_000L, c.state.statusUpdatedElapsedMs)
        assertTrue(c.state.statusStale)
        assertTrue(c.state.sdrText.contains("rtl_tcp 127.0.0.1:1234"))
        assertTrue(c.state.sdrHeld)
        assertEquals("sdr-a", c.state.sdrLeaseId)

        if (changePort) c.updatePortText("8772") else c.updateHost("192.168.1.20")

        val endpoint = "${c.state.host}:${c.state.portText}"
        assertEquals(if (changePort) "127.0.0.1:8772" else "192.168.1.20:8771", endpoint)
        assertEquals("tok-a", c.state.token)
        assertTrue(c.state.paired)
        assertEquals("", c.state.panoramaText)
        assertFalse(c.state.panoramaStale)
        assertEquals("", c.state.passesText)
        assertFalse(c.state.passesStale)
        assertEquals("", c.state.rosterText)
        assertEquals("", c.state.posesText)
        assertEquals("", c.state.fuseText)
        assertEquals("", c.state.spectrumText)
        assertEquals(emptyList<Float>(), c.state.spectrumLevels)
        assertEquals("", c.state.statusText)
        assertEquals("", c.state.hardwareText)
        assertNull(c.state.statusUpdatedAtMs)
        assertNull(c.state.statusUpdatedElapsedMs)
        assertFalse(c.state.statusStale)
        assertEquals("", c.state.sdrText)
        assertFalse(c.state.sdrHeld)
        assertEquals("", c.state.sdrLeaseId)
        assertEquals("未取（在「头顶」配对后刷新全景）· $endpoint",
            GatewayFormat.stationLine(c.state))
    }

    private fun endpointDataResponse(offline: Boolean, body: String): GatewayResponse =
        if (offline) throw IOException("endpoint offline") else GatewayResponse(200, body)

    @Test
    fun stale401FromWorkerCannotClearBusyNewerPairing() {
        lateinit var c: GatewayController
        var pairCalls = 0
        val statusCalls = AtomicInteger()
        val oldStatusEntered = CountDownLatch(1)
        val oldStatusRelease = CountDownLatch(1)
        val newStatusEntered = CountDownLatch(1)
        val newStatusRelease = CountDownLatch(1)
        val responderFailure = AtomicReference<Throwable?>()
        val fake = FakeGateway { call ->
            try {
                when (call.path) {
                    "/pair" -> {
                        pairCalls++
                        GatewayResponse(200,
                            """{"token":"tok-$pairCalls","device":{"id":"dev-h"}}""")
                    }
                    "/status" -> when (statusCalls.incrementAndGet()) {
                        1 -> {
                            assertEquals("Bearer tok-1", call.headers["Authorization"])
                            oldStatusEntered.countDown()
                            check(oldStatusRelease.await(5, TimeUnit.SECONDS)) {
                                "timed out waiting to release stale 401"
                            }
                            GatewayResponse(401, """{"reason":"old token invalid"}""")
                        }
                        else -> {
                            assertEquals("Bearer tok-2", call.headers["Authorization"])
                            newStatusEntered.countDown()
                            check(newStatusRelease.await(5, TimeUnit.SECONDS)) {
                                "timed out waiting to release new status response"
                            }
                            GatewayResponse(200,
                                statusPayload(gnss = "null"))
                        }
                    }
                    else -> GatewayResponse(404, "{}")
                }
            } catch (t: Throwable) {
                responderFailure.set(t)
                throw t
            }
        }
        c = controller(fake, clock = { 1_000L }, elapsedClock = { 10_000L })
        c.updateCode("123456")
        c.pair()
        val workerFailures = AtomicReference<Throwable?>()
        fun startStatusWorker(name: String): Thread = Thread({
            try {
                c.refreshStatus()
            } catch (t: Throwable) {
                workerFailures.set(t)
            }
        }, name).apply { isDaemon = true; start() }
        val oldWorker = startStatusWorker("gateway-stale-401")
        var newWorker: Thread? = null
        try {
            assertTrue("old status request did not start",
                oldStatusEntered.await(5, TimeUnit.SECONDS))
            c.updateHost("192.168.1.20")
            c.pair()
            assertEquals("tok-2", c.state.token)
            assertTrue(c.state.paired)

            newWorker = startStatusWorker("gateway-new-status")
            assertTrue("new status request did not start",
                newStatusEntered.await(5, TimeUnit.SECONDS))
            assertTrue(c.state.busy)
            oldStatusRelease.countDown()
            oldWorker.join(5_000)

            assertFalse("stale 401 worker did not finish", oldWorker.isAlive)
            assertEquals("tok-2", c.state.token)
            assertTrue(c.state.paired)
            assertFalse(c.state.authInvalid)
            assertEquals("dev-h", c.state.deviceId)
            assertTrue("stale 401 cleared newer busy state", c.state.busy)
            assertEquals("", c.state.statusText)
            assertNull(c.state.statusUpdatedAtMs)
        } finally {
            oldStatusRelease.countDown()
            newStatusRelease.countDown()
            oldWorker.join(5_000)
            newWorker?.join(5_000)
        }

        assertFalse("new status worker did not finish", newWorker!!.isAlive)
        assertNull("status responder failed", responderFailure.get())
        assertNull("status worker failed", workerFailures.get())
        assertEquals("tok-2", c.state.token)
        assertTrue(c.state.paired)
        assertFalse(c.state.authInvalid)
        assertFalse(c.state.busy)
        assertEquals("桌面状态已更新", c.state.status)
        assertEquals(1_000L, c.state.statusUpdatedAtMs)
        assertEquals(10_000L, c.state.statusUpdatedElapsedMs)
    }

    @Test
    fun stale401FromOldHostCannotClearNewerPairing() {
        lateinit var c: GatewayController
        var pairCalls = 0
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> {
                    pairCalls++
                    GatewayResponse(200,
                        """{"token":"tok-$pairCalls","device":{"id":"dev-h"}}""")
                }
                "/status" -> {
                    assertEquals("Bearer tok-1", call.headers["Authorization"])
                    c.updateHost("192.168.1.20")
                    c.pair()
                    assertEquals("tok-2", c.state.token)
                    GatewayResponse(401, """{"reason":"old token invalid"}""")
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()

        assertEquals("192.168.1.20", c.state.host)
        assertEquals("tok-2", c.state.token)
        assertTrue(c.state.paired)
        assertFalse(c.state.authInvalid)
        assertEquals("dev-h", c.state.deviceId)
        assertFalse(c.state.busy)
        assertTrue(c.state.status.startsWith("已配对"))
    }

    @Test
    fun stalePairSuccessAfterHostChangeIsDiscarded() {
        lateinit var c: GatewayController
        val fake = FakeGateway { call ->
            assertEquals("/pair", call.path)
            c.updateHost("192.168.1.20")
            GatewayResponse(200, """{"token":"stale-token","device":{"id":"stale-device"}}""")
        }
        c = controller(fake)
        c.updateCode("123456")

        c.pair()

        assertEquals("192.168.1.20", c.state.host)
        assertEquals("", c.state.token)
        assertEquals("", c.state.deviceId)
        assertFalse(c.state.paired)
        assertFalse(c.state.busy)
        assertFalse(c.state.status.startsWith("已配对"))
    }

    @Test
    fun stalePairFailureAfterPortChangeIsDiscarded() {
        lateinit var c: GatewayController
        val fake = FakeGateway { call ->
            assertEquals("/pair", call.path)
            c.updatePortText("8772")
            throw IOException("old endpoint failed")
        }
        c = controller(fake)
        c.updateCode("123456")

        c.pair()

        assertEquals("8772", c.state.portText)
        assertEquals("", c.state.token)
        assertFalse(c.state.paired)
        assertFalse(c.state.busy)
        assertFalse(c.state.status.startsWith("配对失败"))
    }

    @Test
    fun everyAuthenticatedReadDiscardsCompletionAfterHostChange() {
        val operations = listOf<Pair<String, GatewayController.() -> Unit>>(
            "panorama" to { refreshPanorama() },
            "roster" to { refreshRoster() },
            "poses" to { refreshPoses() },
            "passes" to { refreshPasses() },
            "fuse" to { refreshFuse() },
            "spectrum" to { refreshSpectrum() },
            "status" to { refreshStatus() },
            "sdr status" to { refreshSdrStatus() },
        )
        for ((name, operation) in operations) {
            lateinit var c: GatewayController
            val fake = FakeGateway { call ->
                when (call.path) {
                    "/pair" -> GatewayResponse(200,
                        """{"token":"tok-old","device":{"id":"dev-h"}}""")
                    "/panorama" -> endpointChangeResponse(c,
                        """{"site":{"lat_deg":1.0,"lon_deg":2.0},"missing":[]}""")
                    "/roster" -> endpointChangeResponse(c,
                        """{"devices":[{"role":"lens","name":"旧名册"}]}""")
                    "/poses" -> endpointChangeResponse(c,
                        """{"poses":[{"role":"lens","az_deg":1.0}]}""")
                    "/passes" -> endpointChangeResponse(c,
                        """{"count":1,"passes":[{"name":"旧过境"}]}""")
                    "/fuse" -> endpointChangeResponse(c,
                        """{"valid":true,"az_deg":1.0,"alt_deg":2.0}""")
                    "/spectrum" -> endpointChangeResponse(c,
                        """{"center_freq_hz":100000000.0,"powers_db":[-20.0]}""")
                    "/status" -> endpointChangeResponse(c,
                        statusPayload(
                            station = """{"lat_deg":1.0,"lon_deg":2.0}""",
                            sdr = """{"connected":true,"last_update_utc":"1970-01-01T00:00:01Z"}""",
                            gnss = "null",
                        ))
                    "/sdr/lease" -> endpointChangeResponse(c,
                        """{"active":false,"ttl_s":300}""")
                    else -> GatewayResponse(404, "{}")
                }
            }
            c = controller(fake)
            c.updateCode("123456")
            c.pair()

            c.operation()

            assertEquals(name, "192.168.1.20", c.state.host)
            assertEquals(name, "", c.state.panoramaText)
            assertEquals(name, "", c.state.rosterText)
            assertEquals(name, "", c.state.posesText)
            assertEquals(name, "", c.state.passesText)
            assertEquals(name, "", c.state.fuseText)
            assertEquals(name, "", c.state.spectrumText)
            assertEquals(name, emptyList<Float>(), c.state.spectrumLevels)
            assertEquals(name, "", c.state.statusText)
            assertEquals(name, "", c.state.hardwareText)
            assertEquals(name, "", c.state.sdrText)
            assertNull(name, c.state.statusUpdatedAtMs)
            assertNull(name, c.state.statusUpdatedElapsedMs)
            assertFalse(name, c.state.busy)
            assertFalse(name, c.state.status.contains("已更新"))
        }
    }

    private fun endpointChangeResponse(c: GatewayController, body: String): GatewayResponse {
        c.updateHost("192.168.1.20")
        assertFalse(c.state.busy)
        return GatewayResponse(200, body)
    }

    // ---- Task #159：401 是鉴权失效，不是普通断网 ----

    @Test
    fun unauthorizedStatusClearsPairingAndSummariesAndStopsRequestsUntilRepair() {
        var mode = "ok"
        var pairCalls = 0
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> {
                    pairCalls++
                    GatewayResponse(200,
                        """{"token":"tok-$pairCalls","device":{"id":"dev-h"}}""")
                }
                "/panorama" -> if (mode == "unauthorized") {
                    GatewayResponse(401, """{"reason":"token invalid"}""")
                } else if (mode == "stale") {
                    GatewayResponse(503, """{"reason":"temporarily unavailable"}""")
                } else {
                    GatewayResponse(200,
                        """{"site":{"lat_deg":30.0,"lon_deg":120.0},
                           "sun":{"alt_deg":-10.0},"missing":[]}""")
                }
                "/passes" -> if (mode == "unauthorized") {
                    GatewayResponse(401, """{"reason":"token invalid"}""")
                } else if (mode == "stale") {
                    GatewayResponse(503, """{"reason":"temporarily unavailable"}""")
                } else {
                    GatewayResponse(200,
                        """{"count":1,"passes":[{"name":"ISS (ZARYA)",
                           "rise_utc":"2026-11-23T12:31:00Z","max_alt_deg":62.4}]}""")
                }
                "/roster" -> GatewayResponse(200,
                    """{"devices":[{"role":"lens","name":"手机A"}]}""")
                "/poses" -> GatewayResponse(200,
                    """{"poses":[{"role":"lens","az_deg":10.0,
                       "alt_deg":1.0,"accuracy_deg":2.0}]}""")
                "/fuse" -> GatewayResponse(200,
                    """{"valid":true,"observations":1,"az_deg":10.0,
                       "alt_deg":1.0,"accuracy_deg":2.0,"sources":["dev-lens"]}""")
                "/spectrum" -> GatewayResponse(200,
                    """{"center_freq_hz":100000000.0,"powers_db":[-20.0,-40.0]}""")
                "/status" -> if (mode == "unauthorized") {
                    GatewayResponse(401, """{"reason":"token invalid"}""")
                } else if (mode == "stale") {
                    GatewayResponse(503, """{"reason":"temporarily unavailable"}""")
                } else {
                    GatewayResponse(200,
                        statusPayload(gnss = "null"))
                }
                "/sdr/lease/v2" -> if (mode == "unauthorized") {
                    GatewayResponse(401, """{"reason":"token invalid"}""")
                } else {
                    GatewayResponse(200,
                        """{"schema":"mbdsdr.sdr-lease/2","ok":true,"renewed":false,"exclusive":true,
                           "lease":{"lease_id":"sdr-1","device_id":"dev-h",
                                    "role":"headset","name":"头显",
                                    "expires_utc":"2026-11-23T15:40:00Z"},
                           "rtl_tcp":{"host":"127.0.0.1","port":1234}}""")
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshPanorama()
        c.refreshPasses()
        c.refreshRoster()
        c.refreshPoses()
        c.refreshFuse()
        c.refreshSpectrum()
        c.refreshStatus()
        c.requestSdrLease()
        assertTrue(c.state.sdrHeld)
        assertEquals("sdr-1", c.state.sdrLeaseId)

        mode = "stale"
        c.refreshPanorama()
        c.refreshPasses()
        c.refreshStatus()
        assertTrue(c.state.panoramaStale)
        assertTrue(c.state.passesStale)
        assertTrue(c.state.statusStale)

        mode = "unauthorized"
        c.refreshStatus()
        assertEquals("鉴权失效，请重新配对", c.state.status)
        assertTrue(c.state.authInvalid)
        assertFalse(c.state.paired)
        assertFalse(c.state.busy)
        assertEquals("", c.state.token)
        assertEquals("", c.state.deviceId)
        assertEquals("", c.state.statusText)
        assertEquals("", c.state.hardwareText)
        assertNull(c.state.statusUpdatedAtMs)
        assertNull(c.state.statusUpdatedElapsedMs)
        assertEquals("", c.state.panoramaText)
        assertEquals("", c.state.passesText)
        assertEquals("", c.state.rosterText)
        assertEquals("", c.state.posesText)
        assertEquals("", c.state.fuseText)
        assertEquals("", c.state.spectrumText)
        assertEquals(emptyList<Float>(), c.state.spectrumLevels)
        assertEquals("", c.state.sdrText)
        assertFalse(c.state.sdrHeld)
        assertEquals("", c.state.sdrLeaseId)
        assertFalse(c.state.panoramaStale)
        assertFalse(c.state.passesStale)
        assertFalse(c.state.statusStale)

        val callsAfter401 = fake.calls.size
        c.refreshStatus()
        c.refreshPanorama()
        c.refreshPasses()
        c.refreshRoster()
        c.refreshPoses()
        c.refreshFuse()
        c.refreshSpectrum()
        c.refreshSdrStatus()
        c.requestSdrLease()
        c.releaseSdrLease()
        assertEquals(callsAfter401, fake.calls.size)
        assertEquals("鉴权失效，请重新配对", c.state.status)

        mode = "ok"
        c.pair()
        assertFalse(c.state.authInvalid)
        assertTrue(c.state.paired)
        assertEquals("tok-2", c.state.token)
        c.refreshStatus()
        assertTrue(c.state.statusText.isNotBlank())
        assertTrue(c.state.hardwareText.isNotBlank())
        assertTrue(c.state.statusUpdatedAtMs != null)
        assertFalse(c.state.statusStale)
        assertEquals("桌面状态已更新", c.state.status)
    }

    @Test
    fun everyAuthenticatedControllerEndpointRoutes401ToAuthInvalid() {
        val operations = listOf<Pair<String, GatewayController.() -> Unit>>(
            "status" to { refreshStatus() },
            "panorama" to { refreshPanorama() },
            "passes" to { refreshPasses() },
            "roster" to { refreshRoster() },
            "poses" to { refreshPoses() },
            "fuse" to { refreshFuse() },
            "spectrum" to { refreshSpectrum() },
            "sdr status" to { refreshSdrStatus() },
            "sdr lease" to { requestSdrLease() },
            "sdr release" to { releaseSdrLease() },
        )
        for ((name, operation) in operations) {
            var unauthorized = false
            val fake = FakeGateway { call ->
                if (call.path == "/pair") {
                    GatewayResponse(200, """{"token":"tok-h","device":{"id":"dev-h"}}""")
                } else if (call.path == "/sdr/lease/v2" && !unauthorized) {
                    GatewayResponse(200,
                        """{"schema":"mbdsdr.sdr-lease/2","ok":true,"renewed":false,"exclusive":true,
                           "lease":{"lease_id":"sdr-1","device_id":"dev-h","role":"headset",
                                    "name":"头显","expires_utc":"2026-11-23T15:40:00Z"}}""")
                } else {
                    GatewayResponse(401, """{"reason":"token invalid"}""")
                }
            }
            val c = controller(fake)
            c.updateCode("123456")
            c.pair()
            if (name == "sdr release") {
                c.requestSdrLease()
                assertEquals("sdr-1", c.state.sdrLeaseId)
            }
            unauthorized = true
            c.operation()
            assertTrue(name, c.state.authInvalid)
            assertFalse(name, c.state.paired)
            assertEquals(name, "", c.state.token)
            assertEquals(name, "", c.state.sdrLeaseId)
            assertEquals(name, "鉴权失效，请重新配对", c.state.status)
        }
    }

    @Test
    fun forbiddenStatusKeepsPairingAndUsesOrdinaryStaleFallback() {
        var statusCode = 200
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> if (statusCode == 200) {
                    GatewayResponse(200,
                        statusPayload(sdr = "null", gnss = "null"))
                } else {
                    GatewayResponse(statusCode, """{"reason":"forbidden"}""")
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()
        val lastStatus = c.state.statusText

        statusCode = 403
        c.refreshStatus()
        assertFalse(c.state.authInvalid)
        assertTrue(c.state.paired)
        assertEquals("tok-h", c.state.token)
        assertEquals(lastStatus, c.state.statusText)
        assertTrue(c.state.statusStale)
        assertTrue(c.state.status.startsWith("未联网"))
        assertTrue(c.state.status.contains("上次结果"))
    }

    // ---- M4.2 客户端：SDR 授权 ----

    @Test
    fun sdrSummaryIsHonestAboutHolderAndEndpoint() {
        val idle = JsonParser.parseString(
            """{"active":false,"ttl_s":300}""").asJsonObject
        assertEquals("SDR 授权：空闲（可签发，有效期 300s）",
            GatewayFormat.sdrSummary(idle, "dev-h"))

        val other = JsonParser.parseString(
            """{"active":true,"lease":{"device_id":"dev-2","role":"headset",
               "name":"头显2","expires_utc":"2026-11-23T15:40:00Z"}}""").asJsonObject
        assertEquals("SDR 授权：headset「头显2」占用到 15:40:00",
            GatewayFormat.sdrSummary(other, "dev-h"))

        val mine = JsonParser.parseString(
            """{"active":true,
                "lease":{"device_id":"dev-h","role":"headset","name":"头显",
                         "expires_utc":"2026-11-23T15:40:00Z"},
                "rtl_tcp":{"host":"127.0.0.1","port":1234}}""").asJsonObject
        assertEquals("SDR 授权：本机持有到 15:40:00（rtl_tcp 127.0.0.1:1234）",
            GatewayFormat.sdrSummary(mine, "dev-h"))

        val broken = JsonParser.parseString("""{"ok":true}""").asJsonObject
        assertEquals("SDR 授权：回执缺 active 字段",
            GatewayFormat.sdrSummary(broken, "dev-h"))
    }

    @Test
    fun sdrLeaseFlowUsesPairDeviceIdAndRelease() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-h","device":{"id":"dev-h","role":"headset"}}""")
                "/sdr/lease/v2" -> {
                    assertEquals("POST", call.method)
                    assertEquals("Bearer tok-h", call.headers["Authorization"])
                    val sent = JsonParser.parseString(call.body).asJsonObject
                    assertFalse(sent.has("renew_lease_id"))
                    GatewayResponse(200,
                        """{"schema":"mbdsdr.sdr-lease/2","ok":true,"renewed":false,"exclusive":true,"exclusive":true,
                           "lease":{"lease_id":"sdr-1","device_id":"dev-h",
                                    "role":"headset","name":"头显",
                                    "expires_utc":"2026-11-23T15:40:00Z"},
                           "rtl_tcp":{"host":"127.0.0.1","port":1234}}""")
                }
                "/sdr/release/v2" -> {
                    assertEquals("POST", call.method)
                    val sent = JsonParser.parseString(call.body).asJsonObject
                    assertEquals("sdr-1", sent.get("lease_id").asString)
                    GatewayResponse(200,
                        """{"schema":"mbdsdr.sdr-lease/2","ok":true,"released":true,"lease_id":"sdr-1"}""")
                }
                else -> GatewayResponse(404, """{"reason":"not found"}""")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        assertEquals("dev-h", c.state.deviceId)

        c.requestSdrLease()
        assertTrue(c.state.sdrHeld)
        assertEquals("sdr-1", c.state.sdrLeaseId)
        assertTrue(c.state.sdrText.startsWith("SDR 授权：本机持有到 15:40:00"))
        assertTrue(c.state.sdrText.contains("rtl_tcp 127.0.0.1:1234"))
        assertEquals("SDR 授权已签发", c.state.status)

        c.releaseSdrLease()
        assertFalse(c.state.sdrHeld)
        assertEquals("", c.state.sdrLeaseId)
        assertEquals("SDR 授权：本机已释放", c.state.sdrText)
        assertEquals("SDR 授权已释放", c.state.status)
    }

    private fun sdrLeaseV2Payload(
        leaseId: String,
        renewed: Boolean = false,
        deviceId: String = "dev-h",
        expires: String = "2026-11-23T15:40:00Z",
        exclusive: Boolean = true,
    ): String = """{"schema":"mbdsdr.sdr-lease/2","ok":true,"renewed":$renewed,
        "exclusive":$exclusive,
        "lease":{"lease_id":"$leaseId","device_id":"$deviceId","role":"headset",
                 "name":"头显","expires_utc":"$expires"},
        "rtl_tcp":{"host":"127.0.0.1","port":1234}}"""

    @Test
    fun sdrLeaseRenewalSendsRetainedIdAndAdoptsValidatedResponse() {
        var leaseCalls = 0
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-h","device":{"id":"dev-h"}}""")
                "/sdr/lease/v2" -> {
                    val sent = JsonParser.parseString(call.body).asJsonObject
                    leaseCalls++
                    if (leaseCalls == 1) {
                        assertFalse(sent.has("renew_lease_id"))
                        GatewayResponse(200, sdrLeaseV2Payload("sdr-1"))
                    } else {
                        assertEquals("sdr-1", sent.get("renew_lease_id").asString)
                        assertEquals("observe", sent.get("purpose").asString)
                        GatewayResponse(200, sdrLeaseV2Payload("sdr-1", renewed = true,
                            expires = "2026-11-23T15:45:00Z"))
                    }
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.requestSdrLease()
        assertEquals("sdr-1", c.state.sdrLeaseId)

        c.requestSdrLease("observe")

        assertEquals(2, leaseCalls)
        assertEquals("sdr-1", c.state.sdrLeaseId)
        assertTrue(c.state.sdrHeld)
        assertTrue(c.state.sdrText.contains("15:45:00"))
        assertEquals("SDR 授权已续租", c.state.status)
    }

    @Test
    fun sdrReleaseWithoutRetainedIdFailsLocally() {
        val fake = FakeGateway { call ->
            if (call.path == "/pair") {
                GatewayResponse(200, """{"token":"tok-h","device":{"id":"dev-h"}}""")
            } else {
                GatewayResponse(200, sdrLeaseV2Payload("must-not-adopt"))
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()

        c.releaseSdrLease()

        assertEquals(listOf("/pair"), fake.calls.map { it.path })
        assertEquals("", c.state.sdrLeaseId)
        assertFalse(c.state.sdrHeld)
        assertFalse(c.state.busy)
        assertTrue(c.state.status.contains("没有可释放的租约 ID"))
    }

    @Test
    fun sdrIssuanceRejectsNonExclusiveReceipt() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-h","device":{"id":"dev-h"}}""")
                "/sdr/lease/v2" -> GatewayResponse(
                    200, sdrLeaseV2Payload("must-not-adopt", exclusive = false))
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()

        c.requestSdrLease()

        assertEquals("", c.state.sdrLeaseId)
        assertFalse(c.state.sdrHeld)
        assertFalse(c.state.busy)
        assertTrue(c.state.status.contains("exclusive"))
    }

    @Test
    fun renewalMustConfirmSameRetainedLeaseId() {
        var leaseCalls = 0
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-h","device":{"id":"dev-h"}}""")
                "/sdr/lease/v2" -> GatewayResponse(
                    200,
                    if (++leaseCalls == 1) sdrLeaseV2Payload("sdr-1")
                    else sdrLeaseV2Payload("sdr-new", renewed = false),
                )
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.requestSdrLease()
        assertEquals("sdr-1", c.state.sdrLeaseId)

        c.requestSdrLease()

        assertEquals("sdr-1", c.state.sdrLeaseId)
        assertTrue(c.state.sdrHeld)
        assertFalse(c.state.busy)
        assertTrue(c.state.status.contains("SDR 授权失败"))
    }

    @Test
    fun noLeaseReleaseIsIdempotentAndClearsRetainedId() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-h","device":{"id":"dev-h"}}""")
                "/sdr/lease/v2" -> GatewayResponse(200, sdrLeaseV2Payload("sdr-1"))
                "/sdr/release/v2" -> GatewayResponse(
                    200,
                    """{"schema":"mbdsdr.sdr-lease/2","ok":true,"released":false,
                        "lease_id":"sdr-1","reason":"当前没有生效的 SDR 授权"}""",
                )
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.requestSdrLease()

        c.releaseSdrLease()

        assertEquals("", c.state.sdrLeaseId)
        assertFalse(c.state.sdrHeld)
        assertFalse(c.state.busy)
        assertTrue(c.state.status.contains("已释放"))
    }

    @Test
    fun authoritativeInactiveStatusClearsRetainedLeaseId() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-h","device":{"id":"dev-h"}}""")
                "/sdr/lease/v2" -> GatewayResponse(200, sdrLeaseV2Payload("sdr-1"))
                "/sdr/lease" -> GatewayResponse(
                    200,
                    """{"schema":"mbdsdr.sdr-lease/1","active":false,
                        "lease":null,"ttl_s":300}""",
                )
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.requestSdrLease()
        assertEquals("sdr-1", c.state.sdrLeaseId)

        c.refreshSdrStatus()

        assertEquals("", c.state.sdrLeaseId)
        assertFalse(c.state.sdrHeld)
        assertFalse(c.state.busy)
    }

    @Test
    fun sdrConflictNeverAdoptsLeaseIdFromErrorPayload() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-h","device":{"id":"dev-h"}}""")
                "/sdr/lease/v2" -> GatewayResponse(409,
                    """{"error":"sdr_leased","lease_id":"top-level-conflict-id",
                        "lease":{"lease_id":"nested-conflict-id","device_id":"dev-2",
                                 "role":"headset","name":"其他设备"},
                        "reason":"SDR 已被其他设备占用"}""")
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()

        c.requestSdrLease()

        assertEquals("", c.state.sdrLeaseId)
        assertFalse(c.state.sdrHeld)
        assertEquals("", c.state.sdrText)
        assertTrue(c.state.status.contains("SDR 授权失败"))
        assertTrue(c.state.status.contains("已被"))
        assertFalse(c.state.status.contains("已签发"))
        assertFalse(c.state.status.contains("已续租"))
    }

    @Test
    fun staleRenewalAndReleaseConflictsKeepRetainedIdAndLastGoodSummary() {
        var leaseCalls = 0
        var stale = false
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-h","device":{"id":"dev-h"}}""")
                "/sdr/lease/v2" -> {
                    leaseCalls++
                    if (stale) {
                        GatewayResponse(409,
                            """{"error":"sdr_lease_stale","lease_id":"newer-server-id",
                                "reason":"租约 ID 已陈旧"}""")
                    } else {
                        GatewayResponse(200, sdrLeaseV2Payload("sdr-1"))
                    }
                }
                "/sdr/release/v2" -> GatewayResponse(409,
                    """{"error":"sdr_lease_stale","lease_id":"newer-server-id",
                        "reason":"释放 ID 与当前租约不匹配"}""")
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.requestSdrLease()
        val lastGood = c.state.sdrText
        stale = true

        c.requestSdrLease()
        assertEquals("sdr-1", c.state.sdrLeaseId)
        assertTrue(c.state.sdrHeld)
        assertEquals(lastGood, c.state.sdrText)
        assertTrue(c.state.status.contains("SDR 授权失败"))
        assertFalse(c.state.status.contains("已续租"))

        c.releaseSdrLease()
        assertEquals("sdr-1", c.state.sdrLeaseId)
        assertTrue(c.state.sdrHeld)
        assertEquals(lastGood, c.state.sdrText)
        assertTrue(c.state.status.contains("SDR 释放失败"))
        assertFalse(c.state.status.contains("已释放"))
        assertEquals(2, leaseCalls)
    }

    @Test
    fun staleReleaseResponseCannotClearNewerLeaseId() {
        lateinit var c: GatewayController
        val releaseEntered = CountDownLatch(1)
        val releaseResponse = CountDownLatch(1)
        val workerFailure = AtomicReference<Throwable?>()
        var leaseCalls = 0
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-h","device":{"id":"dev-h"}}""")
                "/sdr/lease/v2" -> {
                    leaseCalls++
                    GatewayResponse(200, sdrLeaseV2Payload(if (leaseCalls == 1) "sdr-old" else "sdr-new",
                        renewed = false))
                }
                "/sdr/release/v2" -> {
                    assertEquals("sdr-old", JsonParser.parseString(call.body).asJsonObject
                        .get("lease_id").asString)
                    releaseEntered.countDown()
                    check(releaseResponse.await(5, TimeUnit.SECONDS)) {
                        "timed out waiting to release stale response"
                    }
                    GatewayResponse(409, """{"error":"sdr_lease_stale","reason":"旧租约已替换"}""")
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.requestSdrLease()
        assertEquals("sdr-old", c.state.sdrLeaseId)
        val worker = Thread({
            try {
                c.releaseSdrLease()
            } catch (t: Throwable) {
                workerFailure.set(t)
            }
        }, "gateway-stale-release").apply { isDaemon = true; start() }
        try {
            assertTrue(releaseEntered.await(5, TimeUnit.SECONDS))
            c.updateHost("192.168.1.21")
            c.requestSdrLease()
            assertEquals("sdr-new", c.state.sdrLeaseId)
            assertEquals("SDR 授权已签发", c.state.status)
        } finally {
            releaseResponse.countDown()
            worker.join(5_000)
        }

        assertFalse(worker.isAlive)
        assertNull(workerFailure.get())
        assertEquals("sdr-new", c.state.sdrLeaseId)
        assertTrue(c.state.sdrHeld)
        assertEquals("SDR 授权已签发", c.state.status)
        assertFalse(c.state.status.contains("已释放"))
    }

    @Test
    fun sdrStatusSummaryNeverAdoptsLeaseId() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-h","device":{"id":"dev-h"}}""")
                "/sdr/lease" -> {
                    assertEquals("GET", call.method)
                    GatewayResponse(200,
                        """{"schema":"mbdsdr.sdr-lease/1","active":true,
                            "lease":{"lease_id":"status-only-id","device_id":"dev-h",
                                     "role":"headset","name":"头显",
                                     "expires_utc":"2026-11-23T15:40:00Z"},
                            "rtl_tcp":{"host":"127.0.0.1","port":1234}}""")
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()

        c.refreshSdrStatus()

        assertEquals("", c.state.sdrLeaseId)
        assertTrue(c.state.sdrHeld)
        assertTrue(c.state.sdrText.contains("本机持有"))
        assertEquals(listOf("/pair", "/sdr/lease"), fake.calls.map { it.path })
    }

    @Test
    fun successfulRePairClearsPreviousLeaseId() {
        var pairCalls = 0
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> {
                    pairCalls++
                    GatewayResponse(200,
                        """{"token":"tok-$pairCalls","device":{"id":"dev-h"}}""")
                }
                "/sdr/lease/v2" -> GatewayResponse(200, sdrLeaseV2Payload("sdr-1"))
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.requestSdrLease()
        assertEquals("sdr-1", c.state.sdrLeaseId)

        c.pair()

        assertEquals("tok-2", c.state.token)
        assertEquals("", c.state.sdrLeaseId)
        assertFalse(c.state.sdrHeld)
        assertEquals("", c.state.sdrText)
    }

    @Test
    fun successfulIssuanceMustMatchSchemaDeviceAndLeaseId() {
        val payloads = listOf(
            sdrLeaseV2Payload("wrong-schema").replace("mbdsdr.sdr-lease/2", "mbdsdr.sdr-lease/1"),
            sdrLeaseV2Payload("other-device", deviceId = "dev-2"),
            """{"schema":"mbdsdr.sdr-lease/2","ok":true,"renewed":false,"exclusive":true,
                "lease":{"device_id":"dev-h","role":"headset","name":"头显"}}""",
        )
        for (payload in payloads) {
            val fake = FakeGateway { call ->
                if (call.path == "/pair") {
                    GatewayResponse(200, """{"token":"tok-h","device":{"id":"dev-h"}}""")
                } else {
                    GatewayResponse(200, payload)
                }
            }
            val c = controller(fake)
            c.updateCode("123456")
            c.pair()

            c.requestSdrLease()

            assertEquals(payload, "", c.state.sdrLeaseId)
            assertFalse(payload, c.state.sdrHeld)
            assertEquals(payload, "", c.state.sdrText)
            assertTrue(payload, c.state.status.contains("SDR 授权失败"))
            assertFalse(payload, c.state.busy)
        }
    }

    @Test
    fun sdrLeaseConflictSurfacesReasonAndKeepsNotHeld() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-h","device":{"id":"dev-h"}}""")
                "/sdr/lease/v2" -> GatewayResponse(409,
                    """{"error":"sdr_leased","reason":"SDR 已被 headset（dev-2）占用到 15:40:00"}""")
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.requestSdrLease()
        assertFalse(c.state.sdrHeld)
        assertTrue(c.state.status.contains("SDR 授权失败"))
        assertTrue(c.state.status.contains("已被"))
    }

    @Test
    fun sdrStatusRefreshesSummary() {
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200,
                    """{"token":"tok-h","device":{"id":"dev-h"}}""")
                "/sdr/lease" -> GatewayResponse(200,
                    """{"active":false,"ttl_s":300}""")
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshSdrStatus()
        assertEquals("SDR 授权：空闲（可签发，有效期 300s）", c.state.sdrText)
        assertEquals("SDR 授权已更新", c.state.status)
    }

    // ---- M3.2 消费端：融合位姿一行 ----

    @Test
    fun fuseSummaryValidAndInvalid() {
        val valid = JsonParser.parseString(
            """{"schema":"mbdsdr.pose-fusion/1","valid":true,"level":"fused",
               "observations":2,"az_deg":108.75,"alt_deg":43.2,
               "accuracy_deg":0.87,"sources":["dev-lens","dev-eye"]}""").asJsonObject
        assertEquals(
            "融合位姿：方位 108.8° 高度 43.2° · 精度 0.87° · 2 条（dev-lens, dev-eye）",
            GatewayFormat.fuseSummary(valid),
        )

        val invalid = JsonParser.parseString(
            """{"valid":false,"reason":"observations 为空","az_deg":null}""").asJsonObject
        assertEquals("融合位姿：不可用（observations 为空）",
            GatewayFormat.fuseSummary(invalid))

        val broken = JsonParser.parseString("""{"observations":0}""").asJsonObject
        assertEquals("融合位姿：回执缺 valid 字段",
            GatewayFormat.fuseSummary(broken))
    }

    @Test
    fun fuseFixOnlyAcceptsValidInRangePose() {
        fun json(s: String) = JsonParser.parseString(s).asJsonObject
        val ok = GatewayFormat.fuseFix(
            json("""{"valid":true,"az_deg":108.75,"alt_deg":43.2}"""),
        )
        assertEquals(108.75, ok?.first ?: 0.0, 1e-9)
        assertEquals(43.2, ok?.second ?: 0.0, 1e-9)
        assertNull(GatewayFormat.fuseFix(json("""{"valid":false,"reason":"observations 为空"}""")))
        assertNull(GatewayFormat.fuseFix(json("""{"valid":true,"az_deg":400.0,"alt_deg":10.0}""")))
        assertNull(GatewayFormat.fuseFix(json("""{"valid":true,"az_deg":10.0,"alt_deg":-95.0}""")))
        assertNull(GatewayFormat.fuseFix(json("""{"valid":true,"az_deg":null,"alt_deg":10.0}""")))
        assertNull(GatewayFormat.fuseFix(json("""{}""")))
    }

    @Test
    fun fusedAimRejectsStaleOrMissingPose() {
        val fresh = GatewayUiState(
            fusedAzDeg = 12.3, fusedAltDeg = 45.6, fuseUpdatedUnix = 1_000L)
        val target = GatewayFormat.fusedAimTarget(fresh, nowUnix = 1_005L)
        assertEquals(12.3, target?.first ?: 0.0, 1e-9)
        assertEquals(45.6, target?.second ?: 0.0, 1e-9)
        // 超过 10 秒就当陈旧；本机时钟比融合时间早太多也不信。
        assertNull(GatewayFormat.fusedAimTarget(fresh, nowUnix = 1_011L))
        assertNull(GatewayFormat.fusedAimTarget(fresh, nowUnix = 900L))
        assertNull(GatewayFormat.fusedAimTarget(GatewayUiState(), nowUnix = 1_000L))
        assertNull(GatewayFormat.fusedAimTarget(
            fresh.copy(fusedAzDeg = null), nowUnix = 1_005L))
    }

    @Test
    fun refreshFuseStoresAimTargetAndClearsWhenInvalid() {
        var body = """{"schema":"mbdsdr.pose-fusion/1","valid":true,"az_deg":108.75,
            "alt_deg":43.2,"accuracy_deg":0.87,"observations":2,"sources":["a"]}"""
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/fuse" -> GatewayResponse(200, body)
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake, clock = { 50_000L })
        c.updateCode("123456")
        c.pair()
        c.refreshFuse()
        assertEquals(108.75, c.state.fusedAzDeg ?: 0.0, 1e-9)
        assertEquals(43.2, c.state.fusedAltDeg ?: 0.0, 1e-9)
        assertEquals(50L, c.state.fuseUpdatedUnix)

        body = """{"valid":false,"reason":"observations 为空"}"""
        c.refreshFuse()
        assertNull(c.state.fusedAzDeg)
        assertNull(c.state.fusedAltDeg)
        assertEquals(0L, c.state.fuseUpdatedUnix)
    }

    @Test
    fun refreshFuseSurfacesReasonAndValue() {
        var fused = """{"valid":false,"reason":"observations 为空"}"""
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/fuse" -> {
                    assertEquals("Bearer tok-h", call.headers["Authorization"])
                    GatewayResponse(200, fused)
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()

        c.refreshFuse()
        assertEquals("融合位姿：不可用（observations 为空）", c.state.fuseText)
        assertEquals("融合位姿已更新", c.state.status)

        fused = """{"valid":true,"observations":2,"az_deg":110.0,"alt_deg":44.0,
                    "accuracy_deg":1.5,"sources":["dev-lens","dev-eye"]}"""
        c.refreshFuse()
        assertTrue(c.state.fuseText.startsWith("融合位姿：方位 110.0°"))
        assertTrue(c.state.fuseText.contains("2 条"))
        assertFalse(c.state.busy)
    }

    // ---- M2.6 消费端：桌面只读频谱快照 ----

    @Test
    fun spectrumSummarySaysReadonlyAndMarksStale() {
        val full = JsonParser.parseString(
            """{"schema":"mbdsdr.spectrum-snapshot/1","readonly":true,
               "realtime":false,"center_freq_hz":100000000.0,
               "sample_rate_hz":2400000.0,"bins":512,
               "peak_freq_hz":100125000.0,"peak_power_db":-20.5,
               "noise_floor_db":-70.0,"age_s":0.4,"stale":false}""").asJsonObject
        assertEquals(
            "频谱快照（只读·非实时）：100.000 MHz · 2.40 MS/s · 512 bin"
                + " · 峰值 100.125 MHz -20.5 dB · 噪声底 -70.0 dB · 帧龄 0.4 s",
            GatewayFormat.spectrumSummary(full),
        )

        val stale = JsonParser.parseString(
            """{"center_freq_hz":100000000.0,"age_s":9.5,"stale":true}""").asJsonObject
        assertTrue(GatewayFormat.spectrumSummary(stale).endsWith("（帧已过期）"))

        val minimal = JsonParser.parseString(
            """{"schema":"mbdsdr.spectrum-snapshot/1"}""").asJsonObject
        assertEquals(
            "频谱快照（只读·非实时）：— · — · — bin · 峰值 — —"
                + " · 噪声底 — · 帧龄 未知",
            GatewayFormat.spectrumSummary(minimal),
        )
    }

    @Test
    fun refreshSpectrumShowsSnapshotOrHonest503() {
        var payload = """{"schema":"mbdsdr.spectrum-snapshot/1","readonly":true,
                          "realtime":false,"center_freq_hz":100000000.0,
                          "sample_rate_hz":1000000.0,"bins":4,
                          "powers_db":[-20.0,null,-60.0,10.0],
                          "peak_freq_hz":100250000.0,"peak_power_db":-30.0,
                          "noise_floor_db":-90.0,"age_s":0.2,"stale":false}"""
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/spectrum" -> {
                    assertEquals("Bearer tok-h", call.headers["Authorization"])
                    if (payload.startsWith("{")) GatewayResponse(200, payload)
                    else GatewayResponse(503,
                        """{"error":"spectrum_unavailable","reason":"桌面当前没有可读的频谱帧"}""")
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()

        c.refreshSpectrum()
        assertTrue(c.state.spectrumText.startsWith("频谱快照（只读·非实时）：100.000 MHz"))
        assertTrue(c.state.spectrumText.contains("100.250 MHz -30.0 dB"))
        assertEquals(listOf(0.8f, 0f, 0.4f, 1f), c.state.spectrumLevels)
        assertEquals("频谱快照已更新", c.state.status)

        payload = "missing"
        val before = c.state.spectrumText
        c.refreshSpectrum()
        assertEquals(before, c.state.spectrumText)  // 失败不改写成假快照
        assertEquals(listOf(0.8f, 0f, 0.4f, 1f), c.state.spectrumLevels)
        assertTrue(c.state.status.contains("频谱快照失败"))
        assertTrue(c.state.status.contains("没有可读"))
        assertFalse(c.state.busy)
    }

    // ---- M2.5 消费端：桌面状态 ----

    @Test
    fun statusSummaryIsHonestAboutProbeAndMissing() {
        val full = JsonParser.parseString(
            """{"schema":"mbdsdr.desktop-status/1",
               "station":{"lat_deg":45.0,"lon_deg":120.0,"alt_m":10.0,
                          "source_kind":"gnss"},
               "sdr":{"rtl_tcp":{"host":"127.0.0.1","port":1234},
                      "dongle_probed":false},"missing":[]}""").asJsonObject
        assertEquals(
            "桌面状态：站址 45.00, 120.00（GNSS） · SDR —（未检测到 SDR 硬件，更新 —）"
                + " · rtl_tcp 127.0.0.1:1234 · 租约 — · GNSS — · 缺项 —",
            GatewayFormat.statusSummary(full),
        )

        val empty = JsonParser.parseString(
            """{"station":null,"sdr":null,"missing":["station","sdr"]}""")
            .asJsonObject
        assertEquals(
            "桌面状态：站址 — · SDR — · rtl_tcp — · 租约 — · GNSS —"
                + " · 缺项 station, sdr",
            GatewayFormat.statusSummary(empty),
        )
    }

    @Test
    fun statusSummaryStationSourceIsStrictThreeState() {
        fun summary(station: String): String = GatewayFormat.statusSummary(
            JsonParser.parseString("""{"station":$station,"missing":[]}""")
                .asJsonObject)

        assertTrue(summary("""{"lat_deg":1.0,"lon_deg":2.0,"source_kind":"gnss"}""")
            .startsWith("桌面状态：站址 1.00, 2.00（GNSS）"))
        assertTrue(summary("""{"lat_deg":1.0,"lon_deg":2.0,"source_kind":"manual"}""")
            .startsWith("桌面状态：站址 1.00, 2.00（手填）"))
        assertTrue(summary("""{"lat_deg":1.0,"lon_deg":2.0,"source_kind":"none"}""")
            .startsWith("桌面状态：站址 1.00, 2.00（未知）"))
        // 老网关没有 source_kind，说明文字也不是三态词：只能写未知。
        assertTrue(summary("""{"lat_deg":1.0,"lon_deg":2.0,"source":"配置"}""")
            .startsWith("桌面状态：站址 1.00, 2.00（未知）"))
        assertTrue(summary("""{"lat_deg":1.0,"lon_deg":2.0}""")
            .startsWith("桌面状态：站址 1.00, 2.00（未知）"))
        // 手填绝不能被读成 GNSS 定位。
        assertFalse(summary("""{"lat_deg":1.0,"lon_deg":2.0,"source_kind":"manual"}""")
            .contains("GNSS）"))
        // 站址为 null / 类型错误：不写来源，也不在「—」后面拼括号。
        assertTrue(summary("null").startsWith("桌面状态：站址 —"))
        assertTrue(summary("""[1,2]""").startsWith("桌面状态：站址 —"))
    }

    @Test
    fun gnssFixOnlyAcceptsRealBooleans() {
        fun parse(text: String) = JsonParser.parseString(text).asJsonObject
        assertEquals(true, GatewayFormat.gnssFix(parse("""{"gnss":{"fix":true}}""")))
        assertEquals(false, GatewayFormat.gnssFix(parse("""{"gnss":{"fix":false}}""")))
        // 「不知道」不能被读成「已定位」。
        assertNull(GatewayFormat.gnssFix(parse("""{"gnss":{"fix":"true"}}""")))
        assertNull(GatewayFormat.gnssFix(parse("""{"gnss":{}}""")))
        assertNull(GatewayFormat.gnssFix(parse("""{"gnss":null}""")))
        assertNull(GatewayFormat.gnssFix(parse("""{}""")))
    }

    @Test
    fun refreshStatusCarriesGnssFixIntoState() {
        var fix = "false"
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> GatewayResponse(
                    200,
                    statusPayload(
                        gnss = """{"connected":true,"fix":$fix,
                                  "last_update_utc":"1970-01-01T00:00:01Z"}"""
                    ),
                )
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()
        assertEquals(false, c.state.gnssFix)
        fix = "true"
        c.refreshStatus()
        assertEquals(true, c.state.gnssFix)
    }

    @Test
    fun gnssFixAgeOnlyAcceptsFiniteNumbers() {
        fun parse(text: String) = JsonParser.parseString(text).asJsonObject
        assertEquals(12.5, GatewayFormat.gnssFixAgeS(
            parse("""{"gnss":{"fix_age_s":12.5}}"""))!!, 1e-9)
        // 0 合法（刚刚定位），负数是权威端时钟回拨——照原样给，由格式化层写字面。
        assertEquals(0.0, GatewayFormat.gnssFixAgeS(
            parse("""{"gnss":{"fix_age_s":0}}"""))!!, 1e-9)
        assertEquals(-3.0, GatewayFormat.gnssFixAgeS(
            parse("""{"gnss":{"fix_age_s":-3}}"""))!!, 1e-9)
        // 缺字段/字符串/布尔/对象一律 null，不猜年龄。
        assertNull(GatewayFormat.gnssFixAgeS(parse("""{"gnss":{}}""")))
        assertNull(GatewayFormat.gnssFixAgeS(
            parse("""{"gnss":{"fix_age_s":"12"}}""")))
        assertNull(GatewayFormat.gnssFixAgeS(
            parse("""{"gnss":{"fix_age_s":true}}""")))
        assertNull(GatewayFormat.gnssFixAgeS(parse("""{"gnss":{"fix_age_s":null}}""")))
        assertNull(GatewayFormat.gnssFixAgeS(parse("""{}""")))
    }

    @Test
    fun refreshStatusCarriesGnssFixAgeIntoState() {
        var age = "null"
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> GatewayResponse(
                    200,
                    statusPayload(
                        gnss = """{"connected":true,"fix":true,
                                  "fix_age_s":$age,
                                  "last_update_utc":"1970-01-01T00:00:01Z"}"""
                    ),
                )
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()
        c.refreshStatus()
        assertNull(c.state.gnssFixAgeS)
        age = "42.0"
        c.refreshStatus()
        assertEquals(42.0, c.state.gnssFixAgeS!!, 1e-9)
        // 老网关不回该字段时清回 null，不沿用上一次的年龄。
        age = "null"
        c.refreshStatus()
        assertNull(c.state.gnssFixAgeS)
    }

    @Test
    fun statusSummaryShowsLiveSdrAndGnssWithoutGnssCoordinates() {
        val full = JsonParser.parseString(
            """{"schema":"mbdsdr.desktop-status/1",
               "station":{"lat_deg":45.0,"lon_deg":120.0},
               "sdr":{"connected":true,"device":"RTL-SDR","stalled":true,
                      "last_read_reason":"读超时",
                      "last_update_utc":"2026-11-26T06:00:00Z",
                      "data_age_s":6.0,
                      "reason":"设备读停顿",
                      "reconnect":{"enabled":true,"attempts":2,
                                  "max_attempts":5,"next_retry_in_s":3.5},
                      "rtl_tcp":{"host":"127.0.0.1","port":1234},
                      "lease_active":true,
                      "lease":{"device_id":"dev-h","role":"headset",
                               "name":"头显","expires_utc":"2026-11-26T06:10:00Z"}},
               "gnss":{"connected":true,"port":"COM10","fix":true,
                       "satellites":8,"hdop":0.8,"antenna":"ok",
                       "last_update_utc":"2026-11-26T06:00:01Z",
                       "fix_age_s":1.5,"time_source":"pps",
                       "lat_deg":12.34,"lon_deg":56.78},
               "missing":[]}""").asJsonObject
        val text = GatewayFormat.statusSummary(full)
        assertTrue(text, text.startsWith("桌面状态：站址 45.00, 120.00"))
        assertTrue(text, text.contains("SDR 在线·读停顿"))
        assertTrue(text, text.contains("RTL-SDR"))
        assertTrue(text, text.contains("读超时"))
        assertTrue("读停顿要说清多久没数据", text.contains("距上次数据 6 s"))
        assertTrue(text, text.contains("2026-11-26T06:00:00Z"))
        assertTrue(text, text.contains("rtl_tcp 127.0.0.1:1234"))
        assertTrue(text, text.contains("租约 headset「头显」到 06:10:00"))
        assertTrue(text, text.contains("GNSS 在线·已定位"))
        assertTrue(text, text.contains("COM10"))
        assertTrue(text, text.contains("卫星 8"))
        assertTrue(text, text.contains("HDOP 0.8"))
        assertTrue("天线正常也要写出来（GNSS 真插着）", text.contains("天线 正常"))
        assertTrue("已定位要说清多久前定位的", text.contains("定位 1.5 s 前"))
        assertTrue("时基要说清是不是 GNSS 授时", text.contains("时基 GNSS-PPS"))
        assertTrue(text, text.contains("2026-11-26T06:00:01Z"))
        assertFalse(text, text.contains("12.34"))
        assertFalse(text, text.contains("56.78"))

        // 旧网关别名：gnss=nmea（gnss_timestamps 文档口径），不猜成 PPS。
        val legacy = JsonParser.parseString(
            """{"gnss":{"connected":true,"fix":true,"time_source":"gnss"}}""")
            .asJsonObject
        assertTrue(
            GatewayFormat.statusSummary(legacy),
            GatewayFormat.statusSummary(legacy).contains("时基 GNSS-NMEA"),
        )
    }

    @Test
    fun statusSummaryRejectsNonPhysicalGnssReadings() {
        // 卫星数负数、HDOP=0 都不是可信读数：三端同口径写「—」。
        val json = JsonParser.parseString(
            """{"gnss":{"connected":true,"fix":true,
                      "satellites":-1,"hdop":0.0,
                      "last_update_utc":"2026-11-26T06:00:01Z"}}""").asJsonObject
        val text = GatewayFormat.statusSummary(json)
        assertTrue(text, text.contains("卫星 —"))
        assertTrue(text, text.contains("HDOP —"))
    }

    @Test
    fun statusSummarySeparatesOfflineReconnectAndWaitingFix() {
        val json = JsonParser.parseString(
            """{"sdr":{"connected":false,"device":null,"stalled":false,
                      "last_update_utc":null,"reason":"设备已断开",
                      "reconnect":{"enabled":true,"attempts":2,
                                  "max_attempts":5,"next_retry_in_s":3.0}},
               "gnss":{"connected":true,"port":"COM10","fix":false,
                       "satellites":null,"hdop":null,"antenna":"open",
                       "time_source":"none",
                       "last_update_utc":"2026-11-26T06:00:01Z"},
               "missing":["sdr.device"]}""").asJsonObject
        val text = GatewayFormat.statusSummary(json)
        assertTrue(text, text.contains("SDR 离线·自动重连第 2 次（3s 后）"))
        assertTrue(text, text.contains("GNSS 在线·等待定位"))
        assertTrue("等不到定位时要能看出天线开路", text.contains("天线 开路"))
        assertTrue("没授时也要明说，别让人以为时基可信",
            text.contains("时基 本机时钟（未授时）"))
        assertTrue(text, text.contains("卫星 —"))
        assertTrue(text, text.contains("HDOP —"))
        assertTrue(text, text.contains("缺项 sdr.device"))
        assertFalse(text, text.contains("SDR 在线"))
        assertFalse(text, text.contains("GNSS 在线·已定位"))
    }

    @Test
    fun statusSummarySeparatesPortOpenNoDataFromUnplugged() {
        // 权威端把「口开着却收不到数据」放在 gnss.port_error（桌面面板、桌面一句话版、
        // 手机摘要都已据此细分）。头显只写「离线」的话，用户会去拔一根插着的线。
        val opened = JsonParser.parseString(
            """{"gnss":{"connected":false,"port":"COM6","fix":false,
                      "port_error":"串口 COM6 已打开，但 5 s 内没有收到任何数据：检查波特率/接线"}}""")
            .asJsonObject
        val text = GatewayFormat.statusSummary(opened)
        assertTrue(text, text.contains("串口开着但没数据"))
        assertTrue(text, text.contains("5 s 内没有收到任何数据"))
        assertTrue(
            "先说结论再说原因：原因要排在端口/读数之前",
            text.indexOf("串口开着但没数据") < text.indexOf("端口 COM6"),
        )

        // 没有原因（真没连）时不加这句，否则会把「没插」说成「口开着」。
        val unplugged = JsonParser.parseString(
            """{"gnss":{"connected":false,"port":"COM6","fix":false}}""").asJsonObject
        assertFalse(
            GatewayFormat.statusSummary(unplugged),
            GatewayFormat.statusSummary(unplugged).contains("串口开着但没数据"),
        )

        // 已连接时旧原因不占位：自愈之后不该继续吓人。
        val healed = JsonParser.parseString(
            """{"gnss":{"connected":true,"fix":true,"port":"COM6",
                      "port_error":"旧的串口错误"}}""").asJsonObject
        assertFalse(GatewayFormat.statusSummary(healed),
            GatewayFormat.statusSummary(healed).contains("旧的串口错误"))

        // HUD 那条「硬件行」走 hardwareSummary（LinkLine 直接转述它），
        // 不是 statusSummary：同一个原因必须也出现在这条入口上。
        val hud = GatewayFormat.hardwareSummary(opened)
        assertTrue(hud, hud.contains("串口开着但没数据"))
        assertTrue(hud, hud.contains("5 s 内没有收到任何数据"))
        assertFalse(hud, hud.contains("站址"))  // 硬件行不携带站址坐标口径
    }

    @Test
    fun statusSummaryShowsReconnectLastErrorAndTruncatesIt() {
        // 重连只报「第 N 次」等于让用户猜为什么一直连不上（与桌面一句话版同口径）。
        val json = JsonParser.parseString(
            """{"sdr":{"connected":false,
                      "reconnect":{"enabled":true,"attempts":3,"next_retry_in_s":2.0,
                                  "last_error":"OSError: [Errno 13] Access is denied"}}}""")
            .asJsonObject
        val text = GatewayFormat.statusSummary(json)
        assertTrue(text, text.contains("自动重连第 3 次（2s 后）"))
        assertTrue(text, text.contains("最近错误：OSError"))
        assertTrue(text, text.contains("Access is denied"))

        // 长原因截断但保留开头：不能把整段堆进一行。
        val long = "X".repeat(200)
        val truncated = GatewayFormat.statusSummary(
            JsonParser.parseString(
                """{"sdr":{"connected":false,
                          "reconnect":{"enabled":true,"attempts":1,"last_error":"$long"}}}""")
                .asJsonObject,
        )
        assertTrue(truncated, truncated.contains("…"))
        assertFalse(truncated, truncated.contains("X".repeat(100)))

        // 只有原因、没有次数时也要报：head 退成「等待重连」，原因不能丢。
        val onlyError = GatewayFormat.statusSummary(
            JsonParser.parseString(
                """{"sdr":{"connected":false,
                          "reconnect":{"enabled":true,"last_error":"TimeoutError: 打开超时"}}}""")
                .asJsonObject,
        )
        assertTrue(onlyError, onlyError.contains("等待重连"))
        assertTrue(onlyError, onlyError.contains("TimeoutError"))

        // HUD 硬件行同一口径：重连原因不能只在「完整状态行」里有。
        val hud = GatewayFormat.hardwareSummary(
            JsonParser.parseString(
                """{"sdr":{"connected":false,
                          "reconnect":{"enabled":true,"attempts":3,
                                      "last_error":"OSError: 设备被占用"}}}""")
                .asJsonObject,
        )
        assertTrue(hud, hud.contains("自动重连第 3 次"))
        assertTrue(hud, hud.contains("最近错误：OSError"))
    }

    @Test
    fun statusSummarySaysStoppedInsteadOfStillRetrying() {
        // 达到重试上限后 supervisor 写 stopped_reason；此时再写「第 N 次 / N s 后」
        // 会被读成「它还在试」。桌面一句话版与手机设置页已按「重连已停（原因）」，
        // 头显摘要必须同口径。
        val json = JsonParser.parseString(
            """{"sdr":{"connected":false,
                      "reconnect":{"enabled":true,"attempts":5,"next_retry_in_s":8.0,
                                  "stopped_reason":"达到重试上限（5 次）",
                                  "last_error":"OSError: [Errno 13] Access is denied"}}}""")
            .asJsonObject
        val text = GatewayFormat.statusSummary(json)
        assertTrue(text, text.contains("重连已停（达到重试上限（5 次））"))
        assertFalse(text, text.contains("自动重连第"))
        assertFalse(text, text.contains("s 后"))

        // HUD 硬件行同一口径：不能只在完整状态行里说停。
        val hud = GatewayFormat.hardwareSummary(json)
        assertTrue(hud, hud.contains("重连已停（达到重试上限（5 次））"))
        assertFalse(hud, hud.contains("自动重连第"))

        // 空白 stopped_reason 不能当成「已停」，仍按在等写。
        val blank = JsonParser.parseString(
            """{"sdr":{"connected":false,
                      "reconnect":{"enabled":true,"attempts":2,
                                  "next_retry_in_s":3.0,"stopped_reason":"   "}}}""")
            .asJsonObject
        val blankText = GatewayFormat.statusSummary(blank)
        assertTrue(blankText, blankText.contains("自动重连第 2 次"))
    }

    @Test
    fun statusSummaryTreatsMalformedOrMissingFieldsAsUnknown() {
        val malformed = JsonParser.parseString(
            """{"sdr":{"connected":"true","stalled":1,"data_age_s":"6",
                      "rtl_tcp":{"host":7,"port":"1234"},
                      "lease_active":"true","lease":[]},
               "gnss":{"connected":1,"fix":"true","satellites":"8",
                       "hdop":"0.8","last_update_utc":false,
                       "fix_age_s":"1.5"},
               "missing":["gnss"]}""").asJsonObject
        val text = GatewayFormat.statusSummary(malformed)
        assertTrue(text, text.contains("SDR —"))
        assertTrue(text, text.contains("rtl_tcp —"))
        assertTrue(text, text.contains("租约 —"))
        assertTrue(text, text.contains("GNSS —"))
        assertTrue(text, text.contains("缺项 gnss"))
        assertFalse("字符串年龄不是年龄，不能写「距上次数据 6 s」",
            text.contains("距上次数据"))
        assertFalse("字符串年龄不能写成「定位 1.5 s 前」",
            text.contains("定位 1.5"))
        assertFalse(text, text.contains("在线"))
        assertFalse(text, text.contains("已定位"))

        val partial = JsonParser.parseString(
            """{"sdr":{"connected":true},"gnss":{"connected":true}}""")
            .asJsonObject
        val partialText = GatewayFormat.statusSummary(partial)
        assertTrue(partialText, partialText.contains("SDR 在线·读状态 —"))
        assertTrue(partialText, partialText.contains("GNSS 在线·定位 —"))
        assertTrue(partialText, partialText.contains("卫星 —"))
        assertTrue(partialText, partialText.contains("HDOP —"))
    }

    @Test
    fun refreshStatusShowsSummaryOrHonestFailure() {
        var status = 200
        var body = statusPayload(sdr = "null", gnss = "null", missing = """["sdr"]""")
        val fake = FakeGateway { call ->
            when (call.path) {
                "/pair" -> GatewayResponse(200, """{"token":"tok-h"}""")
                "/status" -> {
                    assertEquals("Bearer tok-h", call.headers["Authorization"])
                    if (status == 200) GatewayResponse(200, body)
                    else GatewayResponse(503,
                        """{"error":"status_unavailable","reason":"权威端尚未接入状态提供者"}""")
                }
                else -> GatewayResponse(404, "{}")
            }
        }
        val c = controller(fake)
        c.updateCode("123456")
        c.pair()

        c.refreshStatus()
        assertEquals("桌面状态：站址 45.00, 120.00（GNSS） · SDR — · rtl_tcp — · 租约 —"
                + " · GNSS — · 缺项 sdr",
            c.state.statusText)
        assertEquals("桌面状态已更新", c.state.status)

        status = 503
        val before = c.state.statusText
        c.refreshStatus()
        assertEquals(before, c.state.statusText)   // 失败不改写成假状态
        assertTrue(c.state.statusStale)
        assertTrue(c.state.status.startsWith("未联网"))
        assertTrue(c.state.status.contains("上次结果"))
        assertTrue(c.state.status.contains("尚未接入"))
        assertFalse(c.state.busy)
    }

    @Test
    fun statusRefreshFailureKeepsLastGoodAndClearsStaleOnRecovery() {
        var offline = false
        val (c, _) = pairThen {
            if (offline) throw IOException("Connection refused")
            GatewayResponse(200,
                statusPayload(gnss = """{"connected":true,"fix":false}"""))
        }
        c.refreshStatus()
        val before = c.state.statusText
        assertTrue(before.contains("SDR 在线"))
        assertTrue(before.contains("GNSS 在线·等待定位"))
        assertFalse(c.state.statusStale)

        offline = true
        c.refreshStatus()
        assertEquals(before, c.state.statusText)
        assertTrue(c.state.statusStale)
        assertTrue(c.state.status.startsWith("未联网"))
        assertTrue(c.state.status.contains("上次结果"))
        assertFalse(c.state.busy)

        c.refreshStatus()
        assertTrue(c.state.status.startsWith("仍未联网"))
        assertEquals(before, c.state.statusText)

        offline = false
        c.refreshStatus()
        assertFalse(c.state.statusStale)
        assertEquals("桌面状态已更新", c.state.status)
    }

    @Test
    fun statusRefreshFailureWithoutHistoryDoesNotClaimStaleResult() {
        val (c, _) = pairThen { throw IOException("Connection refused") }
        c.refreshStatus()
        assertEquals("", c.state.statusText)
        assertFalse(c.state.statusStale)
        assertTrue(c.state.status.contains("桌面状态失败"))
        assertTrue(c.state.status.contains("无上次结果"))
        assertFalse(c.state.busy)
    }
    @Test
    fun discoverDesktopFillsHostPortAndClearsOldCredentials() {
        val fake = FakeGateway { call ->
            if (call.path == "/pair") {
                GatewayResponse(200, """{"token":"tok-old","device":{"role":"headset","id":"d1"}}""")
            } else {
                GatewayResponse(200, "{}")
            }
        }
        val c = GatewayController(
            clock = { 1_000L },
            elapsedClock = { 10_000L },
            initialHost = "10.0.0.9",
            discoverGateway = { DiscoveredGateway("10.0.0.20", 8771, "书房电脑") },
        ) { host, port ->
            DeviceGatewayClient(host, port, fake)
        }
        c.updateCode("123456")
        c.pair()
        assertTrue(c.state.paired)

        c.discoverDesktop()

        assertEquals("10.0.0.20", c.state.host)
        assertEquals("8771", c.state.portText)
        assertFalse(c.state.paired)
        assertEquals("", c.state.token)
        assertEquals("", c.state.deviceId)
        assertFalse(c.state.discovering)
        assertTrue(c.state.status.contains("已发现"))
        assertTrue(c.state.status.contains("书房电脑"))
        assertTrue(c.state.status.contains("配对"))
    }

    @Test
    fun discoverDesktopTimeoutKeepsAddressAndSaysSo() {
        val fake = FakeGateway { GatewayResponse(200, "{}") }
        val c = GatewayController(
            clock = { 1_000L },
            elapsedClock = { 10_000L },
            initialHost = "10.0.0.9",
            discoverGateway = { null },
        ) { host, port ->
            DeviceGatewayClient(host, port, fake)
        }

        c.discoverDesktop()

        assertEquals("10.0.0.9", c.state.host)
        assertFalse(c.state.discovering)
        assertTrue(c.state.status.contains("没找到桌面网关"))
    }
}

internal data class GatewayMalformedRefreshCase(
    val name: String,
    val operation: GatewayController.() -> Unit,
    val validPayload: String,
    val malformedPayload: String,
    val summary: (GatewayUiState) -> String,
    val failureStatus: String,
    val keepsLastGood: Boolean,
    val becomesStale: Boolean = false,
) {
    override fun toString(): String = name
}

/** HTTP 200 的坏字段必须走协议失败出口，不能逃出 UI 协程或卡住 busy。 */
@RunWith(Parameterized::class)
internal class GatewayControllerMalformedPayloadTest(
    private val case: GatewayMalformedRefreshCase,
) {
    companion object {
        @JvmStatic
        @Parameterized.Parameters(name = "{0}")
        fun cases(): List<GatewayMalformedRefreshCase> {
            val status = """{"schema":"mbdsdr.desktop-status/1",
                "at_utc":"1970-01-01T00:00:01Z","authority":"desktop",
                "station":{},"sdr":null,"gnss":null,"missing":[]}"""
            return listOf(
                GatewayMalformedRefreshCase(
                    "panorama", { refreshPanorama() },
                    """{"site":{"lat_deg":1.0,"lon_deg":2.0},"missing":[]}""",
                    """{"site":[],"sun":{},"missing":[]}""",
                    { it.panoramaText }, "全景", keepsLastGood = true, becomesStale = true,
                ),
                GatewayMalformedRefreshCase(
                    "passes", { refreshPasses() },
                    """{"count":1,"passes":[{"name":"A-pass"}]}""",
                    """{"count":"bad","passes":[]}""",
                    { it.passesText }, "过境", keepsLastGood = true, becomesStale = true,
                ),
                GatewayMalformedRefreshCase(
                    "roster", { refreshRoster() },
                    """{"devices":[{"role":"lens","name":"A-roster"}]}""",
                    """{"devices":{}}""",
                    { it.rosterText }, "名册读取失败", keepsLastGood = false,
                ),
                GatewayMalformedRefreshCase(
                    "poses", { refreshPoses() },
                    """{"poses":[{"role":"lens","az_deg":1.0}]}""",
                    """{"poses":{"bad":true}}""",
                    { it.posesText }, "位姿读取失败", keepsLastGood = false,
                ),
                GatewayMalformedRefreshCase(
                    "fuse", { refreshFuse() },
                    """{"valid":true,"az_deg":1.0,"alt_deg":2.0}""",
                    """{"valid":true,"sources":{}}""",
                    { it.fuseText }, "融合位姿失败", keepsLastGood = true,
                ),
                GatewayMalformedRefreshCase(
                    "spectrum", { refreshSpectrum() },
                    """{"center_freq_hz":100000000.0,"powers_db":[-20.0]}""",
                    "[]",
                    { it.spectrumText }, "频谱快照失败", keepsLastGood = true,
                ),
                GatewayMalformedRefreshCase(
                    "status", { refreshStatus() }, status,
                    """{"schema":"mbdsdr.desktop-status/1","at_utc":1,
                        "authority":"desktop","station":null,"sdr":null,
                        "gnss":null,"missing":{}}""",
                    { it.statusText }, "桌面状态", keepsLastGood = true, becomesStale = true,
                ),
                GatewayMalformedRefreshCase(
                    "sdr status", { refreshSdrStatus() },
                    """{"active":false,"ttl_s":300}""",
                    """{"active":true,"lease":[]}""",
                    { it.sdrText }, "SDR 状态失败", keepsLastGood = true,
                ),
                GatewayMalformedRefreshCase(
                    "sdr lease", { requestSdrLease() },
                    """{"schema":"mbdsdr.sdr-lease/2","ok":true,"renewed":false,"exclusive":true,
                        "lease":{"lease_id":"sdr-1","device_id":"dev-h","role":"headset","name":"Headset",
                                 "expires_utc":"1970-01-01T00:01:00Z"},
                        "rtl_tcp":{"host":"127.0.0.1","port":1234}}""",
                    """{"renewed":false,"lease":[]}""",
                    { it.sdrText }, "SDR 授权失败", keepsLastGood = true,
                ),
            )
        }
    }

    private data class Call(val path: String)

    private class FakeGateway(
        var payload: String,
        private val onRequest: (String) -> Unit = {},
    ) : GatewayTransport {
        val calls = mutableListOf<Call>()

        override fun send(
            url: String,
            method: String,
            headers: Map<String, String>,
            body: String?,
        ): GatewayResponse {
            val path = url.substringAfter(":8771")
            calls.add(Call(path))
            onRequest(path)
            return if (path == "/pair") {
                GatewayResponse(200, """{"token":"tok-h","device":{"id":"dev-h"}}""")
            } else {
                GatewayResponse(200, payload)
            }
        }
    }

    @Test
    fun malformedSuccessfulPayloadFailsWithoutThrowAndRemainsUsable() {
        val fake = FakeGateway(case.malformedPayload)
        val c = GatewayController(
            clock = { 1_000L },
            elapsedClock = { 10_000L },
            initialHost = "127.0.0.1",
        ) { host, port ->
            DeviceGatewayClient(host, port, fake)
        }
        c.updateCode("123456")
        c.pair()

        case.operation(c)
        case.operation(c)

        assertEquals(case.name, 2, fake.calls.count { it.path != "/pair" })
        assertFalse(case.name, c.state.busy)
        assertFalse(case.name, c.state.authInvalid)
        assertTrue(case.name, c.state.paired)
        assertTrue(case.name, c.state.status.contains(case.failureStatus))
        assertTrue(case.name, c.state.status.contains("回执") ||
            c.state.status.contains("schema") || c.state.status.contains("不是 JSON 对象"))
        assertFalse(case.name, c.state.status.contains("已更新"))
    }

    @Test
    fun malformedSuccessfulPayloadHonorsExistingHistorySemantics() {
        val fake = FakeGateway(case.validPayload)
        val c = GatewayController(
            clock = { 1_000L },
            elapsedClock = { 10_000L },
            initialHost = "127.0.0.1",
        ) { host, port ->
            DeviceGatewayClient(host, port, fake)
        }
        c.updateCode("123456")
        c.pair()
        case.operation(c)
        val lastGood = case.summary(c.state)
        assertTrue(case.name, lastGood.isNotBlank())
        val heldBeforeFailure = c.state.sdrHeld
        val leaseIdBeforeFailure = c.state.sdrLeaseId

        fake.payload = case.malformedPayload
        case.operation(c)

        assertFalse(case.name, c.state.busy)
        assertTrue(case.name, c.state.status.contains(case.failureStatus))
        assertEquals(case.name, if (case.keepsLastGood) lastGood else "",
            case.summary(c.state))
        if (case.becomesStale) {
            val stale = when (case.name) {
                "panorama" -> c.state.panoramaStale
                "passes" -> c.state.passesStale
                else -> c.state.statusStale
            }
            assertTrue(case.name, stale)
            assertTrue(case.name, c.state.status.contains("上次结果"))
        }
        if (case.name == "sdr lease") {
            assertEquals(case.name, heldBeforeFailure, c.state.sdrHeld)
            assertEquals(case.name, leaseIdBeforeFailure, c.state.sdrLeaseId)
        }
    }

    @Test
    fun malformedResponseFromChangedGenerationCannotCommitFailure() {
        lateinit var c: GatewayController
        val fake = FakeGateway(case.malformedPayload) { path ->
            if (path != "/pair") c.updateHost("192.168.1.20")
        }
        c = GatewayController(
            clock = { 1_000L },
            elapsedClock = { 10_000L },
            initialHost = "127.0.0.1",
        ) { host, port ->
            DeviceGatewayClient(host, port, fake)
        }
        c.updateCode("123456")
        c.pair()

        case.operation(c)

        assertEquals(case.name, "192.168.1.20", c.state.host)
        assertFalse(case.name, c.state.busy)
        assertEquals(case.name, "地址已更改：请刷新", c.state.status)
        assertFalse(case.name, c.state.status.contains(case.failureStatus))
    }
}
