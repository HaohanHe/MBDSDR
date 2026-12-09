package com.mbdsdr.spatial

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
        assertTrue(LinkModeHint.forMode("usb")?.action.orEmpty().contains("载波偏移"))
    }

    @Test
    fun lrptIsHonestAboutMissingDemod() {
        val lrpt = LinkModeHint.forMode("lrpt")
        assertEquals("Meteor LRPT", lrpt?.title)
        assertTrue(lrpt?.action.orEmpty().contains("暂无 LRPT 解调"))
    }

    @Test
    fun unknownModeStaysUnknown() {
        val unknown = LinkModeHint.forMode("DVB-S2")
        assertEquals("未知链路：dvb-s2", unknown?.title)
        assertTrue(unknown?.action.orEmpty().contains("不按默认解调猜"))
    }
}
