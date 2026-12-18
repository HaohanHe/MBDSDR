package com.mbdsdr.spatial

import com.google.gson.JsonObject
import com.google.gson.JsonParser
import com.mbdsdr.spatial.net.DeviceGatewayException
import com.mbdsdr.spatial.net.GatewayResponse
import com.mbdsdr.spatial.net.GatewayTransport
import com.mbdsdr.spatial.net.DeviceGatewayClient
import com.mbdsdr.spatial.net.RtlTcpConnection
import com.mbdsdr.spatial.net.RtlTcpException
import com.mbdsdr.spatial.net.RtlTcpTransport
import com.mbdsdr.spatial.sdr.DeviceGatewaySdrPort
import com.mbdsdr.spatial.sdr.SdrGatewayPort
import com.mbdsdr.spatial.sdr.SdrSession
import com.mbdsdr.spatial.sdr.readSpectrumLoop
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertNotSame
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.runBlocking

/**
 * SDR 会话编排（M4.2）：授权 → 连接 → 调谐 → 读 I/Q → 释放。
 * 全离线：假授权端口 + 假 rtl_tcp 连接；不碰真实 dongle。
 */
class SdrSessionTest {

    private fun bytes(vararg v: Int): ByteArray = ByteArray(v.size) { v[it].toByte() }

    private val header = bytes(
        0x52, 0x54, 0x4C, 0x30,
        0x00, 0x00, 0x00, 0x05,
        0x00, 0x00, 0x00, 0x1D,
    )

    private fun leaseJson(
        host: String = "127.0.0.1",
        port: Int = 1234,
        expiresUnix: Double = System.currentTimeMillis() / 1000.0 + 300.0,
        leaseId: String = "sdr-1",
        deviceId: String = "dev-h",
        schema: String = "mbdsdr.sdr-lease/2",
        ok: Boolean = true,
        exclusive: Boolean = true,
        renewed: Boolean = false,
    ): JsonObject =
        JsonParser.parseString(
            """{"ok":$ok,"schema":"$schema","exclusive":$exclusive,"renewed":$renewed,
               "lease":{"lease_id":"$leaseId","device_id":"$deviceId",
                        "expires_unix":$expiresUnix},
               "rtl_tcp":{"host":"$host","port":$port}}""").asJsonObject

    private class MutableClock(var nowUnix: Double) {
        fun now(): Double = nowUnix
    }

    private class FakePort(
        private val responder: () -> JsonObject,
    ) : SdrGatewayPort {
        var acquireCalls = 0
        val acquireRenewLeaseIds = mutableListOf<String?>()
        var releaseCalls = 0
        var releaseToken: String? = null
        val releaseLeaseIds = mutableListOf<String>()

        override fun acquire(
            token: String,
            role: String,
            purpose: String?,
            renewLeaseId: String?,
        ): JsonObject {
            acquireCalls++
            acquireRenewLeaseIds += renewLeaseId
            return responder()
        }

        override suspend fun release(token: String, leaseId: String) {
            releaseCalls++
            releaseToken = token
            releaseLeaseIds += leaseId
        }
    }

    private class FakeConnection(
        private val chunks: List<ByteArray>,
        private val failHeader: Boolean = false,
    ) : RtlTcpConnection {
        val writes = mutableListOf<ByteArray>()
        var closed = false
        private val queued = ArrayDeque(chunks)

        override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
            if (failHeader) throw IOException("read boom")
            val chunk = queued.removeFirstOrNull() ?: return -1
            val n = minOf(length, chunk.size)
            System.arraycopy(chunk, 0, buffer, offset, n)
            return n
        }

        override fun write(bytes: ByteArray) {
            writes.add(bytes.copyOf())
        }

