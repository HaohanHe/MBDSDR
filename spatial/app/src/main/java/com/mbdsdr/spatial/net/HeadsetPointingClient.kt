package com.mbdsdr.spatial.net

import com.google.gson.Gson
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import com.mbdsdr.spatial.pointing.SharedMarkerTransport
import com.mbdsdr.spatial.pointing.SharedSkyMarker
import com.mbdsdr.spatial.pointing.TransportResult

/**
 * 头显「一指」指向结果 → 电脑端 Agent（`POST /pointing`，设备 token）。
 *
 * 只回传头显当场指到的目标与地平坐标；失败如实返回 [TransportResult.Failed]，
 * 不把「已生成本机标记」说成「已送到电脑」。传输可注入，单测完全离线。
 */
class HeadsetPointingClient(
    host: String,
    port: Int,
    private val token: String,
    private val transport: GatewayTransport = HttpGatewayTransport(),
    private val gson: Gson = Gson(),
) : SharedMarkerTransport {
    init {
        require(port in 1..65535) { "网关端口必须在 1..65535" }
        require(token.isNotBlank()) { "指向回传必须携带配对 token" }
    }

    private val baseUrl = "http://${privateIpv4Host(host)}:$port"

    override fun publish(marker: SharedSkyMarker): TransportResult = try {
        val response = transport.send(
            "$baseUrl/pointing",
            "POST",
            mapOf(
                "Content-Type" to "application/json",
                "Authorization" to "Bearer $token",
            ),
            encode(marker),
        )
        if (response.status in 200..299) TransportResult.Delivered
        else TransportResult.Failed(reasonOf(response))
    } catch (e: Exception) {
        TransportResult.Failed(e.message?.takeIf { it.isNotBlank() } ?: e.javaClass.simpleName)
    }

    fun encode(marker: SharedSkyMarker): String = JsonObject().apply {
        addProperty("schema", SCHEMA)
        addProperty("marker_id", marker.id)
        addProperty("target_name", marker.targetName)
        addProperty("display_name", marker.displayName)
        addProperty("kind", marker.kind.name)
        addProperty("az_deg", marker.azDeg)
        addProperty("alt_deg", marker.altDeg)
        marker.raDeg?.let { addProperty("ra_deg", it) }
        marker.decDeg?.let { addProperty("dec_deg", it) }
        marker.mag?.let { addProperty("mag", it) }
        addProperty("captured_at_unix", marker.capturedAtUnix)
        addProperty("site_lat_deg", marker.siteLatDeg)
        addProperty("site_lon_deg", marker.siteLonDeg)
        addProperty("source_hand", marker.sourceHand.name)
        marker.note?.let { addProperty("note", it) }
    }.let(gson::toJson)

    private fun reasonOf(response: GatewayResponse): String {
        val obj = runCatching { JsonParser.parseString(response.body) }.getOrNull()
            ?.takeIf { it.isJsonObject }?.asJsonObject
        val reason = obj?.get("reason")?.takeIf { it.isJsonPrimitive }?.asString
            ?: obj?.get("error")?.takeIf { it.isJsonPrimitive }?.asString
        return "HTTP ${response.status}" + if (reason.isNullOrBlank()) "" else "：$reason"
    }

    companion object {
        const val SCHEMA = "mbdsdr.headset-pointing/1"
    }
}
