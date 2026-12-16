package com.mbdsdr.spatial.sdr

import com.google.gson.JsonObject
import com.mbdsdr.spatial.net.DeviceGatewayClient
import com.mbdsdr.spatial.net.RtlTcpClient
import com.mbdsdr.spatial.net.RtlTcpConnection
import com.mbdsdr.spatial.net.RtlTcpException
import com.mbdsdr.spatial.net.RtlTcpTransport
import com.mbdsdr.spatial.net.SocketRtlTcpTransport
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

/** 授权端口的窄接口：单测可完全离线替换。 */
interface SdrGatewayPort {
    /** 申请/续租 SDR 独占授权；新申请传 null，续租传当前 lease_id。 */
    fun acquire(
        token: String,
        role: String,
        purpose: String?,
        renewLeaseId: String?,
    ): JsonObject

    /** 按确切 lease_id 释放；实现必须切到 IO，失败必须抛给调用方。 */
    suspend fun release(token: String, leaseId: String)
}

/** 用现有 `DeviceGatewayClient` 实现授权端口（只读 HTTP + SDR 授权）。 */
class DeviceGatewaySdrPort(
    private val client: DeviceGatewayClient,
) : SdrGatewayPort {
    override fun acquire(
        token: String,
        role: String,
        purpose: String?,
        renewLeaseId: String?,
    ): JsonObject = client.sdrLeaseV2(token, role, purpose, renewLeaseId)

    override suspend fun release(token: String, leaseId: String): Unit =
        withContext(Dispatchers.IO) {
            client.sdrReleaseV2(token, leaseId)
        }
}

/** 一次已建立的 SDR 会话（授权 + 连接 + 调谐后的快照）。 */
data class SdrSessionInfo(
    val endpointHost: String,
    val endpointPort: Int,
    val tunerType: Int,
    val gainCount: Int,
    val centerHz: Long,
    val sampleRateHz: Int,
)

/**
 * 把「SDR 授权 → rtl_tcp 连接 → 调谐」串成一次会话（M4.2）。
 *
 * 不读 I/Q 循环、不做 FFT、不碰 UI：`readIq` 交由上层节奏调用。
 * 租约一经取得立即登记，因此连接/调谐期间的停止、关窗或取消都能释放它。
 * 到期前安全续租；到期或续租失败会终态关闭连接并释放授权，不再返回 I/Q。
 * 每个实例只关闭一次；需要重开时新建实例，避免旧启动写回新会话。
 */
