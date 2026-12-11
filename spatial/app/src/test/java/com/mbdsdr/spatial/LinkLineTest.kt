package com.mbdsdr.spatial

import com.mbdsdr.spatial.poetics.LinkLine
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 链路文案：SDR/GNSS 常驻可见，读不到时说明原因，不装作正常。 */
class LinkLineTest {

    @Test
    fun unpairedSaysGnssIsUnreadable() {
        val text = LinkLine.text(
            paired = false,
            hardwareText = "SDR 空闲 · GNSS 已定位 9 星",
            status = "未配对",
            stale = false,
        )
        assertEquals("链路：未配对桌面网关 · GNSS 状态不可读", text)
        assertTrue("未配对时不能把旧硬件段当现状", !text.contains("9 星"))
    }

    @Test
    fun pairedWithoutSnapshotSaysWaitingAndKeepsAuthorityStatus() {
        assertEquals(
            "链路：等待桌面 /status（正在重连）",
            LinkLine.text(true, null, "正在重连", false),
        )
        assertEquals(
            "链路：等待桌面 /status",
            LinkLine.text(true, "  ", "  ", false),
        )
    }

    @Test
    fun pairedWithHardwareRelaysItVerbatimAndMarksStale() {
        assertEquals(
            "链路：SDR 空闲 · GNSS 已定位 9 星",
            LinkLine.text(true, "SDR 空闲 · GNSS 已定位 9 星", "状态已更新", false),
        )
        assertEquals(
            "链路：SDR 空闲 · GNSS 未定位（原因 antenna） · 租约 空闲（上次结果）",
            LinkLine.text(
                true,
                "SDR 空闲 · GNSS 未定位（原因 antenna） · 租约 空闲",
                "状态已更新",
                true,
            ),
        )
    }

    @Test
    fun passLinkOnlyExistsWithBothNameAndFrequency() {
        assertEquals(
            "SDR：ISS 下行 145.8000 MHz",
            LinkLine.passLink("ISS", 145_800_000.0, false),
        )
        assertEquals(
            "SDR：ISS 下行 145.8000 MHz（上次结果）",
            LinkLine.passLink("ISS", 145_800_000.0, true),
        )
        assertNull("没有过境就不写频点", LinkLine.passLink(null, 145_800_000.0, false))
        assertNull("没有频点就不猜", LinkLine.passLink("ISS", null, false))
        assertNull("非法频点不写", LinkLine.passLink("ISS", 0.0, false))
        assertNull(LinkLine.passLink("  ", 145_800_000.0, false))
        assertNull(LinkLine.passLink("ISS", Double.NaN, false))
    }
}
