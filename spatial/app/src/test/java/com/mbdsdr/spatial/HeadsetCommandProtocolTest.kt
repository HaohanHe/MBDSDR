package com.mbdsdr.spatial

import com.google.gson.JsonObject
import com.mbdsdr.spatial.net.*
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test

class HeadsetCommandProtocolTest {
    private fun command(action: String = HeadsetCommandProtocol.ACTION_POINT_TARGET) = HeadsetCommand(
        "cmd-1", action, JsonObject().apply { addProperty("target_id", "Polaris") }, 1000.0)

    @Test fun roundTripKeepsVersionAndAllFields() {
        val input = command()
        val decoded = HeadsetCommandProtocol.parse(HeadsetCommandProtocol.encode(input))
        assertEquals(input.commandId, decoded.commandId)
        assertEquals(input.action, decoded.action)
        assertEquals("Polaris", decoded.arguments.get("target_id").asString)
        assertEquals(1000.0, decoded.issuedAt, 0.0)
    }

    @Test fun rejectsWrongSchemaMissingArgumentsAndNonFiniteTime() {
        listOf(
            "{}",
            """{"schema":"mbdsdr.headset-command/2","command_id":"x","action":"x","arguments":{},"issued_at":1}""",
            """{"schema":"mbdsdr.headset-command/1","command_id":"x","action":"x","issued_at":1}""",
            """{"schema":"mbdsdr.headset-command/1","command_id":"x","action":"x","arguments":{},"issued_at":"1"}""",
        ).forEach { assertTrue(runCatching { HeadsetCommandProtocol.parse(it) }.isFailure) }
    }

    @Test fun unsupportedActionIsRejectedWithoutCallingHandler() {
        var calls = 0
        val processor = HeadsetCommandProcessor { calls++; CommandOutcome.success() }
        val outcome = processor.process(command("headset.delete_everything"))
        assertEquals(CommandStatus.REJECTED, outcome.status)
        assertEquals("unsupported_action", outcome.error?.code)
        assertEquals(0, calls)
    }

    @Test fun ackUsesObjectResultAndStringError() {
        val success = HeadsetCommandProtocol.ack("cmd-1", CommandOutcome.success())
        assertTrue(success.getAsJsonObject("result").entrySet().isEmpty())
        assertTrue(success.get("error").isJsonNull)
        val rejected = HeadsetCommandProtocol.ack("cmd-1", CommandOutcome.rejected("x".repeat(600), "no"))
        assertTrue(rejected.get("error").asJsonPrimitive.isString)
        assertTrue(rejected.getAsJsonPrimitive("error").asString.length <= 512)
    }

    @Test fun duplicateIdDoesNotExecuteTwice() {
        var calls = 0
        val processor = HeadsetCommandProcessor { calls++; CommandOutcome.success() }
        assertEquals(CommandStatus.SUCCEEDED, processor.process(command()).status)
        assertEquals(CommandStatus.SUCCEEDED, processor.process(command()).status)
        assertEquals(1, calls)
    }

    @Test fun handlerExceptionBecomesFailedAck() {
        val processor = HeadsetCommandProcessor { error("boom") }
        assertEquals(CommandStatus.FAILED, processor.process(command()).status)
    }

    @Test fun pollingAndAckSuspendOffCallingThread() = runBlocking {
        val mainThread = Thread.currentThread()
        var nextThread: Thread? = null
        var ackThread: Thread? = null
        val transport = GatewayTransport { _, _, _, _ ->
            nextThread = Thread.currentThread()
            GatewayResponse(204, "")
        }
        val client = HeadsetCommandClient("127.0.0.1", 8771, "token", "headset", transport)
        assertNull(client.nextIo("session 1"))
        assertNotSame(mainThread, nextThread)
        val ackTransport = GatewayTransport { _, _, _, _ ->
            ackThread = Thread.currentThread()
            GatewayResponse(200, """{"ok":true}""")
        }
        val ackClient = HeadsetCommandClient("127.0.0.1", 8771, "token", "headset", ackTransport)
        ackClient.ackIo("session 1", "cmd-1", CommandOutcome.success())
        assertNotSame(mainThread, ackThread)
    }

    @Test fun issuerAndHeadsetPathsUseContractAndRoleGate() {
        val calls = mutableListOf<Triple<String, String, String?>>()
        val transport = GatewayTransport { url, method, headers, body ->
            calls += Triple(method, url, body)
            GatewayResponse(200, """{"command":null}""")
        }
        val issuer = HeadsetCommandClient("127.0.0.1", 8771, "token", "issuer", transport)
        issuer.issue(command())
        assertEquals("POST", calls.last().first)
        assertTrue(calls.last().second.endsWith("/command"))
        assertTrue(calls.last().third!!.contains("mbdsdr.headset-command/1"))
        val headset = HeadsetCommandClient("127.0.0.1", 8771, "token", "headset", transport)
        assertNull(headset.next("session 1"))
        assertEquals("GET", calls.last().first)
        assertTrue(calls.last().second.endsWith("/command/next?session_id=session+1"))
        headset.ack("session 1", "cmd-1", CommandOutcome.rejected("x", "no"))
        assertEquals("POST", calls.last().first)
        assertTrue(calls.last().second.endsWith("/command/ack"))
        assertTrue(calls.last().third!!.contains("\"status\":\"failed\""))
        assertTrue(calls.last().third!!.contains("\"result\":{}"))
        assertTrue(calls.last().third!!.contains("\"error\":\"x: no\""))
        assertFalse(calls.last().third!!.contains("\"error\":{"))
        assertThrows(IllegalStateException::class.java) { issuer.next("s") }
        assertThrows(IllegalStateException::class.java) { headset.issue(command()) }
        assertThrows(IllegalArgumentException::class.java) { headset.next("x".repeat(129)) }
        assertThrows(IllegalArgumentException::class.java) { headset.ack("x".repeat(129), "cmd-1", CommandOutcome.success()) }
    }
}
