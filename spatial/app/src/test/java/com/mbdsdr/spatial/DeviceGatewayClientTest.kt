package com.mbdsdr.spatial

import com.google.gson.JsonParser
import com.mbdsdr.spatial.net.DeviceGatewayClient
import com.mbdsdr.spatial.net.DeviceGatewayException
import com.mbdsdr.spatial.net.GatewayResponse
import com.mbdsdr.spatial.net.GatewayTransport
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.IOException

/**
 * 头显侧网关客户端（M4 数据层）：按桌面 `device_gateway.py` 的冻结契约收发，
 * 拒绝/不可达一律诚实抛错。全部走假传输，离线。
 */
class DeviceGatewayClientTest {

    private data class Call(
        val url: String,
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
            val call = Call(url, method, headers.toMap(), body)
            calls.add(call)
            return responder(call)
        }

        val last: Call get() = calls.last()
    }

    private fun client(transport: GatewayTransport) =
        DeviceGatewayClient("192.168.1.20", 8771, transport)

    @Test
    fun gatewayAcceptsPrivateIpv4AndLoopback() {
        val fake = FakeGateway { GatewayResponse(200, "{}") }
        for (host in listOf(
            "10.0.2.2", "192.168.1.20", "172.16.0.1", "172.31.255.254",
            "127.0.0.1", "169.254.1.2",
        )) {
            assertEquals("http://$host:8771", DeviceGatewayClient(host, 8771, fake).baseUrl)
        }
    }

    @Test
    fun gatewayRejectsPublicOrAmbiguousHostsBeforeTransport() {
        val fake = FakeGateway { GatewayResponse(200, "{}") }
        for (host in listOf(
            "8.8.8.8", "192.169.1.1", "172.32.0.1", "0.0.0.0",
            "localhost", "example.com", "010.0.0.1", "127.0.0.1.evil",
        )) {
            try {
                DeviceGatewayClient(host, 8771, fake)
                fail("应当拒绝非局域网 IPv4：$host")
            } catch (e: IllegalArgumentException) {
                assertTrue(e.message!!.contains("局域网 IPv4"))
            }
        }
        assertTrue(fake.calls.isEmpty())
    }

    @Test
    fun gatewayRejectsInvalidPortsBeforeTransport() {
        val fake = FakeGateway { GatewayResponse(200, "{}") }
        for (port in listOf(0, -1, 65536)) {
            try {
                DeviceGatewayClient("192.168.1.20", port, fake)
                fail("应当拒绝端口：$port")
            } catch (e: IllegalArgumentException) {
                assertTrue(e.message!!.contains("端口"))
            }
        }
        assertTrue(fake.calls.isEmpty())
    }

    @Test
    fun pairSendsCodeNameRoleAndReturnsToken() {
        val fake = FakeGateway {
            assertEquals("/pair", it.url.substringAfter(":8771"))
            assertEquals("POST", it.method)
            assertFalse(it.headers.containsKey("Authorization"))
            val sent = JsonParser.parseString(it.body!!).asJsonObject
            assertEquals("123456", sent.get("code").asString)
            assertEquals("目镜机", sent.get("device_name").asString)
            assertEquals("eyepiece", sent.get("role").asString)
            GatewayResponse(200, """{"token":"tok-abc","device":{"role":"eyepiece"}}""")
        }
        val out = client(fake).pair("123456", "目镜机", "eyepiece")
        assertEquals("tok-abc", out.get("token").asString)
        assertEquals(1, fake.calls.size)
    }

    @Test
    fun pairWrongCodeSurfacesServerReasonAndStatus() {
        val fake = FakeGateway {
            GatewayResponse(403, """{"error":"bad_code","reason":"配对码错误或已轮换"}""")
        }
        try {
            client(fake).pair("000000", "x", "handheld")
            fail("应当抛 DeviceGatewayException")
        } catch (e: DeviceGatewayException) {
            assertEquals(403, e.status ?: -1)
            assertEquals("bad_code", e.errorCode)
            assertTrue(e.message!!.contains("配对码"))
        }
    }

    @Test
    fun pairWithoutTokenIsNotSuccess() {
        val fake = FakeGateway { GatewayResponse(200, """{"device":{}}""") }
        try {
            client(fake).pair("123456", "x", "handheld")
            fail("应当抛 DeviceGatewayException")
        } catch (e: DeviceGatewayException) {
            assertTrue(e.message!!.contains("token"))
        }
    }

    @Test
    fun invalidRoleIsRejectedLocallyWithoutRequest() {
        val fake = FakeGateway { GatewayResponse(200, "{}") }
        try {
            client(fake).pair("123456", "x", "camera")
            fail("应当抛 DeviceGatewayException")
        } catch (e: DeviceGatewayException) {
            assertTrue(e.message!!.contains("角色"))
        }
        assertTrue(fake.calls.isEmpty())
    }

    @Test
    fun readOnlyRolesCannotPostPoseLocally() {
        val fake = FakeGateway { GatewayResponse(200, "{}") }
        for (role in listOf("handheld", "headset")) {
            try {
                client(fake).postPose(
                    token = "tok-abc", deviceId = "dev-1", role = role,
                    tUtcSeconds = 1700000000.0, azDeg = 120.0, altDeg = 30.0,
                    accuracyDeg = 1.0)
                fail("应当抛 DeviceGatewayException")
            } catch (e: DeviceGatewayException) {
                assertTrue(e.message!!.contains("只读"))
            }
        }
        assertTrue(fake.calls.isEmpty())
    }

    @Test
    fun lensPosePayloadIsSkyPoseOne() {
        val fake = FakeGateway {
            assertEquals("/pose", it.url.substringAfter(":8771"))
            assertEquals("POST", it.method)
            assertEquals("Bearer tok-abc", it.headers["Authorization"])
            GatewayResponse(200, """{"ok":true}""")
        }
        client(fake).postPose(
            token = "tok-abc", deviceId = "lens-7", role = "lens",
            tUtcSeconds = 1700000000.5, azDeg = 214.2, altDeg = 41.8,
            accuracyDeg = 0.6, fovDeg = 8.5)
        val sent = JsonParser.parseString(fake.last.body!!).asJsonObject
        assertEquals("sky-pose/1", sent.get("schema").asString)
        assertEquals("lens-7", sent.get("source").asString)
        assertEquals("lens", sent.get("role").asString)
        assertEquals(1700000000.5, sent.get("t_utc").asDouble, 1e-9)
        assertEquals(214.2, sent.get("az_deg").asDouble, 1e-9)
        assertEquals(41.8, sent.get("alt_deg").asDouble, 1e-9)
        assertEquals(0.6, sent.get("accuracy_deg").asDouble, 1e-9)
        assertEquals(0.0, sent.get("roll_deg").asDouble, 1e-9)
        assertEquals(8.5, sent.get("fov_deg").asDouble, 1e-9)
    }

    @Test
    fun readsCarryBearerAndParseContracts() {
        val fake = FakeGateway { call ->
            assertEquals("Bearer tok-abc", call.headers["Authorization"])
            when (call.url.substringAfter(":8771")) {
                "/roster" -> GatewayResponse(
                    200, """{"schema":"mbdsdr.device-roster/1","devices":[]}""")
                "/panorama" -> GatewayResponse(
                    200, """{"schema":"mbdsdr.sky-panorama/1","missing":["cloud"]}""")
                "/passes" -> GatewayResponse(
                    200, """{"schema":"mbdsdr.sat-passes/1","count":0,"passes":[]}""")
                "/fuse" -> GatewayResponse(
                    200, """{"schema":"mbdsdr.pose-fusion/1","valid":false}""")
                else -> GatewayResponse(404, """{"reason":"not found"}""")
            }
        }
        val c = client(fake)
        assertEquals("mbdsdr.device-roster/1", c.roster("tok-abc").get("schema").asString)
        assertEquals("mbdsdr.sky-panorama/1", c.panorama("tok-abc").get("schema").asString)
        assertEquals("mbdsdr.sat-passes/1", c.passes("tok-abc").get("schema").asString)
        assertEquals("mbdsdr.pose-fusion/1", c.fusedPose("tok-abc").get("schema").asString)
    }

    @Test
    fun healthNeedsNoToken() {
        val fake = FakeGateway {
            assertFalse(it.headers.containsKey("Authorization"))
            GatewayResponse(200, """{"ok":true,"pairing_required":true}""")
        }
        val out = client(fake).health()
        assertTrue(out.get("pairing_required").asBoolean)
    }

    @Test
    fun sdrLeaseOnlyForHeadsetAndCarriesBearer() {
        val fake = FakeGateway { call ->
            when (call.url.substringAfter(":8771")) {
                "/sdr/lease" -> GatewayResponse(
                    200, """{"ok":true,"schema":"mbdsdr.sdr-lease/1","renewed":false,
                            "exclusive":true,"lease":{"lease_id":"sdr-1","device_id":"dev-h",
                                     "role":"headset","name":"头显"},
                            "rtl_tcp":{"host":"127.0.0.1","port":1234}}""")
                "/sdr/release" -> GatewayResponse(
                    200, """{"ok":true,"released":true,"lease_id":"sdr-1"}""")
                else -> GatewayResponse(404, """{"reason":"not found"}""")
            }
        }
        val c = client(fake)
        val out = c.sdrLease("tok-h", "headset", "直连频谱")
        assertEquals("sdr-1", out.getAsJsonObject("lease").get("lease_id").asString)
        assertEquals("Bearer tok-h", fake.last.headers["Authorization"])
        val sent = JsonParser.parseString(fake.last.body!!).asJsonObject
        assertEquals("直连频谱", sent.get("purpose").asString)
        assertTrue(c.sdrRelease("tok-h").get("released").asBoolean)

        // 非 headset 本地拒绝，不发请求。
        val before = fake.calls.size
        try {
            c.sdrLease("tok-l", "lens")
            fail("应当抛 DeviceGatewayException")
        } catch (e: DeviceGatewayException) {
            assertTrue(e.message!!.contains("headset"))
        }
        assertEquals(before, fake.calls.size)
    }

    @Test
    fun sdrStatusConflictSurfacesReason() {
        val fake = FakeGateway {
            GatewayResponse(409, """{"error":"sdr_leased",
                                    "reason":"SDR 已被 headset（dev-2）占用到 2026-11-23T15:40:00Z"}""")
        }
        try {
            client(fake).sdrLease("tok-h", "headset")
            fail("应当抛 DeviceGatewayException")
        } catch (e: DeviceGatewayException) {
            assertEquals(409, e.status ?: -1)
            assertEquals("sdr_leased", e.errorCode)
            assertTrue(e.message!!.contains("已被"))
        }
    }

    @Test
    fun sdrReleaseNoLeaseIsIdempotentSuccess() {
        val fake = FakeGateway {
            assertEquals("/sdr/release", it.url.substringAfter(":8771"))
            assertEquals("POST", it.method)
            assertEquals("Bearer tok-h", it.headers["Authorization"])
            GatewayResponse(409,
                """{"ok":false,"error":"no_lease","reason":"当前没有生效的 SDR 授权"}""")
        }

        val out = client(fake).sdrRelease("tok-h")

        assertTrue(out.get("ok").asBoolean)
        assertFalse("已经无租约，不得伪称本次执行了释放", out.get("released").asBoolean)
        assertEquals(1, fake.calls.size)
    }

    @Test
    fun sdrReleaseOtherErrorsRemainFailures() {
        val fake = FakeGateway {
            GatewayResponse(403,
                """{"ok":false,"error":"not_holder","reason":"只有当前持有者可以释放 SDR 授权"}""")
        }

        try {
            client(fake).sdrRelease("tok-h")
            fail("非 no_lease 错误必须继续抛出")
        } catch (e: DeviceGatewayException) {
            assertEquals(403, e.status ?: -1)
            assertEquals("not_holder", e.errorCode)
            assertTrue(e.message!!.contains("当前持有者"))
        }
        assertEquals(1, fake.calls.size)
    }

    @Test
    fun sdrLeaseV2FreshRequestOmitsRenewLeaseId() {
        val fake = FakeGateway { call ->
            assertEquals("http://192.168.1.20:8771/sdr/lease/v2", call.url)
            assertEquals("POST", call.method)
            assertEquals("Bearer tok-h", call.headers["Authorization"])
            val sent = JsonParser.parseString(call.body!!).asJsonObject
            assertEquals("直连频谱", sent.get("purpose").asString)
            assertFalse("新申请必须省略 renew_lease_id", sent.has("renew_lease_id"))
            GatewayResponse(200,
                """{"ok":true,"schema":"mbdsdr.sdr-lease/2","renewed":false,
                   "exclusive":true,"lease":{"lease_id":"sdr-1","device_id":"dev-h",
                   "expires_unix":200.0},"rtl_tcp":{"host":"127.0.0.1","port":1234}}""")
        }

        val out = client(fake).sdrLeaseV2("tok-h", "headset", "直连频谱")

        assertEquals("mbdsdr.sdr-lease/2", out.get("schema").asString)
        assertEquals("sdr-1", out.getAsJsonObject("lease").get("lease_id").asString)
        assertEquals(1, fake.calls.size)
    }

    @Test
    fun sdrLeaseV2RenewalCarriesExactRenewLeaseId() {
        val fake = FakeGateway { call ->
            assertEquals("/sdr/lease/v2", call.url.substringAfter(":8771"))
            val sent = JsonParser.parseString(call.body!!).asJsonObject
            assertEquals("sdr-1", sent.get("renew_lease_id").asString)
            assertFalse(sent.has("purpose"))
            GatewayResponse(200,
                """{"ok":true,"schema":"mbdsdr.sdr-lease/2","renewed":true,
                   "exclusive":true,"lease":{"lease_id":"sdr-1","device_id":"dev-h",
                   "expires_unix":300.0}}""")
        }

        client(fake).sdrLeaseV2("tok-h", "headset", renewLeaseId = "sdr-1")

        assertEquals(1, fake.calls.size)
    }

    @Test
    fun sdrReleaseV2CarriesExactLeaseId() {
        val fake = FakeGateway { call ->
            assertEquals("http://192.168.1.20:8771/sdr/release/v2", call.url)
            assertEquals("POST", call.method)
            assertEquals("Bearer tok-h", call.headers["Authorization"])
            val sent = JsonParser.parseString(call.body!!).asJsonObject
            assertEquals("sdr-1", sent.get("lease_id").asString)
            GatewayResponse(200,
                """{"ok":true,"schema":"mbdsdr.sdr-lease/2",
                   "released":true,"lease_id":"sdr-1"}""")
        }

        val out = client(fake).sdrReleaseV2("tok-h", "sdr-1")

        assertTrue(out.get("released").asBoolean)
        assertEquals(1, fake.calls.size)
    }

    @Test
    fun sdrV2RejectsBlankLeaseIdsLocally() {
        val fake = FakeGateway { GatewayResponse(200, "{}") }
        val c = client(fake)
        for (id in listOf("", "   ")) {
            try {
                c.sdrLeaseV2("tok-h", "headset", renewLeaseId = id)
                fail("空白续租 ID 必须本地拒绝")
            } catch (e: DeviceGatewayException) {
                assertTrue(e.message!!.contains("renew_lease_id"))
            }
            try {
                c.sdrReleaseV2("tok-h", id)
                fail("空白释放 ID 必须本地拒绝")
            } catch (e: DeviceGatewayException) {
                assertTrue(e.message!!.contains("lease_id"))
            }
        }
        assertTrue(fake.calls.isEmpty())
    }

    @Test
    fun sdrLeaseV2StaleRenewalSurfacesStableError() {
        val fake = FakeGateway { call ->
            assertEquals("sdr-1",
                JsonParser.parseString(call.body!!).asJsonObject.get("renew_lease_id").asString)
            GatewayResponse(409,
                """{"ok":false,"error":"sdr_lease_stale",
                   "reason":"SDR 租约标识已过期或被替换"}""")
        }

        try {
            client(fake).sdrLeaseV2("tok-h", "headset", renewLeaseId = "sdr-1")
            fail("stale lease_id 必须失败")
        } catch (e: DeviceGatewayException) {
            assertEquals(409, e.status ?: -1)
            assertEquals("sdr_lease_stale", e.errorCode)
        }
        assertEquals(1, fake.calls.size)
    }

    @Test
    fun sdrReleaseV2NoLeaseIsIdempotentForTheExactId() {
        val fake = FakeGateway { call ->
            assertEquals("/sdr/release/v2", call.url.substringAfter(":8771"))
            assertEquals("sdr-1",
                JsonParser.parseString(call.body!!).asJsonObject.get("lease_id").asString)
            GatewayResponse(409,
                """{"ok":false,"error":"no_lease","reason":"该 lease_id 已不存在"}""")
        }

        val out = client(fake).sdrReleaseV2("tok-h", "sdr-1")

        assertEquals("mbdsdr.sdr-lease/2", out.get("schema").asString)
        assertTrue(out.get("ok").asBoolean)
        assertFalse(out.get("released").asBoolean)
        assertEquals("sdr-1", out.get("lease_id").asString)
        assertEquals(1, fake.calls.size)
    }

    @Test
    fun spectrumUsesBearerAndSurfaces503() {
        val fake = FakeGateway { call ->
            assertEquals("/spectrum", call.url.substringAfter(":8771"))
            assertEquals("GET", call.method)
            assertEquals("Bearer tok-h", call.headers["Authorization"])
            GatewayResponse(200,
                """{"schema":"mbdsdr.spectrum-snapshot/1","readonly":true,
                   "realtime":false,"center_freq_hz":100000000.0,
                   "bins":3,"powers_db":[-90.0,null,-70.0]}""")
        }
        val out = client(fake).spectrum("tok-h")
        assertEquals("mbdsdr.spectrum-snapshot/1", out.get("schema").asString)
        assertTrue(out.get("readonly").asBoolean)
        assertFalse(out.get("realtime").asBoolean)

        val missing = FakeGateway {
            GatewayResponse(503,
                """{"error":"spectrum_unavailable","reason":"桌面当前没有可读的频谱帧"}""")
        }
        try {
            client(missing).spectrum("tok-h")
            fail("应当抛 DeviceGatewayException")
        } catch (e: DeviceGatewayException) {
            assertEquals(503, e.status ?: -1)
            assertTrue(e.message!!.contains("没有可读"))
        }
    }

    @Test
    fun statusUsesBearerAndParses() {
        val fake = FakeGateway { call ->
            assertEquals("/status", call.url.substringAfter(":8771"))
            assertEquals("GET", call.method)
            assertEquals("Bearer tok-h", call.headers["Authorization"])
            GatewayResponse(200,
                """{"schema":"mbdsdr.desktop-status/1","station":null,
                   "sdr":null,"missing":["station","sdr"]}""")
        }
        val out = client(fake).status("tok-h")
        assertEquals("mbdsdr.desktop-status/1", out.get("schema").asString)
        assertEquals(2, out.getAsJsonArray("missing").size())
    }

    @Test
    fun nonJsonSuccessIsProtocolError() {
        val fake = FakeGateway { GatewayResponse(200, "OK") }
        try {
            client(fake).roster("tok-abc")
            fail("应当抛 DeviceGatewayException")
        } catch (e: DeviceGatewayException) {
            assertTrue(e.message!!.contains("不是 JSON"))
        }
    }

    @Test
    fun unreachableNamesGatewayAddress() {
        val fake = FakeGateway { throw IOException("Connection refused") }
        try {
            client(fake).panorama("tok-abc")
            fail("应当抛 DeviceGatewayException")
        } catch (e: DeviceGatewayException) {
            assertTrue(e.message!!.contains("192.168.1.20:8771"))
        }
    }

    @Test
    fun nextCommandsUsesLongPollPath() {
        val fake = FakeGateway { call ->
            assertEquals("/commands/next?wait_ms=250&limit=8", call.url.substringAfter(":8771"))
            assertEquals("GET", call.method)
            assertEquals("Bearer tok-h", call.headers["Authorization"])
            GatewayResponse(200, """{"schema":"mbdsdr.command-wait/1","timeout":true,"commands":[]}""")
        }
        val out = client(fake).nextCommands("tok-h", waitMs = 250, limit = 8)
        assertTrue(out.get("timeout").asBoolean)
        assertEquals(0, out.getAsJsonArray("commands").size())
    }

    @Test
    fun ackCommandRejectsFailedWithoutReason() {
        val fake = FakeGateway { GatewayResponse(200, "{}") }
        try {
            client(fake).ackCommand("tok-h", "cmd-1", "failed")
            fail("应当本地拒绝无原因失败回执")
        } catch (e: DeviceGatewayException) {
            assertTrue(e.message!!.contains("必须带原因"))
        }
        assertTrue(fake.calls.isEmpty())
    }

    @Test
    fun ackCommandPostsStatusAndReason() {
        val fake = FakeGateway { call ->
            assertEquals("/commands/ack", call.url.substringAfter(":8771"))
            assertEquals("POST", call.method)
            val body = JsonParser.parseString(call.body).asJsonObject
            assertEquals("cmd-1", body.get("cmd_id").asString)
            assertEquals("failed", body.get("status").asString)
            assertEquals("渲染器未就绪", body.get("reason").asString)
            GatewayResponse(200, """{"ok":true,"status":"failed"}""")
        }
        client(fake).ackCommand("tok-h", "cmd-1", "failed", "渲染器未就绪")
    }
}
