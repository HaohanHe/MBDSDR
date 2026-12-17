package com.mbdsdr.spatial.net

import com.google.gson.JsonParser
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.SocketTimeoutException

/** 局域网里发现的一台 MBDSDR 桌面网关（UDP 发现应答）。 */
data class DiscoveredGateway(
    val host: String,
    val port: Int,
    val name: String,
)

/**
 * 头显侧局域网发现（与手机 `lan_discovery.dart`、桌面 `mbdsdr_ai/lan_discovery.py`
 * 同一线协议）：广播 `MBDSDR_DISCOVER_V1` 到 UDP 8772，等 JSON 应答
 * `{"service":"mbdsdr-gateway","version":1,"name":...,"http_port":...,"pair_path":"/pair"}`。
 *
 * 应答里不含配对码/token——发现只负责自动填地址与端口，配对码仍由用户从桌面读入。
 */
object LanGatewayDiscovery {
    const val DISCOVERY_PORT = 8772
    const val SERVICE_NAME = "mbdsdr-gateway"
    const val PROBE_TEXT = "MBDSDR_DISCOVER_V1"
    const val DEFAULT_TIMEOUT_MS = 2200

    /** 解析一条应答；不是本服务或缺 `http_port` 时返回 null，由调用方继续等。 */
    fun parseReply(text: String, fromHost: String): DiscoveredGateway? {
        val obj = try {
            JsonParser.parseString(text).asJsonObject
        } catch (e: Exception) {
            return null
        }
        val service = try {
            obj.get("service")?.asString
        } catch (e: Exception) {
            null
        }
        if (service != SERVICE_NAME) return null
        val port = try {
            obj.get("http_port")?.asInt
        } catch (e: Exception) {
            null
        } ?: return null
        if (port !in 1..65535) return null
        val name = try {
            obj.get("name")?.asString
        } catch (e: Exception) {
            null
        }
        return DiscoveredGateway(
            host = fromHost,
            port = port,
            name = if (name.isNullOrBlank()) fromHost else name,
        )
    }

    /**
     * 广播探测并等第一条合法应答；返回 null 表示超时/网络不可用。
     * [targets] 默认只广播 255.255.255.255；测试可传 127.0.0.1 指向本地应答器。
     */
    fun discover(
        timeoutMs: Int = DEFAULT_TIMEOUT_MS,
        port: Int = DISCOVERY_PORT,
        targets: List<String> = listOf("255.255.255.255"),
    ): DiscoveredGateway? {
        if (timeoutMs <= 0 || port !in 1..65535) return null
        return try {
            DatagramSocket().use { socket ->
                runCatching { socket.broadcast = true }
                socket.soTimeout = timeoutMs
                val probe = PROBE_TEXT.toByteArray(Charsets.UTF_8)
                val sent = targets.mapNotNull { target ->
                    runCatching {
                        val addr = InetAddress.getByName(target)
                        socket.send(DatagramPacket(probe, probe.size, addr, port))
                        true
                    }.getOrDefault(false)
                }
                if (sent.none { it }) return null
                val deadline = System.currentTimeMillis() + timeoutMs
                val buf = ByteArray(2048)
                while (true) {
                    val remaining = (deadline - System.currentTimeMillis()).toInt()
                    if (remaining <= 0) return null
                    socket.soTimeout = remaining
                    val packet = DatagramPacket(buf, buf.size)
                    try {
                        socket.receive(packet)
                    } catch (e: SocketTimeoutException) {
                        return null
                    } catch (e: Exception) {
                        return null
                    }
                    val text = String(packet.data, 0, packet.length, Charsets.UTF_8)
                    val host = packet.address?.hostAddress ?: continue
                    val found = parseReply(text, host)
                    if (found != null) return found
                }
                @Suppress("UNREACHABLE_CODE")
                null
            }
        } catch (e: Exception) {
            null
        }
    }
}
