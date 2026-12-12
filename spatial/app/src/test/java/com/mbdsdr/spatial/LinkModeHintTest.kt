package com.mbdsdr.spatial

import com.mbdsdr.spatial.dsp.DemodMode
import com.mbdsdr.spatial.sdr.LinkModeHint
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LinkModeHintTest {

    @Test
    fun emptyOrBlankModeIsUnknownNotGuessed() {
        assertNull(LinkModeHint.forMode(null))
        assertNull(LinkModeHint.forMode(""))
        assertNull(LinkModeHint.forMode("   "))
    }

    @Test
    fun sstvAndAptPointAtTheirDecoders() {
        val sstv = LinkModeHint.forMode("sstv")
        assertEquals("SSTV 图像", sstv?.title)
        assertTrue(sstv?.action.orEmpty().contains("SSTV 解码"))

        val apt = LinkModeHint.forMode("apt")
        assertEquals("NOAA APT 云图", apt?.title)
        assertTrue(apt?.action.orEmpty().contains("APT 解码"))
    }

    @Test
    fun voiceModesNameTheDemodTheyNeed() {
        assertEquals("NFM 语音/数据", LinkModeHint.forMode("nfm")?.title)
        assertEquals("WFM 广播", LinkModeHint.forMode("wfm")?.title)
        assertEquals("AM", LinkModeHint.forMode("am")?.title)
        // 头显只有 NFM/AM/WFM：SSB 链路必须说清「本机没有 SSB」，不能承诺做不到的事。
        val usb = LinkModeHint.forMode("usb")?.action.orEmpty()
        assertTrue(usb, usb.contains("没有 SSB 解调"))
        assertTrue(usb, usb.contains("桌面解码"))
        assertTrue(usb, !usb.contains("用 USB 收听"))
        val lsb = LinkModeHint.forMode("lsb")?.action.orEmpty()
        assertTrue(lsb, lsb.contains("没有 SSB 解调"))
    }

    @Test
    fun recommendedDemodOnlyWhenTheHeadsetReallySupportsIt() {
        assertEquals(DemodMode.NFM, LinkModeHint.forMode("nfm")?.recommended)
        assertEquals(DemodMode.NFM, LinkModeHint.forMode("apt")?.recommended)
        assertEquals(DemodMode.WFM, LinkModeHint.forMode("wfm")?.recommended)
        assertEquals(DemodMode.AM, LinkModeHint.forMode("am")?.recommended)
        // 不猜：目录只写 SSTV、没写调制；LRPT/SSB/未知本机都没有对应解调。
        assertNull(LinkModeHint.forMode("sstv")?.recommended)
        assertNull(LinkModeHint.forMode("lrpt")?.recommended)
        assertNull(LinkModeHint.forMode("usb")?.recommended)
        assertNull(LinkModeHint.forMode("lsb")?.recommended)
        assertNull(LinkModeHint.forMode("dvb-s2")?.recommended)
    }

    @Test
    fun lrptIsHonestAboutMissingDemod() {
        val lrpt = LinkModeHint.forMode("lrpt")
        assertEquals("Meteor LRPT", lrpt?.title)
        assertTrue(lrpt?.action.orEmpty().contains("暂无 LRPT 解调"))
    }

    @Test
    fun catalogModesAreAllMappedNotReportedAsUnknown() {
        // 目录（sat_links.json）里真实存在的下行模式必须逐条有话说：
        // 把它们说成「未知链路/请核对卫星目录」，等于把自家目录判成脏数据。
        val fm = LinkModeHint.forMode("fm")
        assertTrue(fm?.title.orEmpty(), fm?.title.orEmpty().contains("FM"))
        assertTrue(fm?.action.orEmpty().contains("NFM"))
        assertEquals(DemodMode.NFM, fm?.recommended)

        val packet = LinkModeHint.forMode("packet")
        assertTrue(packet?.action.orEmpty().contains("没有分组解码"))
        // 调制是已知的 FM AFSK：预选 NFM 让用户至少听到正确解调的数据音，
        // 但文案必须说清解不出包。
        assertEquals(DemodMode.NFM, packet?.recommended)

        // 本机没有对应解调的三条：不给预设，但也不许沉默。
        for (mode in listOf("bpsk", "cw", "raw")) {
            val hint = LinkModeHint.forMode(mode)
            assertNull("$mode 不该预选解调", hint?.recommended)
            assertTrue("$mode 缺说明", hint?.action.orEmpty().isNotEmpty())
            assertTrue(
                "$mode 不该被报成未知链路",
                !hint?.title.orEmpty().startsWith("未知链路"),
            )
        }
    }

    @Test
    fun unknownModeStaysUnknown() {
        val unknown = LinkModeHint.forMode("DVB-S2")
        assertEquals("未知链路：dvb-s2", unknown?.title)
        assertTrue(unknown?.action.orEmpty().contains("不按默认解调猜"))
    }
}
