package com.mbdsdr.spatial

import com.google.gson.JsonParser
import com.mbdsdr.spatial.net.GatewayResponse
import com.mbdsdr.spatial.net.GatewayTransport
import com.mbdsdr.spatial.net.HeadsetPointingClient
import com.mbdsdr.spatial.pointing.Hand
import com.mbdsdr.spatial.pointing.SharedSkyMarker
import com.mbdsdr.spatial.pointing.TargetKind
import com.mbdsdr.spatial.pointing.TransportResult
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class HeadsetPointingTest {
    private val marker = SharedSkyMarker(
        id = "m-1-star:Vega",
        targetName = "Vega",
        displayName = "织女星",
        kind = TargetKind.STAR,
        azDeg = 123.5,
        altDeg = 42.0,
        raDeg = 279.2,
        decDeg = 38.8,
        mag = 0.03,
        capturedAtUnix = 1_760_000_000L,
        siteLatDeg = 40.0,
        siteLonDeg = 116.4,
        sourceHand = Hand.RIGHT,
        note = "pointing",
    )

    private class FakeTransport(
        private val response: () -> GatewayResponse,
    ) : GatewayTransport {
        var url: String? = null
        var method: String? = null
        var headers: Map<String, String> = emptyMap()
        var body: String? = null

        override fun send(
            url: String,
            method: String,
            headers: Map<String, String>,
            body: String?,
        ): GatewayResponse {
            this.url = url
            this.method = method
            this.headers = headers
            this.body = body
            return response()
        }
    }

    @Test
    fun publishPostsMarkerWithBearerAndSchema() {
        val transport = FakeTransport { GatewayResponse(200, "{\"ok\":true}") }
        val client = HeadsetPointingClient("192.168.1.9", 8771, "device-token", transport)

        assertEquals(TransportResult.Delivered, client.publish(marker))
        assertEquals("http://192.168.1.9:8771/pointing", transport.url)
        assertEquals("POST", transport.method)
        assertEquals("Bearer device-token", transport.headers["Authorization"])

        val json = JsonParser.parseString(transport.body).asJsonObject
        assertEquals(HeadsetPointingClient.SCHEMA, json.get("schema").asString)
        assertEquals("m-1-star:Vega", json.get("marker_id").asString)
        assertEquals("STAR", json.get("kind").asString)
        assertEquals("RIGHT", json.get("source_hand").asString)
        assertEquals(123.5, json.get("az_deg").asDouble, 1e-9)
        assertEquals(42.0, json.get("alt_deg").asDouble, 1e-9)
        assertEquals(1_760_000_000L, json.get("captured_at_unix").asLong)
    }

    @Test
    fun rejectedAndUnreachableAreReportedWithoutPretendingDelivered() {
        val rejected = FakeTransport {
            GatewayResponse(400, "{\"error\":\"bad_pointing\",\"reason\":\"alt_deg 必须在 [0, 90]\"}")
        }
        val failed = HeadsetPointingClient("192.168.1.9", 8771, "t", rejected)
            .publish(marker)
        assertTrue(failed is TransportResult.Failed)
        assertTrue((failed as TransportResult.Failed).reason.contains("alt_deg"))

        val broken = FakeTransport { throw IllegalStateException("connection refused") }
        val unreachable = HeadsetPointingClient("192.168.1.9", 8771, "t", broken)
            .publish(marker)
        assertTrue(unreachable is TransportResult.Failed)
        assertTrue((unreachable as TransportResult.Failed).reason.contains("connection refused"))
    }
}