class SdrSession(
    private val gateway: SdrGatewayPort,
    private val transport: RtlTcpTransport = SocketRtlTcpTransport(),
    private val clock: () -> Double = { System.currentTimeMillis() / 1000.0 },
) : SdrSource {
    private enum class State { IDLE, STARTING, ACTIVE, CLOSING, CLOSED }

    private val lock = Any()
    private val gatewayMutex = Mutex()
    private val renewalLock = Any()
    private val cleanupScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var closeTail: CompletableDeferred<Unit> =
        CompletableDeferred<Unit>().apply { complete(Unit) }

    @Volatile private var state = State.IDLE
    @Volatile private var client: RtlTcpClient? = null
    @Volatile private var token: String? = null
    @Volatile private var terminalFailure: RtlTcpException? = null
    @Volatile private var leaseExpiresUnix: Double? = null
    private var connectingClient: RtlTcpClient? = null
    private var pendingConnection: RtlTcpConnection? = null
    private var leaseRecorded: CompletableDeferred<Unit>? = null
    private var leaseId: String? = null
    private var leaseDeviceId: String? = null
    private var leaseRole: String? = null
    private var leasePurpose: String? = null
    private var nextRenewalAllowedUnix: Double = 0.0

    /** 已建立的会话快照；未启动为 null。 */
    @Volatile
    override var info: SdrSessionInfo? = null
        private set

    val isActive: Boolean get() = state == State.ACTIVE

    /**
     * 申请授权并用返回的 rtl_tcp 地址连接、调谐。
     * 已在会话中或已关闭时再调用会抛 [IllegalStateException]，不重复占租约。
     * 取消或失败会以不可取消上下文完成清理，释放异常优先向上报告。
     */
    suspend fun start(
        token: String,
        role: String,
        centerHz: Long,
        sampleRateHz: Int,
        gainTenthDb: Int? = null,
        ppm: Int = 0,
        purpose: String? = null,
    ): SdrSessionInfo {
        val leaseReady = CompletableDeferred<Unit>()
        synchronized(lock) {
            if (state != State.IDLE) {
                throw IllegalStateException("SDR 会话已启动或已关闭：新建会话后再 start()")
            }
            state = State.STARTING
            leaseRecorded = leaseReady
        }
        try {
            val lease = try {
                // 新申请必须省略 renew_lease_id，不能继承同 token 的已有租约。
                gatewayMutex.withLock {
                    gateway.acquire(token, role, purpose, renewLeaseId = null)
                }
            } catch (e: Exception) {
                leaseReady.complete(Unit)
                throw e
            }
            // 先取得可审计的 lease_id，再把它与 token 一起登记并放行清理。
            // 之后即使 schema/到期时间/端点校验失败，也只释放这个确切租约。
            val acquiredLeaseId = try {
                parseLeaseId(lease)
            } catch (e: Exception) {
                leaseReady.complete(Unit)
                throw e
            }
            synchronized(lock) {
                this.token = token
                leaseId = acquiredLeaseId
                leaseRole = role
                leasePurpose = purpose
            }
            leaseReady.complete(Unit)

            // 2xx 不代表授权成功：连接前先验证完整 v2 信封并锚定本机 device_id。
            val leaseEnvelope = parseLeaseEnvelope(lease, expectedDeviceId = null)
            synchronized(lock) {
                if (state != State.STARTING) throw RtlTcpException("SDR 会话已停止")
                leaseDeviceId = leaseEnvelope.deviceId
                leaseExpiresUnix = leaseEnvelope.expiresUnix
                nextRenewalAllowedUnix = 0.0
            }
            currentCoroutineContext().ensureActive()
            val endpoint = lease.getAsJsonObject("rtl_tcp")
                ?: throw RtlTcpException("授权回执缺少 rtl_tcp 地址")
            val host = endpoint.get("host")?.takeIf { it.isJsonPrimitive }?.asString
                ?.takeIf { it.isNotBlank() }
                ?: throw RtlTcpException("授权回执的 rtl_tcp.host 为空")
            val port = endpoint.get("port")?.takeIf { it.isJsonPrimitive }?.asInt ?: 0
            if (port !in 1..65535) {
                throw RtlTcpException("授权回执的 rtl_tcp.port 非法：$port")
            }
            if (clockSeconds() >= leaseEnvelope.expiresUnix) {
                throw RtlTcpException("SDR 租约已到期，不能建立接收会话")
            }

            val rtl = RtlTcpClient(closeAwareTransport())
            synchronized(lock) {
                if (state != State.STARTING) throw RtlTcpException("SDR 会话已停止")
                connectingClient = rtl
            }
            val header = rtl.connect(host, port)
            rtl.tune(
                centerHz = centerHz,
                sampleRateHz = sampleRateHz,
                gainTenthDb = gainTenthDb,
                ppm = ppm,
            )
            val built = SdrSessionInfo(
                endpointHost = host,
                endpointPort = port,
                tunerType = header.tunerType,
                gainCount = header.gainCount,
                centerHz = centerHz,
                sampleRateHz = sampleRateHz,
            )
            val activeExpiry = synchronized(lock) { leaseExpiresUnix }
                ?: throw RtlTcpException("SDR 租约缺少到期时间")
            if (clockSeconds() >= activeExpiry) {
                throw RtlTcpException("SDR 租约在连接调谐期间到期")
            }
            val accepted = synchronized(lock) {
                if (state != State.STARTING) {
                    false
                } else {
                    client = rtl
                    connectingClient = null
                    pendingConnection = null
                    info = built
                    state = State.ACTIVE
                    true
                }
            }
            if (!accepted) throw RtlTcpException("SDR 会话已停止")
            return built
        } catch (e: Exception) {
            try {
                close()
            } catch (cleanupFailure: Exception) {
                cleanupFailure.addSuppressed(e)
                throw cleanupFailure
            }
            throw e
        } finally {
            synchronized(lock) {
                if (leaseRecorded === leaseReady) leaseRecorded = null
            }
        }
    }

    /** 在传输返回连接的瞬间登记，关窗才能打断阻塞中的问候头读取。 */
    private fun closeAwareTransport(): RtlTcpTransport = object : RtlTcpTransport {
        override fun connect(host: String, port: Int): RtlTcpConnection {
            val conn = transport.connect(host, port)
            synchronized(lock) {
                if (state != State.STARTING) {
                    try {
                        conn.close()
                    } catch (closeFailure: Exception) {
                        RtlTcpException("SDR 会话已停止", closeFailure)
                    }
                    throw RtlTcpException("SDR 会话已停止")
                }
                pendingConnection = conn
            }
            return conn
        }
    }

    /**
     * 读一段原始 I/Q（短读允许）；未启动或已断开会抛 [RtlTcpException]，
     * 租约到期或无法安全续租会抛带「租约已到期/续租失败」的 [RtlTcpException] 并关闭会话。
     */
    fun readIq(buffer: ByteArray): Int = readIq(buffer, 0, buffer.size)

    /** 从 [offset] 起最多读 [length] 字节（拼帧用）。 */
    override fun readIq(buffer: ByteArray, offset: Int, length: Int): Int {
        terminalFailure?.let { throw it }
        val rtl = client ?: throw RtlTcpException("SDR 会话未启动")
        renewLeaseIfNeeded(rtl)
        val readExpiry = leaseExpiresUnix
            ?: failLeaseExpired(rtl, "SDR 租约缺少到期时间，已停止接收")
        if (clockSeconds() >= readExpiry) {
            failLeaseExpired(rtl, "SDR 租约已到期，已停止接收")
        }
        val n = try {
            rtl.readIq(buffer, offset, length)
        } catch (e: RtlTcpException) {
            val currentExpiry = leaseExpiresUnix
            if (currentExpiry != null && clockSeconds() >= currentExpiry) {
                failLeaseExpired(rtl, "SDR 租约已到期，已停止接收", e)
            }
            throw e
        }
        val currentExpiry = leaseExpiresUnix
            ?: failLeaseExpired(rtl, "SDR 租约缺少到期时间，已停止接收")
        if (clockSeconds() >= currentExpiry) {
            failLeaseExpired(rtl, "SDR 租约已到期，已停止接收")
        }
        return n
    }

    /**
     * 活动会话内重调谐中心频率（过境多普勒补偿）。
     *
     * 只发一条 0x01，不重新申请授权、不重发采样率/增益/ppm；
     * 未启动/已停止/租约到期都按与 [readIq] 相同的终态错误处理，不静默继续。
     */
    override fun retune(centerHz: Long) {
        terminalFailure?.let { throw it }
        val rtl = client ?: throw RtlTcpException("SDR 会话未启动")
        renewLeaseIfNeeded(rtl)
        val expiry = leaseExpiresUnix
            ?: failLeaseExpired(rtl, "SDR 租约缺少到期时间，已停止接收")
        if (clockSeconds() >= expiry) {
            failLeaseExpired(rtl, "SDR 租约已到期，已停止接收")
        }
        try {
            rtl.setCenterFrequency(centerHz)
        } catch (e: RtlTcpException) {
            val currentExpiry = leaseExpiresUnix
            if (currentExpiry != null && clockSeconds() >= currentExpiry) {
                failLeaseExpired(rtl, "SDR 租约已到期，已停止接收", e)
            }
            throw e
        }
        synchronized(lock) {
            if (state == State.ACTIVE && client === rtl) {
                info = info?.copy(centerHz = centerHz)
            }
        }
    }

    /**
     * 只在到期前 30 秒内尝试一次续租，并至少间隔 5 秒；绝不在到期后补申请。
     * 服务端必须明确回报同一 lease_id 的 renewed=true，且新到期时刻确实延长。
     */
    private fun renewLeaseIfNeeded(rtl: RtlTcpClient) {
        synchronized(renewalLock) {
            terminalFailure?.let { throw it }
            val snapshot = synchronized(lock) {
                if (state != State.ACTIVE || client !== rtl) return
                LeaseSnapshot(
                    token = token,
                    role = leaseRole,
                    purpose = leasePurpose,
                    id = leaseId,
                    deviceId = leaseDeviceId,
                    expiresUnix = leaseExpiresUnix,
                    nextRenewalAllowedUnix = nextRenewalAllowedUnix,
                )
            }
            val now = clockSeconds()
            val expiry = snapshot.expiresUnix
                ?: failLeaseExpired(rtl, "SDR 租约缺少到期时间，已停止接收")
            if (now >= expiry) {
                failLeaseExpired(rtl, "SDR 租约已到期，已停止接收")
            }
            if (now < expiry - RENEWAL_WINDOW_SECONDS ||
                now < snapshot.nextRenewalAllowedUnix
            ) {
                return
            }
            synchronized(lock) { nextRenewalAllowedUnix = now + MIN_RENEWAL_INTERVAL_SECONDS }

            val response = try {
                runBlocking {
                    gatewayMutex.withLock {
                        synchronized(lock) {
                            if (state != State.ACTIVE || client !== rtl) {
                                throw RtlTcpException("SDR 会话已停止")
                            }
                        }
                        gateway.acquire(
                            token = snapshot.token
                                ?: throw RtlTcpException("SDR 会话未持有授权"),
                            role = snapshot.role
                                ?: throw RtlTcpException("SDR 会话缺少角色"),
                            purpose = snapshot.purpose,
                            renewLeaseId = snapshot.id
                                ?: throw RtlTcpException("SDR 会话缺少租约标识"),
                        )
                    }
                }
            } catch (e: Exception) {
                if (synchronized(lock) { state != State.ACTIVE }) {
                    throw RtlTcpException("SDR 会话已停止", e)
                }
                failLeaseExpired(rtl, "SDR 租约续租失败，已停止接收", e)
            }

            if (synchronized(lock) { state != State.ACTIVE || client !== rtl }) {
                throw RtlTcpException("SDR 会话已停止")
            }
            val renewed = response.get("renewed")?.takeIf { it.isJsonPrimitive }
                ?.takeIf { it.asJsonPrimitive.isBoolean }?.asBoolean
            val renewedEnvelope = try {
                parseLeaseEnvelope(response, snapshot.deviceId)
            } catch (e: RtlTcpException) {
                failLeaseExpired(rtl, "SDR 续租回执不合法（${e.message}），已停止接收", e)
            }
            val completedAt = clockSeconds()
            if (renewed != true || renewedEnvelope.leaseId != snapshot.id ||
                renewedEnvelope.expiresUnix <= expiry ||
                renewedEnvelope.expiresUnix <= completedAt
            ) {
                failLeaseExpired(rtl, "SDR 租约未被安全续租，已停止接收")
            }
            synchronized(lock) {
                if (state != State.ACTIVE || client !== rtl) {
                    throw RtlTcpException("SDR 会话已停止")
                }
                leaseExpiresUnix = renewedEnvelope.expiresUnix
            }
        }
    }

    private data class LeaseSnapshot(
        val token: String?,
        val role: String?,
        val purpose: String?,
        val id: String?,
        val deviceId: String?,
        val expiresUnix: Double?,
        val nextRenewalAllowedUnix: Double,
    )

    private data class LeaseEnvelope(
        val leaseId: String,
        val deviceId: String,
        val expiresUnix: Double,
    )

    private fun parseLeaseId(response: JsonObject): String {
        val lease = response.get("lease")
            ?.takeIf { it.isJsonObject }?.asJsonObject
            ?: throw RtlTcpException("授权回执缺少 lease")
        return lease.get("lease_id")
            ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }
            ?.asString
            ?.takeIf { it.isNotBlank() }
            ?: throw RtlTcpException("授权回执缺少有效 lease.lease_id")
    }

    private fun parseLeaseEnvelope(
        response: JsonObject,
        expectedDeviceId: String?,
    ): LeaseEnvelope {
        val schema = response.get("schema")
            ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }
            ?.asString
        if (schema != SDR_LEASE_SCHEMA) {
            throw RtlTcpException("授权回执的 schema 必须是 $SDR_LEASE_SCHEMA")
        }
        val ok = response.get("ok")
            ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isBoolean }
            ?.asBoolean
        if (ok != true) {
            throw RtlTcpException("授权回执的 ok 必须为 true")
        }
        val exclusive = response.get("exclusive")
            ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isBoolean }
            ?.asBoolean
        if (exclusive != true) {
            throw RtlTcpException("授权回执的 exclusive 必须为 true")
        }
        val lease = response.get("lease")
            ?.takeIf { it.isJsonObject }?.asJsonObject
            ?: throw RtlTcpException("授权回执缺少 lease")
        val deviceId = lease.get("device_id")
            ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }
            ?.asString
            ?.takeIf { it.isNotBlank() }
            ?: throw RtlTcpException("授权回执缺少有效 lease.device_id")
        if (expectedDeviceId != null && deviceId != expectedDeviceId) {
            throw RtlTcpException("授权回执的 lease.device_id 与初始授权不一致")
        }
        val leaseId = parseLeaseId(response)
        val expiresUnix = lease.get("expires_unix")
            ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isNumber }
            ?.asDouble
            ?: throw RtlTcpException("授权回执缺少有效 lease.expires_unix")
        if (!expiresUnix.isFinite() || expiresUnix <= 0.0) {
            throw RtlTcpException("授权回执的 lease.expires_unix 非法：$expiresUnix")
        }
        return LeaseEnvelope(leaseId, deviceId, expiresUnix)
    }

    private fun clockSeconds(): Double = clock().also {
        if (!it.isFinite() || it <= 0.0) {
            throw RtlTcpException("SDR 会话时钟无效：$it")
        }
    }

    /** 同步切断本地 I/Q，再异步释放授权；后续读取永远走同一个终态错误。 */
    private fun failLeaseExpired(
        rtl: RtlTcpClient,
        message: String,
        cause: Throwable? = null,
    ): Nothing {
        val failure = RtlTcpException(message, cause)
        val enteredActive = synchronized(lock) {
            if (terminalFailure == null) terminalFailure = failure
            if (state == State.ACTIVE) {
                state = State.CLOSING
                client = null
                connectingClient = null
                pendingConnection = null
                info = null
                true
            } else {
                false
            }
        }
        if (enteredActive) {
            runCatching { rtl.close() }
            cleanupScope.launch { runCatching { close() } }
        }
        throw terminalFailure ?: failure
    }

    /**
     * 先关本地连接，再按确切 lease_id 释放授权；并发调用串行且成功后幂等。
     * 释放失败原样抛出并保留 token/lease_id，下一次 close 可重试，绝不伪装成功。
     * 清理使用不可取消上下文，调用方取消也不能丢掉已取得的租约。
     */
    override suspend fun close() = withContext(NonCancellable) {
        val done = CompletableDeferred<Unit>()
        val previous = synchronized(lock) {
            val tail = closeTail
            closeTail = done
            tail
        }
        try {
            previous.await()
            closeSerialized()
        } finally {
            done.complete(Unit)
        }
    }

    private suspend fun closeSerialized() {
        val leaseReady: CompletableDeferred<Unit>?
        val rtl: RtlTcpClient?
        val conn: RtlTcpConnection?
        synchronized(lock) {
            if (state == State.CLOSED && token == null && leaseId == null &&
                client == null && connectingClient == null && pendingConnection == null
            ) {
                return
            }
            state = State.CLOSING
            leaseReady = leaseRecorded
            rtl = client ?: connectingClient
            conn = pendingConnection
            client = null
            connectingClient = null
            pendingConnection = null
            info = null
        }

        var localFailure: Throwable? = null
        try {
            if (conn != null) conn.close() else rtl?.close()
        } catch (e: Throwable) {
            localFailure = e
        }
        // close 可能早于 acquire 返回；等到租约登记后再决定由谁释放。
        leaseReady?.await()

        var releaseFailure: Throwable? = null
        var released = false
        val heldLease = synchronized(lock) { token to leaseId }
        val heldToken = heldLease.first
        val heldLeaseId = heldLease.second
        if (heldToken != null && heldLeaseId != null) {
            try {
                gatewayMutex.withLock { gateway.release(heldToken, heldLeaseId) }
                released = true
            } catch (e: Throwable) {
                releaseFailure = e
            }
        }
        synchronized(lock) {
            // 只有确切 lease_id 释放成功才丢弃凭据；失败时保留下一次重试所需值。
            if (released && token === heldToken && leaseId === heldLeaseId) {
                token = null
                leaseId = null
            }
            leaseExpiresUnix = null
            leaseDeviceId = null
            leaseRole = null
            leasePurpose = null
            state = State.CLOSED
        }
        val failure = releaseFailure ?: localFailure
        if (failure != null) {
            if (releaseFailure != null && localFailure != null && releaseFailure !== localFailure) {
                releaseFailure.addSuppressed(localFailure)
            }
            throw failure
        }
    }

    companion object {
        private const val SDR_LEASE_SCHEMA = "mbdsdr.sdr-lease/2"
        private const val RENEWAL_WINDOW_SECONDS = 30.0
        private const val MIN_RENEWAL_INTERVAL_SECONDS = 5.0

        /** 默认采样率（Hz）：rtl_tcp 常用档。 */
        const val DEFAULT_SAMPLE_RATE_HZ = 2_400_000

        /** 默认 FFT 点数（2 的幂）。 */
        const val DEFAULT_FFT_SIZE = 1024
    }
}
