package com.mbdsdr.spatial

import com.mbdsdr.spatial.sdr.usb.Fc0012Plan
import com.mbdsdr.spatial.sdr.usb.Fc0012Tuner
import com.mbdsdr.spatial.sdr.usb.Rtl2832uDevice
import com.mbdsdr.spatial.sdr.usb.UsbSdrTransport
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class Fc0012TunerTest {
    private class RecordingTransport : UsbSdrTransport {
        val i2cWrites = ArrayList<Pair<Int, List<Int>>>()
        var nextI2cReadByte: Int = 0

        override fun controlWrite(
            requestType: Int,
            request: Int,
            value: Int,
            index: Int,
            data: ByteArray,
            timeoutMs: Int,
        ): Boolean {
            if (index == ((6 shl 8) or 0x10)) {
                i2cWrites.add(value to data.map { it.toInt() and 0xff })
            }
            return true
        }

        override fun controlRead(
            requestType: Int,
            request: Int,
            value: Int,
            index: Int,
            length: Int,
            timeoutMs: Int,
        ): ByteArray? {
            if (index == (6 shl 8)) {
                return ByteArray(length) { if (it == 0) nextI2cReadByte.toByte() else 0 }
            }
            return ByteArray(length)
        }

        override fun bulkRead(buffer: ByteArray, offset: Int, length: Int, timeoutMs: Int): Int = 0
    }

    @Test
    fun frequencyPlansMatchGoldenVectors() {
        val cases = listOf(
            24_000_000L to listOf(8, 19, 0, 0, 135, 160),
            100_000_000L to listOf(6, 27, 28, 113, 71, 170),
            145_800_000L to listOf(3, 30, 0, 0, 39, 168),
            433_920_000L to listOf(9, 29, 8, 136, 23, 170),
            700_000_000L to listOf(2, 24, 56, 227, 15, 162),
            948_500_000L to listOf(15, 31, 60, 113, 15, 170),
        )
        for ((freq, expected) in cases) {
            val plan = Fc0012Tuner.planForFrequency(freq)
            assertNotNull("freq=$freq", plan)
            assertEquals("freq=$freq", expected, plan!!.regs)
        }
        assertTrue(Fc0012Tuner.planForFrequency(145_800_000L)!!.vcoHigh)
        assertFalse(Fc0012Tuner.planForFrequency(24_000_000L)!!.vcoHigh)
        assertFalse(Fc0012Tuner.planForFrequency(700_000_000L)!!.vcoHigh)
        // 1.09GHz：无合法 PLL 组合（与 2026-11-06 真机实测 no valid PLL 一致）
        assertNull(Fc0012Tuner.planForFrequency(1_090_000_000L))
    }

    @Test
    fun initWritesTwentyOneRegistersInOrder() {
        val t = RecordingTransport()
        val dev = Rtl2832uDevice(t)
        assertTrue(Fc0012Tuner.init(dev))
        assertEquals(21, t.i2cWrites.size)
        assertTrue(t.i2cWrites.all { it.first == 0xC6 })
        assertEquals(listOf(0x01, 0x05), t.i2cWrites.first().second)
        assertEquals(listOf(0x07, 0x20), t.i2cWrites[6].second)
        assertEquals(listOf(0x0c, 0xfe), t.i2cWrites[11].second)
        assertEquals(listOf(0x15, 0x04), t.i2cWrites.last().second)
    }

    @Test
    fun gainRegisterMapsFiveBucketsAndPreservesHighBits() {
        assertEquals(0xE2, Fc0012Tuner.gainRegisterValue(0xE0, -99))
        assertEquals(0xE0, Fc0012Tuner.gainRegisterValue(0xE0, -40))
        assertEquals(0xE8, Fc0012Tuner.gainRegisterValue(0xE0, 71))
        assertEquals(0xF7, Fc0012Tuner.gainRegisterValue(0xE0, 179))
        assertEquals(0xF0, Fc0012Tuner.gainRegisterValue(0xE0, 192))
        assertEquals(0xE0, Fc0012Tuner.gainRegisterValue(0xE0, null))
        assertEquals(0xA8, Fc0012Tuner.gainRegisterValue(0xA0, 71))
    }

    @Test
    fun setGainReadsCurrentRegisterThenWritesMergedValue() {
        val t = RecordingTransport()
        t.nextI2cReadByte = 0xE0
        val dev = Rtl2832uDevice(t)
        assertTrue(Fc0012Tuner.setGain(dev, 71))
        // 先写 1 字节寄存器号（读 0x13），再读；最后写 [0x13, 0xE8]
        assertTrue(t.i2cWrites.any { it.second == listOf(0x13, 0xE8) })
    }

    @Test
    fun setFrequencyRejectsOutOfRangeBeforeAnyWrite() {
        val t = RecordingTransport()
        val dev = Rtl2832uDevice(t)
        assertFalse(Fc0012Tuner.setFrequency(dev, 1_090_000_000L))
        assertFalse(Fc0012Tuner.setFrequency(dev, 21_000_000L))
        assertTrue(t.i2cWrites.isEmpty())
    }

    @Test
    fun setFrequencyWritesSixRegsThenVcoCalibration() {
        val t = RecordingTransport()
        val dev = Rtl2832uDevice(t)
        assertTrue(Fc0012Tuner.setFrequency(dev, 433_920_000L))
        // 6 个 PLL 寄存器 + 0x0e 校准三次写（0x80, 0x00, 0x00）+ 回读前写 1 字节寄存器号；
        // vcoHigh 且回读 0 不触发切换
        assertEquals(10, t.i2cWrites.size)
        val expect = listOf(
            listOf(0x01, 9), listOf(0x02, 29), listOf(0x03, 8),
            listOf(0x04, 136), listOf(0x05, 23), listOf(0x06, 170),
            listOf(0x0e, 0x80), listOf(0x0e, 0x00), listOf(0x0e, 0x00),
            listOf(0x0e),
        )
        assertEquals(expect, t.i2cWrites.map { it.second })
    }

    @Test
    fun vcoCalibrationSwitchesSegmentWhenVoltageOutOfWindow() {
        // vcoHigh=true 且回读 0x3d（>0x3c）→ 清 reg6 bit3 并重新校准
        val tHigh = RecordingTransport()
        tHigh.nextI2cReadByte = 0x3D
        assertTrue(
            Fc0012Tuner.writeTuning(
                Rtl2832uDevice(tHigh),
                Fc0012Plan(regs = listOf(3, 30, 0, 0, 39, 168), vcoHigh = true),
            ),
        )
        assertEquals(13, tHigh.i2cWrites.size)
        assertEquals(listOf(0x0e), tHigh.i2cWrites[9].second)
        assertEquals(listOf(0x06, 160), tHigh.i2cWrites[10].second)
        assertEquals(listOf(0x0e, 0x80), tHigh.i2cWrites[11].second)

        // vcoHigh=false 且回读 0x01（<0x02）→ 置 reg6 bit3 并重新校准
        val tLow = RecordingTransport()
        tLow.nextI2cReadByte = 0x01
        assertTrue(
            Fc0012Tuner.writeTuning(
                Rtl2832uDevice(tLow),
                Fc0012Plan(regs = listOf(2, 24, 56, 227, 15, 162), vcoHigh = false),
            ),
        )
        assertEquals(13, tLow.i2cWrites.size)
        assertEquals(listOf(0x06, 170), tLow.i2cWrites[10].second)
    }
}
