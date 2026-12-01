package com.mbdsdr.spatial

import com.mbdsdr.spatial.net.DeviceGatewayClient
import com.mbdsdr.spatial.net.GatewayController
import com.mbdsdr.spatial.net.GatewayInputRules
import com.mbdsdr.spatial.net.GatewayResponse
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 网关三件套的可读校验：规则本身与「配对」动作必须是同一套提示，
 * 非法输入要能照着提示改，而不是只给一句「不合法」。
 */
class GatewayInputRulesTest {

    @Test
    fun blankHostExplainsWhatToFill() {
        val error = GatewayInputRules.hostError("   ")
        assertTrue(error != null)
        assertTrue(error!!.contains("桌面地址"))
        assertTrue(error.contains(GatewayInputRules.HOST_EXAMPLE))
    }

    @Test
    fun illegalPortsGiveRangeAndExample() {
        for (bad in listOf("", "abc", "0", "65536", "12.5")) {
            val error = GatewayInputRules.portError(bad)
            assertTrue("端口「$bad」应判非法", error != null)
            assertTrue(error!!.contains("1–65535"))
            assertTrue(error.contains(GatewayInputRules.PORT_EXAMPLE))
        }
        assertNull(GatewayInputRules.portError("8771"))
        assertNull(GatewayInputRules.portError(" 1 "))
        assertNull(GatewayInputRules.portError("65535"))
    }

    @Test
    fun illegalCodesExplainSixDigits() {
        for (bad in listOf("", "12345", "1234567", "12ab56")) {
            val error = GatewayInputRules.codeError(bad)
            assertTrue("配对码「$bad」应判非法", error != null)
            assertTrue(error!!.contains("6 位数字"))
            assertTrue(error.contains(GatewayInputRules.CODE_EXAMPLE))
        }
        assertNull(GatewayInputRules.codeError("123456"))
    }

    @Test
    fun firstErrorFollowsFieldOrder() {
        assertEqualsPrefix("桌面地址", GatewayInputRules.firstError("", "abc", "12345"))
        assertEqualsPrefix("端口", GatewayInputRules.firstError("192.168.1.20", "abc", "12345"))
        assertEqualsPrefix("配对码", GatewayInputRules.firstError("192.168.1.20", "8771", "12345"))
        assertNull(GatewayInputRules.firstError("192.168.1.20", "8771", "123456"))
    }

    @Test
    fun pairingInvalidPortShowsReadableHintAndDoesNotSend() {
        var sent = false
        val controller = GatewayController(
            clock = { 1_000L },
            elapsedClock = { 10_000L },
            initialHost = "127.0.0.1",
        ) { host, port ->
            DeviceGatewayClient(host, port) { _, _, _, _ ->
                sent = true
                GatewayResponse(200, "{}")
            }
        }
        controller.updatePortText("abc")
        controller.updateCode("123456")

        controller.pair()

        assertFalse("非法输入不应发起网络请求", sent)
        assertFalse(controller.state.paired)
        assertTrue(controller.state.status.contains("端口不合法"))
        assertTrue(controller.state.status.contains(GatewayInputRules.PORT_EXAMPLE))
    }

    private fun assertEqualsPrefix(expectedPrefix: String, error: String?) {
        assertTrue("应返回错误提示", error != null)
        assertTrue("提示应以「$expectedPrefix」开头，实际：$error", error!!.contains(expectedPrefix))
    }
}
