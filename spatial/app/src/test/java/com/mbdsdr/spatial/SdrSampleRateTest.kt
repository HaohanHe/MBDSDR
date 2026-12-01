package com.mbdsdr.spatial

import com.mbdsdr.spatial.net.RtlTcpProtocol
import com.mbdsdr.spatial.sdr.SdrSampleRates
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/** 采样率档位表：默认不变、250 kS/s 可选、每档都能编成 rtl_tcp 0x02。 */
class SdrSampleRateTest {

    @Test
    fun defaultStaysAt2Point4Megasamples() {
        assertEquals(2_400_000, SdrSampleRates.DEFAULT_HZ)
        assertEquals(2_400_000, SdrSampleRates.default.hz)
        assertEquals("2.4 MS/s", SdrSampleRates.default.label)
        // 新档位只是加进列表，默认值仍是 2.4 MS/s。
        assertTrue(SdrSampleRates.all.any { it.hz == 2_400_000 })
    }

    @Test
    fun lowTier250kIsSelectableAndLabeled() {
        val option = SdrSampleRates.find(250_000)
        assertNotNull("250 kS/s 必须在可选档位里", option)
        assertEquals("250 kS/s", option!!.label)
        assertTrue("档位应按从小到大排列",
            SdrSampleRates.all.zipWithNext().all { (a, b) -> a.hz < b.hz })
    }

    @Test
    fun everyTierPassesLocalValidationAndEncodes() {
        for (option in SdrSampleRates.all) {
            assertNull("${option.hz} 应为合法档", SdrSampleRates.validate(option.hz))
            val command = RtlTcpProtocol.setSampleRate(option.hz)
            assertEquals(5, command.size)
            assertEquals(0x02.toByte(), command[0])
        }
    }

    @Test
    fun outOfRangeTierIsRejectedWithReason() {
        val reason = SdrSampleRates.validate(200_000)
        assertNotNull("低于 225001 Hz 应给出可见失败原因", reason)
        assertTrue(reason!!.contains("225001"))
        assertThrows(IllegalArgumentException::class.java) {
            RtlTcpProtocol.setSampleRate(200_000)
        }
    }

    @Test
    fun unknownRateFallsBackWithoutSnappingToTier() {
        // 300 kS/s 不在档位表里：显示按原值，不能悄悄当成 250 kS/s。
        assertEquals("300.0 kS/s", SdrSampleRates.label(300_000))
    }
}
