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

    @Test
    fun passLinkMarksInProgressOnlyInsideTheWindow() {
        // 窗口内：同一频点此刻就能收，必须写出来。
        assertEquals(
            "SDR：ISS 下行 145.8000 MHz（正在过境）",
            LinkLine.passLink(
                "ISS", 145_800_000.0, false,
                passRiseUnix = 900L, passLosUnix = 1_300L, nowUnix = 1_000L,
            ),
        )
        assertEquals(
            "SDR：ISS 下行 145.8000 MHz（正在过境 · 上次结果）",
            LinkLine.passLink(
                "ISS", 145_800_000.0, true,
                passRiseUnix = 900L, passLosUnix = 1_300L, nowUnix = 1_000L,
            ),
        )
        // 窗口外或窗口未知：不标「正在过境」（不猜）。
        assertEquals(
            "SDR：ISS 下行 145.8000 MHz",
            LinkLine.passLink(
                "ISS", 145_800_000.0, false,
                passRiseUnix = 1_500L, passLosUnix = 1_900L, nowUnix = 1_000L,
            ),
        )
        assertEquals(
            "SDR：ISS 下行 145.8000 MHz",
            LinkLine.passLink("ISS", 145_800_000.0, false),
        )
    }

    @Test
    fun sdrSegmentShowsRunningOrNextRealPass() {
        // 在收：只报频率，细节留给 SDR 面板。
        assertEquals(
            "接收中 145.800 MHz",
            LinkLine.sdrSegment(
                running = true, centerMhzText = "145.800 MHz", passName = "ISS",
                downlinkHz = null, nowUnix = 1_000L, stale = false),
        )
        // 闲置 + 下一条过境：倒计时按 AOS（不是峰值）算，并报目录里的下行频点。
        assertEquals(
            "闲置 · 下一条过境 ISS 12 分钟后 · 145.8000 MHz",
            LinkLine.sdrSegment(
                running = false, centerMhzText = null, passName = "ISS",
                passRiseUnix = 1_000L + 12 * 60, passLosUnix = 1_000L + 18 * 60,
                downlinkHz = 145_800_000.0, nowUnix = 1_000L, stale = false),
        )
        assertEquals(
            "闲置 · 下一条过境 ISS 12 分钟后 · 145.8000 MHz（上次结果）",
            LinkLine.sdrSegment(
                running = false, centerMhzText = null, passName = "ISS",
                passRiseUnix = 1_000L + 12 * 60, passLosUnix = 1_000L + 18 * 60,
                downlinkHz = 145_800_000.0, nowUnix = 1_000L, stale = true),
        )
        // 还剩 59 s 时向上取整成 1 分钟，不写「0 分钟后」。
        assertEquals(
            "闲置 · 下一条过境 ISS 1 分钟后",
            LinkLine.sdrSegment(
                running = false, centerMhzText = null, passName = "ISS",
                passRiseUnix = 1_059L, passLosUnix = 1_500L,
                downlinkHz = null, nowUnix = 1_000L, stale = false),
        )
    }

    @Test
    fun sdrSegmentSaysInProgressWithinPassWindow() {
        // 正处过境窗口：这是「现在能收」，不是「下一条」。
        assertEquals(
            "闲置 · ISS 正在过境 · 145.8000 MHz",
            LinkLine.sdrSegment(
                running = false, centerMhzText = null, passName = "ISS",
                passRiseUnix = 900L, passLosUnix = 1_300L,
                downlinkHz = 145_800_000.0, nowUnix = 1_000L, stale = false),
        )
        assertEquals(
            "闲置 · ISS 正在过境 · 145.8000 MHz（上次结果）",
            LinkLine.sdrSegment(
                running = false, centerMhzText = null, passName = "ISS",
                passRiseUnix = 900L, passLosUnix = 1_300L,
                downlinkHz = 145_800_000.0, nowUnix = 1_000L, stale = true),
        )
    }

    @Test
    fun sdrSegmentSaysJustSetInsteadOfUpcomingAfterLos() {
        // 已落地平线：如实说刚结束，也不再报这条频点（机会已过去）。
        assertEquals(
            "闲置 · ISS 刚刚落地平线",
            LinkLine.sdrSegment(
                running = false, centerMhzText = null, passName = "ISS",
                passRiseUnix = 500L, passLosUnix = 800L,
                downlinkHz = 145_800_000.0, nowUnix = 1_000L, stale = false),
        )
        // 老回执没有 LOS：退回峰值口径，不凭空假设还在地平线上。
        assertEquals(
            "闲置 · ISS 刚刚落地平线",
            LinkLine.sdrSegment(
                running = false, centerMhzText = null, passName = "ISS",
                passRiseUnix = 500L, passPeakUnix = 800L,
                downlinkHz = null, nowUnix = 1_000L, stale = false),
        )
    }

    @Test
    fun sdrSegmentStaysIdleWithoutPassData() {
        // 没有过境数据：只写闲置，不编「即将过境」。
        assertEquals(
            "闲置",
            LinkLine.sdrSegment(
                running = false, centerMhzText = null, passName = "",
                downlinkHz = null, nowUnix = 1_000L, stale = false),
        )
        assertEquals(
            "闲置",
            LinkLine.sdrSegment(
                running = false, centerMhzText = null, passName = "ISS",
                passPeakUnix = 1_200L, downlinkHz = null,
                nowUnix = 1_000L, stale = false),
        )
    }
}
