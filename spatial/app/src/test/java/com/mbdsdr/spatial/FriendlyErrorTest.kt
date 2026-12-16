package com.mbdsdr.spatial

import com.mbdsdr.spatial.ui.FriendlyError
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class FriendlyErrorTest {
    @Test
    fun unreachableGatewayGetsHumanHeadlineAndKeepsRawDetail() {
        val raw = "连不上桌面网关 http://192.168.1.20:8765：Connection refused"
        val t = FriendlyError.translate(raw, "配对失败")
        assertTrue(t.headline.startsWith("配对失败："))
        assertTrue(t.headline.contains("连不上桌面网关"))
        assertEquals(raw, t.detail)
        assertFalse(t.headline.contains("http://"))
        assertFalse(t.headline.contains("Exception"))
    }

    @Test
    fun unknownRawIsNeverSwallowed() {
        val raw = "NullPointerException: boom"
        val t = FriendlyError.translate(raw, "打开工作台失败")
        assertEquals("打开工作台失败：操作没有成功", t.headline)
        assertEquals(raw, t.detail)
        val line = FriendlyError.line(raw, "打开工作台失败")
        assertTrue(line.contains("打开工作台失败：操作没有成功"))
        assertTrue(line.contains(raw))
        assertFalse(line.contains("javaClass"))
    }

    @Test
    fun lockedPairingExplainsWhatToDo() {
        val raw = "配对失败过多，已锁定到 2026-12-16T00:00:00Z"
        val t = FriendlyError.translate(raw, "配对失败", status = 429)
        assertTrue(t.headline.contains("锁定"))
        assertTrue(t.headline.contains("稍等"))
        assertEquals(raw, t.detail)
        // 原始 detail（含锁定截止时刻）在单行文案里仍保留，不被吞掉
        val line = FriendlyError.line(raw, "配对失败", status = 429)
        assertTrue(line.startsWith(t.headline))
        assertTrue(line.contains(raw))
    }

    @Test
    fun badCodeHeadlineDoesNotDuplicateRawReason() {
        val raw = "配对码不正确或已轮换"
        val line = FriendlyError.line(raw, "配对失败", status = 401, errorCode = "bad_code")
        assertTrue(line.contains("配对码"))
        assertTrue(line.contains("电脑端"))
        assertFalse(line.contains("（配对码不正确或已轮换）"))
    }

    @Test
    fun timeoutAndDnsAreDistinguished() {
        val slow = FriendlyError.translate("java.net.SocketTimeoutException: Read timed out", "配对失败")
        assertTrue(slow.headline.contains("超时"))
        val dns = FriendlyError.translate("java.net.UnknownHostException: mbdsdr", "配对失败")
        assertTrue(dns.headline.contains("找不到这台电脑"))
    }

    @Test
    fun sdrLeaseBusyIsExplained() {
        val busy = FriendlyError.translate("sdr leased", "SDR 授权失败", status = 409, errorCode = "sdr_leased")
        assertTrue(busy.headline.contains("SDR"))
        assertTrue(busy.headline.contains("占用") || busy.headline.contains("使用"))
        val stale = FriendlyError.translate("lease expired", "", status = 409, errorCode = "sdr_lease_stale")
        assertTrue(stale.headline.contains("租约"))
    }

    @Test
    fun nullRawFallsBackHonestly() {
        val t = FriendlyError.translate(null, "回放失败")
        assertEquals("回放失败：${FriendlyError.FALLBACK_UNKNOWN_REASON}", t.headline)
        assertEquals(FriendlyError.UNKNOWN_DETAIL, t.detail)
        assertEquals("回放失败：${FriendlyError.FALLBACK_UNKNOWN_REASON}", FriendlyError.line(null, "回放失败"))
    }

    @Test
    fun blankContextStillProducesReadableHeadline() {
        val t = FriendlyError.translate("Connection refused")
        assertEquals("连不上桌面网关；确认电脑端 MBDSDR 已启动「多设备网关」，并与本机在同一局域网", t.headline)
    }
}
