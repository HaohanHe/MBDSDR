package com.mbdsdr.spatial.net

import com.google.gson.Gson
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/**
 * 头显侧「多设备网关」只读客户端（M4 数据层）。
 *
 * 与手机 `DeviceGatewayClient` / 桌面 `device_gateway.py` 共用同一 HTTP 契约：
 * `GET /health`、`POST /pair`、`GET /roster`、`GET /panorama`、`GET /passes`、
 * `GET /poses`、`GET /fuse`、`GET /commands/next`；`POST /pose` 只允许角色白名单里的执行器。
 * 没有任何写硬件/改站址端点。
 *
 * 传输可注入：单测用假传输完全离线，不碰真实网络。
 */
data class GatewayResponse(val status: Int, val body: String)

private fun privateIpv4Host(rawHost: String): String {
    val host = rawHost.trim()
    val parts = host.split('.')
    require(parts.size == 4) { "网关主机必须是局域网 IPv4 地址" }
    val octets = parts.map { part ->
        require(part.isNotEmpty() && part.all(Char::isDigit)) {
            "网关主机必须是局域网 IPv4 地址"
        }
        require(part.length == 1 || part.first() != '0') {
            "网关主机必须是局域网 IPv4 地址"
        }
        part.toIntOrNull()?.takeIf { it in 0..255 }
            ?: throw IllegalArgumentException("网关主机必须是局域网 IPv4 地址")
    }
    val (a, b, _, _) = octets
    val allowed = a == 10 || a == 127 ||
        (a == 169 && b == 254) ||
        (a == 172 && b in 16..31) ||
        (a == 192 && b == 168)
    require(allowed) { "网关主机必须是局域网 IPv4 地址" }
    return host
}

fun interface GatewayTransport {
    fun send(
        url: String,
        method: String,
        headers: Map<String, String>,
        body: String?,
    ): GatewayResponse
}

class DeviceGatewayException @JvmOverloads constructor(
    message: String,
    val status: Int? = null,
    val errorCode: String? = null,
) : Exception(message)

