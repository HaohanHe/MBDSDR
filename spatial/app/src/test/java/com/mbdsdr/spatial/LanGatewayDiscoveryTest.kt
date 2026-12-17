package com.mbdsdr.spatial

import com.mbdsdr.spatial.net.LanGatewayDiscovery
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

/** 局域网发现：应答解析 + 回环 UDP 端到端（与手机/桌面同协议）。 */
class LanGatewayDiscoveryTest {

    @Test
    fun parseReplyAcceptsDesktopGatewayReply() {
        val found = LanGatewayDiscovery.parseReply(
            """{"service":"mbdsdr-gateway","version":1,"name":"书房电脑","http_port":8771,"pair_path":"/pair"}""",
            "10.0.0.20",
        )
        assertNotNull(found)
        assertEquals("10.0.0.20", found!!.host)
        assertEquals(8771, found.port)
        assertEquals("书房电脑", found.name)
    }

    @Test
    fun parseReplyRejectsWrongServiceBadPortAndGarbage() {
        assertNull(LanGatewayDiscovery.parseReply(
            """{"service":"other","http_port":8771}""", "10.0.0.20"))
        assertNull(LanGatewayDiscovery.parseReply(
            """{"service":"mbdsdr-gateway","http_port":0}""", "10.0.0.20"))
        assertNull(LanGatewayDiscovery.parseReply(
            """{"service":"mbdsdr-gateway","http_port":70000}""", "10.0.0.20"))
        assertNull(LanGatewayDiscovery.parseReply("not json", "10.0.0.20"))
        assertNull(LanGatewayDiscovery.parseReply("[]", "10.0.0.20"))
    }

    @Test
    fun parseReplyFallsBackToHostWhenNameMissing() {
        val found = LanGatewayDiscovery.parseReply(
            """{"service":"mbdsdr-gateway","http_port":8771}""", "10.0.0.20")
        assertNotNull(found)
        assertEquals("10.0.0.20", found!!.name)
    }

    @Test
    fun discoverFindsResponderOnLoopback() {
        val server = DatagramSocket(0, InetAddress.getByName("127.0.0.1"))
        server.soTimeout = 2000
        var probeText = ""
        val responder = Thread {
            try {
                val buf = ByteArray(128)
                val packet = DatagramPacket(buf, buf.size)
                server.receive(packet)
                probeText = String(packet.data, 0, packet.length, Charsets.UTF_8)
                val reply = """{"service":"mbdsdr-gateway","version":1,"name":"测试桌面","http_port":8771,"pair_path":"/pair"}"""
                    .toByteArray(Charsets.UTF_8)
                server.send(DatagramPacket(reply, reply.size, packet.address, packet.port))
            } catch (_: Exception) {
            }
        }
        responder.start()
        try {
            val found = LanGatewayDiscovery.discover(
                timeoutMs = 1500,
                port = server.localPort,
                targets = listOf("127.0.0.1"),
            )
            assertNotNull(found)
            assertEquals("127.0.0.1", found!!.host)
            assertEquals(8771, found.port)
            assertEquals("测试桌面", found.name)
            assertEquals(LanGatewayDiscovery.PROBE_TEXT, probeText)
        } finally {
            server.close()
            responder.join(1000)
        }
    }

    @Test
    fun discoverReturnsNullOnTimeout() {
        val found = LanGatewayDiscovery.discover(
            timeoutMs = 150,
            port = 59999,
            targets = listOf("127.0.0.1"),
        )
        assertNull(found)
    }

    @Test
    fun discoverRejectsInvalidTimeoutOrPort() {
        assertNull(LanGatewayDiscovery.discover(timeoutMs = 0, port = 8772))
        assertNull(LanGatewayDiscovery.discover(timeoutMs = 100, port = 0))
    }
}