        override fun close() {
            closed = true
        }
    }

    private class FakeTransport(
        private val conn: RtlTcpConnection? = null,
    ) : RtlTcpTransport {
        var attempts = 0
        override fun connect(host: String, port: Int): RtlTcpConnection {
            attempts++
            return conn ?: throw IOException("refused")
        }
    }

    private class BlockingGreetingConnection(private val header: ByteArray) : RtlTcpConnection {
        val reading = CountDownLatch(1)
        val allowRead = CountDownLatch(1)
        @Volatile var closed = false

        override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
            reading.countDown()
            check(allowRead.await(5, TimeUnit.SECONDS)) { "测试未解除问候头阻塞" }
            if (closed) throw IOException("连接已关闭")
            val n = minOf(length, header.size)
            System.arraycopy(header, 0, buffer, offset, n)
            return n
        }

        override fun write(bytes: ByteArray) = Unit

        override fun close() {
            closed = true
            allowRead.countDown()
        }
    }

    @Test
    fun closeDuringGreetingClosesConnectionAndReleasesWithoutReactivating() = runBlocking {
        val conn = BlockingGreetingConnection(header)
        val port = FakePort { leaseJson() }
        val session = SdrSession(port, FakeTransport(conn))
        var startFailure: Throwable? = null
        val starter = Thread {
            startFailure = runCatching {
                runBlocking { session.start("tok-h", "headset", 100_000_000L, 2_400_000) }
            }.exceptionOrNull()
        }
        starter.start()
        try {
            assertTrue("启动应进入问候头读取", conn.reading.await(5, TimeUnit.SECONDS))
            session.close()

            assertTrue("关闭应先打断本地问候头读取", conn.closed)
            assertEquals("租约必须在启动完成前释放", 1, port.releaseCalls)
        } finally {
            conn.allowRead.countDown()
            starter.join(5_000)
            session.close()
        }
        assertFalse(starter.isAlive)
        assertTrue("启动应收到已停止错误", startFailure is RtlTcpException)
        assertFalse(session.isActive)
        assertNull(session.info)
        assertEquals(1, port.releaseCalls)
        assertEquals("tok-h", port.releaseToken)
        assertEquals(listOf("sdr-1"), port.releaseLeaseIds)
    }

    @Test
    fun releaseFailureIsReportedAndCanBeRetried() = runBlocking {
        val failure = DeviceGatewayException("释放失败")
        val flakyPort = object : SdrGatewayPort {
            var releaseCalls = 0
            val releaseLeaseIds = mutableListOf<String>()
            override fun acquire(
                token: String,
                role: String,
                purpose: String?,
                renewLeaseId: String?,
            ) = leaseJson()

            override suspend fun release(token: String, leaseId: String) {
                releaseLeaseIds += leaseId
                if (++releaseCalls == 1) throw failure
            }
        }
        val conn = FakeConnection(listOf(header))
        val session = SdrSession(flakyPort, FakeTransport(conn))
        session.start("tok-h", "headset", 100_000_000L, 2_400_000)

        assertSame(failure, runCatching { session.close() }.exceptionOrNull())
        assertTrue(conn.closed)
        assertFalse(session.isActive)

        session.close()
        session.close()
        assertEquals("失败后重试，成功后不再重复释放", 2, flakyPort.releaseCalls)
        assertEquals("重试必须沿用释放前保留的 lease_id", listOf("sdr-1", "sdr-1"),
            flakyPort.releaseLeaseIds)
    }

    @Test
    fun noLeaseReleaseAfterServerExpiryIsIdempotentSuccess() = runBlocking {
        val clock = MutableClock(100.0)
        var releaseCalls = 0
        val transport = GatewayTransport { url, _, _, body ->
            when (url.substringAfter(":1234")) {
                "/sdr/lease/v2" -> {
                    assertFalse(JsonParser.parseString(body!!).asJsonObject.has("renew_lease_id"))
                    GatewayResponse(200, leaseJson(expiresUnix = 200.0).toString())
                }
                "/sdr/release/v2" -> {
                    assertEquals("sdr-1",
                        JsonParser.parseString(body!!).asJsonObject.get("lease_id").asString)
                    releaseCalls++
                    GatewayResponse(409,
                        """{"ok":false,"error":"no_lease","reason":"当前没有生效的 SDR 授权"}""")
                }
                else -> throw AssertionError("意外请求：$url")
            }
        }
        val port = DeviceGatewaySdrPort(DeviceGatewayClient("127.0.0.1", 1234, transport))
        val conn = FakeConnection(listOf(header))
        val session = SdrSession(port, FakeTransport(conn), clock::now)
        session.start("tok-h", "headset", 100_000_000L, 2_400_000)

        clock.nowUnix = 200.0
        val expired = runCatching { session.readIq(ByteArray(2)) }.exceptionOrNull()
        assertTrue(expired is RtlTcpException)
        session.close()
        session.close()

        assertEquals("no_lease 后清除 token，不得无限重试", 1, releaseCalls)
        assertTrue(conn.closed)
        assertFalse(session.isActive)
    }

    @Test
    fun gatewayReleaseNeverRunsOnCallerThread() = runBlocking {
        val caller = Thread.currentThread()
        var releaseThread: Thread? = null
        val transport = GatewayTransport { url, _, _, body ->
            releaseThread = Thread.currentThread()
            assertEquals("http://127.0.0.1:1234/sdr/release/v2", url)
            assertEquals("sdr-1",
                JsonParser.parseString(body!!).asJsonObject.get("lease_id").asString)
            GatewayResponse(200, """{"ok":true,"schema":"mbdsdr.sdr-lease/2"}""")
        }
        val port = DeviceGatewaySdrPort(DeviceGatewayClient("127.0.0.1", 1234, transport))

        port.release("tok-h", "sdr-1")

        assertNotSame("HTTP 释放不得占用调用线程", caller, releaseThread)
    }

    @Test
    fun startAcquiresConnectsTunesAndCloseReleases() = runBlocking {
        val conn = FakeConnection(listOf(header, bytes(10, 20, 30, 40)))
        val port = FakePort { leaseJson() }
        val session = SdrSession(port, FakeTransport(conn))

        val info = session.start(
            token = "tok-h", role = "headset",
            centerHz = 100_000_000L, sampleRateHz = 2_400_000,
            gainTenthDb = 300, ppm = -3, purpose = "直连频谱")

        assertEquals("127.0.0.1", info.endpointHost)
        assertEquals(1234, info.endpointPort)
        assertEquals(5, info.tunerType)
        assertEquals(29, info.gainCount)
        assertEquals(100_000_000L, info.centerHz)
        assertTrue(session.isActive)
        assertEquals(1, port.acquireCalls)
        assertEquals("首次申请不得携带 renew_lease_id", listOf<String?>(null),
            port.acquireRenewLeaseIds)

        // 调谐命令：采样率 → 频率 → 增益模式 → 增益 → ppm
        assertEquals(5, conn.writes.size)
        assertArrayEquals(bytes(0x02, 0x00, 0x24, 0x9F, 0x00), conn.writes[0])
        assertArrayEquals(bytes(0x01, 0x05, 0xF5, 0xE1, 0x00), conn.writes[1])

        val iq = ByteArray(8)
        assertEquals(4, session.readIq(iq))
        assertArrayEquals(bytes(10, 20, 30, 40), iq.copyOf(4))

        session.close()
        assertTrue(conn.closed)
        assertFalse(session.isActive)
        assertNull(session.info)
        assertEquals(1, port.releaseCalls)
        assertEquals("tok-h", port.releaseToken)
        assertEquals("释放必须使用申请回执保留的 lease_id", listOf("sdr-1"),
            port.releaseLeaseIds)

        session.close() // 幂等
        assertEquals(1, port.releaseCalls)
    }

    @Test
    fun retuneSendsOnlyFrequencyAndUpdatesInfo() = runBlocking {
        val conn = FakeConnection(listOf(header))
        val port = FakePort { leaseJson() }
        val session = SdrSession(port, FakeTransport(conn))
        session.start("tok-h", "headset", 100_000_000L, 2_400_000)
        val before = conn.writes.size

        session.retune(100_002_900L)

        assertEquals("只多发一条中心频率命令", before + 1, conn.writes.size)
        assertArrayEquals(bytes(0x01, 0x05, 0xF5, 0xEC, 0x54), conn.writes.last())
        assertEquals(100_002_900L, session.info?.centerHz)
        session.close()
    }

    @Test
    fun retuneAfterCloseIsRejected() = runBlocking {
        val conn = FakeConnection(listOf(header))
        val port = FakePort { leaseJson() }
        val session = SdrSession(port, FakeTransport(conn))
        session.start("tok-h", "headset", 100_000_000L, 2_400_000)
        session.close()
        try {
            session.retune(100_002_900L)
            throw AssertionError("关闭后重调谐应抛 RtlTcpException")
        } catch (e: RtlTcpException) {
            assertTrue(e.message!!.contains("未启动"))
        }
    }

    @Test
    fun missingRtlTcpEndpointReleasesLeaseAndDoesNotConnect() = runBlocking {
        val port = FakePort {
            JsonParser.parseString(
                """{"ok":true,"schema":"mbdsdr.sdr-lease/2","exclusive":true,
                   "lease":{"lease_id":"sdr-1","device_id":"dev-h","expires_unix":200.0}}""")
                .asJsonObject
        }
        val transport = FakeTransport()
        val session = SdrSession(port, transport)
        try {
            session.start("tok-h", "headset", 100_000_000L, 2_400_000)
            throw AssertionError("应当抛 RtlTcpException")
        } catch (e: RtlTcpException) {
            assertTrue(e.message!!.contains("rtl_tcp"))
        }
        assertEquals(1, port.releaseCalls)
        assertEquals(0, transport.attempts)
        assertFalse(session.isActive)
    }

    @Test
    fun invalidPortReleasesLease() = runBlocking {
        val port = FakePort { leaseJson(port = 0) }
        val session = SdrSession(port, FakeTransport())
        try {
            session.start("tok-h", "headset", 100_000_000L, 2_400_000)
            throw AssertionError("应当抛 RtlTcpException")
        } catch (e: RtlTcpException) {
            assertTrue(e.message!!.contains("port"))
        }
        assertEquals(1, port.releaseCalls)
    }

    private suspend fun assertMalformedInitialEnvelope(
        field: String,
        mutate: (JsonObject) -> Unit,
    ) {
        val response = leaseJson()
        mutate(response)
        val port = FakePort { response }
        val transport = FakeTransport()
        val session = SdrSession(port, transport, MutableClock(100.0)::now)

        val failure = runCatching {
            session.start("tok-h", "headset", 100_000_000L, 2_400_000)
        }.exceptionOrNull()

        val exception = failure as? RtlTcpException
            ?: throw AssertionError("$field 非法时必须fail closed，实际为 $failure")
        assertTrue("错误应指出 $field", exception.message!!.contains(field))
        assertEquals("验证失败不得连接 rtl_tcp", 0, transport.attempts)
        assertEquals("已回执的租约必须尝试释放", 1, port.releaseCalls)
        assertFalse(session.isActive)
        assertNull(session.info)
    }

    private suspend fun assertMalformedRenewalEnvelope(
        field: String,
        mutate: (JsonObject) -> Unit,
    ) {
        val clock = MutableClock(100.0)
        var responses = 0
        val port = FakePort {
            if (++responses == 1) {
                leaseJson(expiresUnix = 110.0)
            } else {
                leaseJson(expiresUnix = 200.0, renewed = true).also(mutate)
            }
        }
        val conn = FakeConnection(listOf(header, bytes(1, 2)))
        val session = SdrSession(port, FakeTransport(conn), clock::now)
        session.start("tok-h", "headset", 100_000_000L, 2_400_000)

        val failure = runCatching { session.readIq(ByteArray(2)) }.exceptionOrNull()

        val exception = failure as? RtlTcpException
            ?: throw AssertionError("$field 非法时必须终态fail closed，实际为 $failure")
        assertTrue("错误应指出 $field", exception.message!!.contains(field))
        assertTrue(conn.closed)
        assertFalse(session.isActive)
        assertNull(session.info)
        assertEquals(2, port.acquireCalls)
        assertSame("后续读取必须保留同一终态错误", exception,
            runCatching { session.readIq(ByteArray(2)) }.exceptionOrNull())
        assertEquals("终态后不得再次续租", 2, port.acquireCalls)
        session.close()
        assertEquals(1, port.releaseCalls)
    }

    @Test
    fun initialLeaseRejectsWrongSchemaBeforeConnecting() = runBlocking {
        assertMalformedInitialEnvelope("schema") {
            it.addProperty("schema", "mbdsdr.sdr-lease/1")
        }
    }

    @Test
    fun initialLeaseRejectsOkFalseBeforeConnecting() = runBlocking {
        assertMalformedInitialEnvelope("ok") { it.addProperty("ok", false) }
    }

    @Test
    fun initialLeaseRejectsNonExclusiveBeforeConnecting() = runBlocking {
        assertMalformedInitialEnvelope("exclusive") { it.addProperty("exclusive", false) }
    }

    @Test
    fun initialLeaseRejectsBlankDeviceIdBeforeConnecting() = runBlocking {
        assertMalformedInitialEnvelope("device_id") {
            it.getAsJsonObject("lease").addProperty("device_id", "   ")
        }
    }

    @Test
    fun renewalRejectsWrongSchemaAndClosesTerminally() = runBlocking {
        assertMalformedRenewalEnvelope("schema") {
            it.addProperty("schema", "mbdsdr.sdr-lease/1")
        }
    }

    @Test
    fun renewalRejectsOkFalseAndClosesTerminally() = runBlocking {
        assertMalformedRenewalEnvelope("ok") { it.addProperty("ok", false) }
    }

    @Test
    fun renewalRejectsNonExclusiveAndClosesTerminally() = runBlocking {
        assertMalformedRenewalEnvelope("exclusive") { it.addProperty("exclusive", false) }
    }

    @Test
    fun renewalRejectsBlankDeviceIdAndClosesTerminally() = runBlocking {
        assertMalformedRenewalEnvelope("device_id") {
            it.getAsJsonObject("lease").addProperty("device_id", "   ")
        }
    }

    @Test
    fun renewalRejectsChangedDeviceIdAndClosesTerminally() = runBlocking {
        assertMalformedRenewalEnvelope("device_id") {
            it.getAsJsonObject("lease").addProperty("device_id", "dev-other")
        }
    }

    @Test
    fun missingOrMalformedLeaseIdFailsClosedWithoutDeviceOnlyRelease() = runBlocking {
        for (kind in listOf("missing", "blank", "number")) {
            val response = leaseJson()
            when (kind) {
                "missing" -> response.getAsJsonObject("lease").remove("lease_id")
                "blank" -> response.getAsJsonObject("lease").addProperty("lease_id", "   ")
                else -> response.getAsJsonObject("lease").addProperty("lease_id", 123)
            }
            val port = FakePort { response }
            val transport = FakeTransport()
            val session = SdrSession(port, transport, MutableClock(100.0)::now)

            val failure = runCatching {
                session.start("tok-h", "headset", 100_000_000L, 2_400_000)
            }.exceptionOrNull()

            assertTrue("$kind lease_id 必须拒绝启动", failure is RtlTcpException)
            assertTrue(failure!!.message!!.contains("lease_id"))
            assertEquals("$kind lease_id 不得连接 rtl_tcp", 0, transport.attempts)
            assertEquals("$kind lease_id 不得发送不安全的设备级释放", 0, port.releaseCalls)
            session.close()
            assertEquals("关闭重试也不得发送无 ID 释放", 0, port.releaseCalls)
            assertFalse(session.isActive)
        }
    }

    @Test
    fun staleRenewalIdFailsClosedAndReleasesOnlyTheRetainedId() = runBlocking {
        val clock = MutableClock(100.0)
        val stale = DeviceGatewayException("SDR 租约标识已过期或被替换", 409, "sdr_lease_stale")
        val renewLeaseIds = mutableListOf<String?>()
        val releaseLeaseIds = mutableListOf<String>()
        val port = object : SdrGatewayPort {
            override fun acquire(
                token: String,
                role: String,
                purpose: String?,
                renewLeaseId: String?,
            ): JsonObject {
                renewLeaseIds += renewLeaseId
                if (renewLeaseId == null) return leaseJson(expiresUnix = 110.0)
                throw stale
            }

            override suspend fun release(token: String, leaseId: String) {
                releaseLeaseIds += leaseId
            }
        }
        val conn = FakeConnection(listOf(header, bytes(1, 2)))
        val session = SdrSession(port, FakeTransport(conn), clock::now)
        session.start("tok-h", "headset", 100_000_000L, 2_400_000)

        val failure = runCatching { session.readIq(ByteArray(2)) }.exceptionOrNull()
        session.close()

        assertTrue(failure is RtlTcpException)
        assertTrue(failure!!.message!!.contains("续租失败"))
        assertSame(stale, failure.cause)
        assertEquals(listOf<String?>(null, "sdr-1"), renewLeaseIds)
        assertEquals("旧 ID 续租失败后也只能释放旧 ID", listOf("sdr-1"), releaseLeaseIds)
        assertTrue(conn.closed)
        assertFalse(session.isActive)
    }

    @Test
    fun sessionsSharingTokenCannotReleaseEachOthersLease() = runBlocking {
        var activeLeaseId: String? = null
        val acquireRenewLeaseIds = mutableListOf<String?>()
        val releaseLeaseIds = mutableListOf<String>()
        val port = object : SdrGatewayPort {
            override fun acquire(
                token: String,
                role: String,
                purpose: String?,
                renewLeaseId: String?,
            ): JsonObject {
                acquireRenewLeaseIds += renewLeaseId
                if (renewLeaseId == null) {
                    if (activeLeaseId != null) {
                        throw DeviceGatewayException("SDR 已被有效租约占用", 409, "sdr_leased")
                    }
                    activeLeaseId = "sdr-1"
                    return leaseJson()
                }
                if (renewLeaseId != activeLeaseId) {
                    throw DeviceGatewayException("SDR 租约标识已过期", 409, "sdr_lease_stale")
                }
                return leaseJson(renewed = true)
            }

            override suspend fun release(token: String, leaseId: String) {
                if (leaseId != activeLeaseId) {
                    throw DeviceGatewayException("只有当前持有者可以释放", 403, "not_holder")
                }
                releaseLeaseIds += leaseId
                activeLeaseId = null
            }
        }
        val first = SdrSession(port, FakeTransport(FakeConnection(listOf(header))))
        val second = SdrSession(port, FakeTransport(FakeConnection(listOf(header))))
        first.start("shared-token", "headset", 100_000_000L, 2_400_000)

        val secondFailure = runCatching {
            second.start("shared-token", "headset", 100_000_000L, 2_400_000)
        }.exceptionOrNull()

        assertTrue(secondFailure is DeviceGatewayException)
        val secondException = secondFailure as DeviceGatewayException
        assertEquals(409, secondException.status ?: -1)
        assertEquals("sdr_leased", secondException.errorCode)
        assertEquals("第二个会话也必须以无 ID 的新申请开始", listOf<String?>(null, null),
            acquireRenewLeaseIds)
        assertEquals("失败的新申请不得释放第一个会话的租约", emptyList<String>(), releaseLeaseIds)
        assertEquals("sdr-1", activeLeaseId)

        second.close()
        assertEquals("第二个会话关闭仍不得误释放", emptyList<String>(), releaseLeaseIds)
        first.close()
        assertEquals("第一个会话只释放自己的 lease_id", listOf("sdr-1"), releaseLeaseIds)
        assertNull(activeLeaseId)
    }

    @Test
    fun sessionsSharingTokenReleaseOnlyTheirOwnDistinctLeaseIds() = runBlocking {
        val clock = MutableClock(100.0)
        var currentLeaseId: String? = null
        var currentExpiry = 0.0
        var nextLease = 0
        val acquireRenewLeaseIds = mutableListOf<String?>()
        val releaseLeaseIds = mutableListOf<String>()
        val port = object : SdrGatewayPort {
            override fun acquire(
                token: String,
                role: String,
                purpose: String?,
                renewLeaseId: String?,
            ): JsonObject {
                acquireRenewLeaseIds += renewLeaseId
                if (renewLeaseId == null) {
                    if (currentLeaseId != null && clock.nowUnix < currentExpiry) {
                        throw DeviceGatewayException("SDR 已被有效租约占用", 409, "sdr_leased")
                    }
                    nextLease++
                    currentLeaseId = "sdr-$nextLease"
                    currentExpiry = clock.nowUnix + if (nextLease == 1) 10.0 else 300.0
                } else if (renewLeaseId != currentLeaseId) {
                    throw DeviceGatewayException("SDR 租约标识已过期", 409, "sdr_lease_stale")
                }
                return leaseJson(
                    expiresUnix = currentExpiry,
                    leaseId = currentLeaseId!!,
                    renewed = renewLeaseId != null,
                )
            }

            override suspend fun release(token: String, leaseId: String) {
                releaseLeaseIds += leaseId
                // 与客户端 v2 的 no_lease 语义一致：旧 ID 不存在不得影响新租约。
                if (leaseId == currentLeaseId) currentLeaseId = null
            }
        }
        val older = SdrSession(port, FakeTransport(FakeConnection(listOf(header))), clock::now)
        val newer = SdrSession(port, FakeTransport(FakeConnection(listOf(header))), clock::now)
        older.start("shared-token", "headset", 100_000_000L, 2_400_000)
        clock.nowUnix = 111.0
        newer.start("shared-token", "headset", 100_000_000L, 2_400_000)
        assertEquals("sdr-2", currentLeaseId)

        older.close()

        assertEquals("旧会话关闭不得误释放新会话租约", "sdr-2", currentLeaseId)
        newer.close()
        assertEquals("两个会话都必须发送各自保留的 lease_id", listOf("sdr-1", "sdr-2"),
            releaseLeaseIds)
        assertEquals(listOf<String?>(null, null), acquireRenewLeaseIds)
        assertNull(currentLeaseId)
    }

    @Test
    fun connectFailureReleasesLease() = runBlocking {
        val port = FakePort { leaseJson() }
        val session = SdrSession(port, FakeTransport())
        try {
            session.start("tok-h", "headset", 100_000_000L, 2_400_000)
            throw AssertionError("应当抛 RtlTcpException")
        } catch (e: RtlTcpException) {
            assertTrue(e.message!!.contains("127.0.0.1:1234"))
        }
        assertEquals(1, port.releaseCalls)
        assertFalse(session.isActive)
    }

    @Test
    fun badGreetingClosesConnectionAndReleases() = runBlocking {
        val bad = header.copyOf().also { it[3] = 0x31 }
        val conn = FakeConnection(listOf(bad))
        val port = FakePort { leaseJson() }
        val session = SdrSession(port, FakeTransport(conn))
        try {
            session.start("tok-h", "headset", 100_000_000L, 2_400_000)
            throw AssertionError("应当抛 RtlTcpException")
        } catch (e: RtlTcpException) {
            assertTrue(e.message!!.contains("RTL0"))
        }
        assertTrue(conn.closed)
        assertEquals(1, port.releaseCalls)
    }

    @Test
    fun outOfRangeTuneClosesAndReleases() = runBlocking {
        val conn = FakeConnection(listOf(header))
        val port = FakePort { leaseJson() }
        val session = SdrSession(port, FakeTransport(conn))
        try {
            session.start("tok-h", "headset", 1_000_000L, 2_400_000)
            throw AssertionError("应当抛 IllegalArgumentException")
        } catch (e: IllegalArgumentException) {
            assertTrue(e.message!!.contains("越界"))
        }
        assertTrue(conn.closed)
        assertEquals(1, port.releaseCalls)
        assertFalse(session.isActive)
    }

    @Test
    fun acquireFailureDoesNotRelease() = runBlocking {
        val port = FakePort { throw DeviceGatewayException("未配对：先完成配对") }
        val session = SdrSession(port, FakeTransport())
        try {
            session.start("tok-h", "headset", 100_000_000L, 2_400_000)
            throw AssertionError("应当抛 DeviceGatewayException")
        } catch (e: DeviceGatewayException) {
            assertTrue(e.message!!.contains("未配对"))
        }
        assertEquals(1, port.acquireCalls)
        assertEquals(0, port.releaseCalls)
    }

    @Test
    fun startTwiceIsRejectedWithoutSecondLease() = runBlocking {
        val conn = FakeConnection(listOf(header))
        val port = FakePort { leaseJson() }
        val session = SdrSession(port, FakeTransport(conn))
        session.start("tok-h", "headset", 100_000_000L, 2_400_000)
        try {
            session.start("tok-h", "headset", 100_000_000L, 2_400_000)
            throw AssertionError("应当抛 IllegalStateException")
        } catch (e: IllegalStateException) {
            assertTrue(e.message!!.contains("已启动"))
        }
        assertEquals(1, port.acquireCalls)
        session.close()
    }

    @Test
    fun leaseWithFutureExpiryPermitsReadsBeforeExpiry() = runBlocking {
        val clock = MutableClock(100.0)
        val conn = FakeConnection(listOf(header, bytes(10, 20, 30, 40)))
        val port = FakePort { leaseJson(expiresUnix = 200.0) }
        val session = SdrSession(port, FakeTransport(conn), clock::now)

        session.start("tok-h", "headset", 100_000_000L, 2_400_000)
        val iq = ByteArray(4)

        assertEquals(4, session.readIq(iq))
        assertArrayEquals(bytes(10, 20, 30, 40), iq)
        assertEquals(1, port.acquireCalls)
        session.close()
    }

    @Test
    fun readAtOrAfterExpiryFailsClosesSocketAndNeverRenewsExpiredLease() = runBlocking {
        val clock = MutableClock(100.0)
        val conn = FakeConnection(listOf(header, bytes(10, 20, 30, 40)))
        val port = FakePort { leaseJson(expiresUnix = 200.0) }
        val session = SdrSession(port, FakeTransport(conn), clock::now)
        session.start("tok-h", "headset", 100_000_000L, 2_400_000)

        clock.nowUnix = 200.0
        val atExpiry = runCatching { session.readIq(ByteArray(4)) }.exceptionOrNull()
        assertTrue("到期当刻必须拒绝读取", atExpiry is RtlTcpException)
        assertTrue(atExpiry!!.message!!.contains("租约已到期"))
        assertTrue(conn.closed)
        assertFalse(session.isActive)
        assertNull(session.info)
        assertEquals("到期后不得再申请/续租", 1, port.acquireCalls)

        clock.nowUnix = 201.0
        val afterExpiry = runCatching { session.readIq(ByteArray(4)) }.exceptionOrNull()
        assertTrue("终态错误必须保留", afterExpiry is RtlTcpException)
        assertTrue(afterExpiry!!.message!!.contains("租约已到期"))
        assertEquals(1, port.acquireCalls)
        session.close()
        assertEquals(1, port.releaseCalls)
    }

    @Test
    fun missingExpiryFailsClosedWithoutConnecting() = runBlocking {
        val port = FakePort {
            JsonParser.parseString(
                """{"ok":true,"schema":"mbdsdr.sdr-lease/2","exclusive":true,
                   "lease":{"lease_id":"sdr-1","device_id":"dev-h"},
                   "rtl_tcp":{"host":"127.0.0.1","port":1234}}""").asJsonObject
        }
        val transport = FakeTransport()
        val session = SdrSession(port, transport, MutableClock(100.0)::now)

        val failure = runCatching {
            session.start("tok-h", "headset", 100_000_000L, 2_400_000)
        }.exceptionOrNull()

        assertTrue("协议要求到期时间，缺失不能视为无限期", failure is RtlTcpException)
        assertTrue(failure!!.message!!.contains("expires_unix"))
        assertEquals(0, transport.attempts)
        assertEquals(1, port.releaseCalls)
        assertEquals("即使后续字段非法，也只用已解析的 ID 清理", listOf("sdr-1"),
            port.releaseLeaseIds)
        assertFalse(session.isActive)
    }

    @Test
    fun malformedExpiryFailsClosedWithoutConnecting() = runBlocking {
        val port = FakePort {
            JsonParser.parseString(
                """{"ok":true,"schema":"mbdsdr.sdr-lease/2","exclusive":true,
                   "lease":{"lease_id":"sdr-1","device_id":"dev-h","expires_unix":"later"},
                   "rtl_tcp":{"host":"127.0.0.1","port":1234}}""").asJsonObject
        }
        val transport = FakeTransport()
        val session = SdrSession(port, transport, MutableClock(100.0)::now)

        val failure = runCatching {
            session.start("tok-h", "headset", 100_000_000L, 2_400_000)
        }.exceptionOrNull()

        assertTrue("非数值到期时间必须拒绝", failure is RtlTcpException)
        assertTrue(failure!!.message!!.contains("expires_unix"))
        assertEquals(0, transport.attempts)
        assertEquals(1, port.releaseCalls)
        assertEquals(listOf("sdr-1"), port.releaseLeaseIds)
    }

    @Test
    fun renewsSameLeaseBeforeExpiryAndUsesExtendedDeadline() = runBlocking {
        val clock = MutableClock(100.0)
        var responses = 0
        val port = FakePort {
            if (++responses == 1) {
                leaseJson(expiresUnix = 110.0)
            } else {
                leaseJson(expiresUnix = 200.0, leaseId = "sdr-1", renewed = true)
            }
        }
        val conn = FakeConnection(listOf(header, bytes(1, 2), bytes(3, 4)))
        val session = SdrSession(port, FakeTransport(conn), clock::now)
        session.start("tok-h", "headset", 100_000_000L, 2_400_000)

        val first = ByteArray(2)
        assertEquals(2, session.readIq(first))
        assertArrayEquals(bytes(1, 2), first)
        assertEquals(2, port.acquireCalls)
        assertEquals("续租必须携带当前 lease_id", listOf<String?>(null, "sdr-1"),
            port.acquireRenewLeaseIds)

        clock.nowUnix = 110.0
        val second = ByteArray(2)
        assertEquals(2, session.readIq(second))
        assertArrayEquals(bytes(3, 4), second)
        assertEquals("续租后原到期时刻不再拒绝读取", 2, port.acquireCalls)
        session.close()
        assertEquals("续租后仍释放同一个 lease_id", listOf("sdr-1"), port.releaseLeaseIds)
    }

    @Test
    fun renewalCannotResurrectAnExpiredLease() = runBlocking {
        val clock = MutableClock(100.0)
        var responses = 0
        val port = FakePort {
            if (++responses == 1) {
                leaseJson(expiresUnix = 101.0)
            } else {
                leaseJson(expiresUnix = 200.0, leaseId = "sdr-new", renewed = false)
            }
        }
        val conn = FakeConnection(listOf(header, bytes(1, 2)))
        val session = SdrSession(port, FakeTransport(conn), clock::now)
        session.start("tok-h", "headset", 100_000_000L, 2_400_000)

        val failure = runCatching { session.readIq(ByteArray(2)) }.exceptionOrNull()

        assertTrue("服务端拒绝续租时必须fail closed", failure is RtlTcpException)
        assertTrue(failure!!.message!!.contains("未被安全续租"))
        assertTrue(conn.closed)
        assertFalse(session.isActive)
        assertEquals(2, port.acquireCalls)
        session.close()
        assertEquals("拒绝换租后只能释放原 lease_id", listOf("sdr-1"), port.releaseLeaseIds)
    }

    @Test
    fun readBeforeStartIsRejected() = runBlocking {
        val session = SdrSession(FakePort { leaseJson() }, FakeTransport())
        try {
            session.readIq(ByteArray(8))
            throw AssertionError("应当抛 RtlTcpException")
        } catch (e: RtlTcpException) {
            assertTrue(e.message!!.contains("未启动"))
        }
    }

    private class StopAfterFrame : Exception()

    /**
     * 慢但成功的续租不能把整条接收链判成「拼帧超时」。
     *
     * 续租（最坏 6 s 连接 + 6 s 读）就发生在 `readIq` 里面；拼帧预算必须容得下
     * 它，否则一次 11 s 的续租会让面板停掉一个**仍然健康**的会话，报的原因
     * 还是假的（续租其实成功了）。这条用例把 `SdrSession` 与
     * `readSpectrumLoop` 串起来，钉住跨模块的这条时间关系。
     */
    @Test
    fun slowButSuccessfulRenewalInsideReadKeepsReceiving() = runBlocking {
        val clock = MutableClock(100.0)
        var responses = 0
        val port = FakePort {
            if (++responses == 1) {
                leaseJson(expiresUnix = 110.0)      // 30 s 续租窗内，首次读取即续租
            } else {
                clock.nowUnix += 11.0               // 续租 HTTP 花了 11 s
                leaseJson(expiresUnix = 200.0, renewed = true)
            }
        }
        val frameBytes = SdrSession.DEFAULT_FFT_SIZE * 2
        val conn = FakeConnection(listOf(header, ByteArray(frameBytes) { 127 }))
        val session = SdrSession(port, FakeTransport(conn), clock::now)
        session.start("tok-h", "headset", 100_000_000L, 2_400_000)

        var frames = 0
        val failure = runCatching {
            readSpectrumLoop(
                read = session::readIq,
                onFrame = {
                    frames++
                    throw StopAfterFrame()
                },
                nowMs = { (clock.nowUnix * 1000.0).toLong() },
            )
        }.exceptionOrNull()

        assertTrue("11 s 续租后应照常出帧，实际失败：$failure", failure is StopAfterFrame)
        assertEquals(1, frames)
        assertEquals("续租只发一次", listOf<String?>(null, "sdr-1"), port.acquireRenewLeaseIds)
        assertTrue(session.isActive)
        session.close()
        assertEquals(listOf("sdr-1"), port.releaseLeaseIds)
    }
}