class DeviceGatewayClient(
    host: String,
    private val port: Int,
    private val transport: GatewayTransport = HttpGatewayTransport(),
) {
    init {
        require(port in 1..65535) { "网关端口必须在 1..65535" }
    }

    private val host = privateIpv4Host(host)

    companion object {
        /** 角色白名单，与桌面 `device_gateway.ROLES` 一致。 */
        val ROLES = listOf(
            "lens", "eyepiece", "telescope-mount", "antenna-mount",
            "handheld", "headset",
        )

        /** 允许上报位姿的角色（手机绑望远镜/天线时也是执行器）。 */
        val POSE_ROLES = listOf(
            "lens", "eyepiece", "telescope-mount", "antenna-mount",
        )
    }

    private val gson = Gson()
    val baseUrl: String = "http://$host:$port"

    /** 免 token 探活；返回原始对象（含 pairing_required/roles）。 */
    fun health(): JsonObject = decode(send("GET", "/health", null, null))

    /** 用 6 位配对码换 token；缺 token 视为失败，不当成功。 */
    fun pair(code: String, deviceName: String, role: String): JsonObject {
        if (role !in ROLES) {
            throw DeviceGatewayException("角色必须是 ${ROLES.joinToString("/")} 之一")
        }
        val payload = JsonObject().apply {
            addProperty("code", code)
            addProperty("device_name", deviceName)
            addProperty("role", role)
        }
        val out = decode(send("POST", "/pair", null, gson.toJson(payload)))
        val token = out.get("token")
        if (token == null || !token.isJsonPrimitive || token.asString.isEmpty()) {
            throw DeviceGatewayException("配对回执缺少 token，未保存任何凭据")
        }
        return out
    }

    fun roster(token: String): JsonObject = decode(send("GET", "/roster", token, null))

    fun panorama(token: String): JsonObject =
        decode(send("GET", "/panorama", token, null))

    fun poses(token: String): JsonObject = decode(send("GET", "/poses", token, null))

    /** 权威端过境预报（`mbdsdr.sat-passes/1`）。 */
    fun passes(token: String): JsonObject = decode(send("GET", "/passes", token, null))

    /**
     * 权威端状态（`mbdsdr.desktop-status/1`）：station + sdr + gnss + missing。
     * SDR 的 connected/stalled/reconnect 与 GNSS 的 connected/fix 才是实时事实；
     * 字段可缺/null，消费端不得猜在线或定位。GNSS 段不含坐标。
     */
    fun status(token: String): JsonObject = decode(send("GET", "/status", token, null))

    /** 权威端只读频谱快照（`mbdsdr.spectrum-snapshot/1`）；没有可读帧时桌面回 503。 */
    fun spectrum(token: String): JsonObject =
        decode(send("GET", "/spectrum", token, null))

    /** SDR 授权状态（`mbdsdr.sdr-lease/1`）；rtl_tcp 地址只回当前持有者。 */
    fun sdrStatus(token: String): JsonObject =
        decode(send("GET", "/sdr/lease", token, null))

    /** 申请/续租 SDR 独占授权；只有 headset 角色可用（其它角色本地即拒）。 */
    fun sdrLease(token: String, role: String, purpose: String? = null): JsonObject {
        if (role != "headset") {
            throw DeviceGatewayException("角色 $role 不能直连 SDR；只有 headset 可申请授权")
        }
        val payload = JsonObject().apply {
            if (!purpose.isNullOrBlank()) addProperty("purpose", purpose.trim())
        }
        return decode(send("POST", "/sdr/lease", token, gson.toJson(payload)))
    }

    /**
     * 释放本机持有的 SDR 授权；非持有者会被权威端拒绝（403）。
     * 服务端租约已过期/已释放时返回 409/no_lease，等价于释放成功。
     */
    fun sdrRelease(token: String): JsonObject {
        val response = send("POST", "/sdr/release", token, null)
        return try {
            decode(response)
        } catch (e: DeviceGatewayException) {
            if (e.status == 409 && e.errorCode == "no_lease") {
                JsonObject().apply {
                    addProperty("ok", true)
                    addProperty("released", false)
                    addProperty("reason", e.message)
                }
            } else {
                throw e
            }
        }
    }

    /**
     * v2 申请/续租 SDR 独占授权。只有 headset 角色可用。
     * [renewLeaseId] 为 null 时省略 renew_lease_id，明确表示新申请；续租必须带原 ID。
     */
    fun sdrLeaseV2(
        token: String,
        role: String,
        purpose: String? = null,
        renewLeaseId: String? = null,
    ): JsonObject {
        if (role != "headset") {
            throw DeviceGatewayException("角色 $role 不能直连 SDR；只有 headset 可申请授权")
        }
        if (renewLeaseId != null && renewLeaseId.isBlank()) {
            throw DeviceGatewayException("续租租约标识 renew_lease_id 不能为空")
        }
        val payload = JsonObject().apply {
            if (!purpose.isNullOrBlank()) addProperty("purpose", purpose.trim())
            if (renewLeaseId != null) addProperty("renew_lease_id", renewLeaseId)
        }
        return decode(send("POST", "/sdr/lease/v2", token, gson.toJson(payload)))
    }

    /**
     * v2 按确切 [leaseId] 释放授权，绝不退化为只凭设备身份释放。
     * 409/no_lease 表示该 ID 已不存在，等价于释放成功；其它错误原样抛出。
     */
    fun sdrReleaseV2(token: String, leaseId: String): JsonObject {
        if (leaseId.isBlank()) {
            throw DeviceGatewayException("释放租约标识 lease_id 不能为空")
        }
        val payload = JsonObject().apply {
            addProperty("lease_id", leaseId)
        }
        val response = send("POST", "/sdr/release/v2", token, gson.toJson(payload))
        return try {
            decode(response)
        } catch (e: DeviceGatewayException) {
            if (e.status == 409 && e.errorCode == "no_lease") {
                JsonObject().apply {
                    addProperty("schema", "mbdsdr.sdr-lease/2")
                    addProperty("ok", true)
                    addProperty("released", false)
                    addProperty("lease_id", leaseId)
                    addProperty("reason", e.message)
                }
            } else {
                throw e
            }
        }
    }

    /** lens+eyepiece 的融合位姿（`mbdsdr.pose-fusion/1`）。 */
    fun fusedPose(token: String): JsonObject =
        decode(send("GET", "/fuse", token, null))

    /**
     * 头显长轮询下行展示命令（`mbdsdr.command-wait/1`）。
     *
     * 与 `/status` 是两条独立通道：这里只取 agent 推送的展示原语，
     * 不刷新桌面状态快照。`waitMs=0` 立即返回，便于测试与首屏。
     */
    fun nextCommands(token: String, waitMs: Int = 500, limit: Int = 16): JsonObject =
        decode(send(
            "GET",
            "/commands/next?wait_ms=${waitMs.coerceIn(0, 10_000)}" +
                "&limit=${limit.coerceIn(1, 32)}",
            token,
            null,
        ))

    /** 回执一条展示命令；`failed` 必须带原因，否则本地即拒。 */
    fun ackCommand(
        token: String,
        cmdId: String,
        status: String,
        reason: String = "",
    ): JsonObject {
        if (status !in setOf("applied", "failed", "expired")) {
            throw DeviceGatewayException("回执状态必须是 applied/failed/expired")
        }
        if (status == "failed" && reason.isBlank()) {
            throw DeviceGatewayException("status=failed 必须带原因")
        }
        val payload = JsonObject().apply {
            addProperty("cmd_id", cmdId)
            addProperty("status", status)
            if (reason.isNotBlank()) addProperty("reason", reason)
        }
        return decode(send("POST", "/commands/ack", token, gson.toJson(payload)))
    }

    /** 上报一条 `sky-pose/1`；只读角色在本地即拒绝，一个字节都不发。 */
    fun postPose(
        token: String,
        deviceId: String,
        role: String,
        tUtcSeconds: Double,
        azDeg: Double,
        altDeg: Double,
        accuracyDeg: Double,
        rollDeg: Double = 0.0,
        fovDeg: Double? = null,
    ): JsonObject {
        if (role !in POSE_ROLES) {
            throw DeviceGatewayException("角色 $role 只读，不能上报位姿")
        }
        val payload = JsonObject().apply {
            addProperty("schema", "sky-pose/1")
            addProperty("source", deviceId)
            addProperty("role", role)
            addProperty("t_utc", tUtcSeconds)
            addProperty("az_deg", azDeg)
            addProperty("alt_deg", altDeg)
            addProperty("accuracy_deg", accuracyDeg)
            addProperty("roll_deg", rollDeg)
            if (fovDeg != null) addProperty("fov_deg", fovDeg)
        }
        return decode(send("POST", "/pose", token, gson.toJson(payload)))
    }

    private fun send(
        method: String,
        path: String,
        token: String?,
        body: String?,
    ): GatewayResponse {
        val headers = mutableMapOf("Content-Type" to "application/json")
        if (!token.isNullOrEmpty()) headers["Authorization"] = "Bearer $token"
        return try {
            transport.send("$baseUrl$path", method, headers, body)
        } catch (e: DeviceGatewayException) {
            throw e
        } catch (e: Exception) {
            throw DeviceGatewayException("连不上桌面网关 $baseUrl：${e.message}")
        }
    }

    private fun decode(response: GatewayResponse): JsonObject {
        val element = try {
            JsonParser.parseString(response.body)
        } catch (e: Exception) {
            null
        }
        val obj = if (element != null && element.isJsonObject) element.asJsonObject else null
        if (response.status in 200..299) {
            return obj ?: throw DeviceGatewayException(
                "网关返回不是 JSON 对象", response.status)
        }
        val reason = obj?.let { o ->
            listOfNotNull("reason", "error")
                .mapNotNull { key -> o.get(key)?.takeIf { it.isJsonPrimitive }?.asString }
                .firstOrNull()
        } ?: response.body
        val errorCode = obj?.get("error")
            ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }
            ?.asString
            ?.takeIf { it.isNotBlank() }
        throw DeviceGatewayException(
            reason.ifBlank { "HTTP ${response.status}" }, response.status, errorCode)
    }
}

/** 默认传输：java.net.HttpURLConnection，超时 6 s，读完即断开。 */
class HttpGatewayTransport(
    private val connectTimeoutMs: Int = 6000,
    private val readTimeoutMs: Int = 6000,
) : GatewayTransport {
    override fun send(
        url: String,
        method: String,
        headers: Map<String, String>,
        body: String?,
    ): GatewayResponse {
        val connection = URL(url).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = method
            connection.connectTimeout = connectTimeoutMs
            connection.readTimeout = readTimeoutMs
            headers.forEach { (key, value) -> connection.setRequestProperty(key, value) }
            if (body != null) {
                connection.doOutput = true
                connection.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
            }
            val status = connection.responseCode
            val stream = if (status in 200..299) connection.inputStream else connection.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            return GatewayResponse(status, text)
        } catch (e: IOException) {
            throw DeviceGatewayException("连不上桌面网关 $url：${e.message}")
        } finally {
            connection.disconnect()
        }
    }
}
