package com.mbdsdr.spatial

import com.mbdsdr.spatial.sdr.usb.Rtl2832uDevice
import com.mbdsdr.spatial.sdr.usb.UsbSdrTransport
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class Rtl2832uDeviceTest {
    private data class ControlWrite(
        val requestType: Int,
        val request: Int,
        val value: Int,
        val index: Int,
        val data: List<Int>,
    )

    private data class ControlRead(
        val requestType: Int,
        val request: Int,
        val value: Int,
        val index: Int,
        val length: Int,
    )

    private class FakeTransport : UsbSdrTransport {
        val writes = ArrayList<ControlWrite>()
        val reads = ArrayList<ControlRead>()
        val readQueue = ArrayDeque<ByteArray>()
        var writeOk = true

        override fun controlWrite(
            requestType: Int,
            request: Int,
            value: Int,
            index: Int,
            data: ByteArray,
            timeoutMs: Int,
        ): Boolean {
            writes.add(
                ControlWrite(requestType, request, value, index, data.map { it.toInt() and 0xff }),
            )
            return writeOk
        }

        override fun controlRead(
            requestType: Int,
            request: Int,
            value: Int,
            index: Int,
            length: Int,
            timeoutMs: Int,
        ): ByteArray? {
            reads.add(ControlRead(requestType, request, value, index, length))
            return if (readQueue.isEmpty()) ByteArray(length) else readQueue.removeFirst()
        }

        override fun bulkRead(buffer: ByteArray, offset: Int, length: Int, timeoutMs: Int): Int = 0
    }

    @Test
    fun writeRegFramesVendorControlTransferWithBlockIndex() {
        val t = FakeTransport()
        val dev = Rtl2832uDevice(t)
        assertTrue(dev.writeReg(Rtl2832uDevice.BLOCK_SYSB, 0x3001, 0x40, 1))
        assertEquals(0x40, t.writes[0].requestType)
        assertEquals(0, t.writes[0].request)
        assertEquals(0x3001, t.writes[0].value)
        assertEquals((2 shl 8) or 0x10, t.writes[0].index)
        assertEquals(listOf(0x40), t.writes[0].data)

        assertTrue(dev.writeReg(Rtl2832uDevice.BLOCK_USBB, 0x2148, 0x1002, 2))
        assertEquals(listOf(0x10, 0x02), t.writes[1].data)
        assertEquals((1 shl 8) or 0x10, t.writes[1].index)
    }

    @Test
    fun readRegFramesInRequestAndDecodesLittleEndian() {
        val t = FakeTransport()
        val dev = Rtl2832uDevice(t)
        t.readQueue.add(byteArrayOf(0x34, 0x12))
        assertEquals(0x1234, dev.readReg(Rtl2832uDevice.BLOCK_SYSB, 0x3001, 2))
        assertEquals(0xC0, t.reads[0].requestType)
        assertEquals(0x3001, t.reads[0].value)
        assertEquals(2 shl 8, t.reads[0].index)
        assertEquals(2, t.reads[0].length)
    }

    @Test
    fun demodWriteUsesPageIndexAndFollowsWithDummyRead() {
        val t = FakeTransport()
        val dev = Rtl2832uDevice(t)
        assertTrue(dev.demodWrite(1, 0x01, 0x14, 1))
        val w = t.writes[0]
        assertEquals(0x11, w.index)
        assertEquals((0x01 shl 8) or 0x20, w.value)
        assertEquals(listOf(0x14), w.data)
        // 写后跟一次页 0x0a / 地址 0x01 的 1 字节读
        assertEquals(0x0a, t.reads[0].index)
        assertEquals((0x01 shl 8) or 0x20, t.reads[0].value)
        assertEquals(1, t.reads[0].length)
    }

    @Test
    fun i2cRepeaterAndTunerRegisterAccessGoThroughIicb() {
        val t = FakeTransport()
        val dev = Rtl2832uDevice(t)
        assertTrue(dev.setI2cRepeater(true))
        assertEquals(0x18, t.writes[0].data[0])
        assertTrue(dev.i2cWriteReg(0xC6, 0x13, 0x55))
        val w = t.writes[1]
        assertEquals((6 shl 8) or 0x10, w.index)
        assertEquals(0xC6, w.value)
        assertEquals(listOf(0x13, 0x55), w.data)
    }

    @Test
    fun defaultFirPacksInt8Int12PairsAndWritesTwentyRegisters() {
        val packed = Rtl2832uDevice.packFir(Rtl2832uDevice.DEFAULT_FIR)
        assertEquals(20, packed.size)
        assertEquals(0xCA, packed[0].toInt() and 0xff)
        assertEquals(0x06, packed[8].toInt() and 0xff)
        assertEquals(0x50, packed[9].toInt() and 0xff)
        assertEquals(0x9C, packed[10].toInt() and 0xff)
        assertEquals(0xA5, packed[19].toInt() and 0xff)

        val t = FakeTransport()
        val dev = Rtl2832uDevice(t)
        assertTrue(dev.writeDefaultFir())
        assertEquals(20, t.writes.size)
        assertEquals((0x1c shl 8) or 0x20, t.writes[0].value)
        assertEquals(((0x1c + 19) shl 8) or 0x20, t.writes[19].value)
    }

    @Test
    fun sampleRateWritesRatioCorrectionAndSoftReset() {
        val t = FakeTransport()
        val dev = Rtl2832uDevice(t)
        assertEquals(2_048_000, dev.setSampleRate(2_048_000, ppm = 0))
        val w1 = t.writes[0]
        assertEquals((0x9f shl 8) or 0x20, w1.value)
        assertEquals(listOf(0x03, 0x84), w1.data)
        val w2 = t.writes[1]
        assertEquals((0xa1 shl 8) or 0x20, w2.value)
        assertEquals(listOf(0x00, 0x00), w2.data)
        assertEquals((0x3f shl 8) or 0x20, t.writes[2].value)
        assertEquals(listOf(0x00), t.writes[2].data)
        assertEquals((0x3e shl 8) or 0x20, t.writes[3].value)
        assertEquals((0x01 shl 8) or 0x20, t.writes[4].value)
        assertEquals(listOf(0x14), t.writes[4].data)
        assertEquals((0x01 shl 8) or 0x20, t.writes[5].value)
        assertEquals(listOf(0x10), t.writes[5].data)
    }

    @Test
    fun sampleRateRejectsDeadZoneAndBounds() {
        assertFalse(Rtl2832uDevice.isSupportedSampleRate(225_000))
        assertFalse(Rtl2832uDevice.isSupportedSampleRate(300_001))
        assertFalse(Rtl2832uDevice.isSupportedSampleRate(900_000))
        assertTrue(Rtl2832uDevice.isSupportedSampleRate(900_001))
        assertTrue(Rtl2832uDevice.isSupportedSampleRate(250_000))
        assertFalse(Rtl2832uDevice.isSupportedSampleRate(3_200_001))
        assertTrue(Rtl2832uDevice.isSupportedSampleRate(2_400_000))

        val t = FakeTransport()
        val dev = Rtl2832uDevice(t)
        assertNull(dev.setSampleRate(500_000, 0))
        assertTrue(t.writes.isEmpty())
        assertNotNull(dev.lastError)
    }

    @Test
    fun ppmCorrectionWritesExpectedBytes() {
        val t = FakeTransport()
        val dev = Rtl2832uDevice(t)
        assertTrue(dev.setSampleFreqCorrection(10))
        assertEquals(listOf(0x59), t.writes[0].data)
        assertEquals(listOf(0x3F), t.writes[1].data)

        val t2 = FakeTransport()
        val dev2 = Rtl2832uDevice(t2)
        assertTrue(dev2.setSampleFreqCorrection(-10))
        assertEquals(listOf(0xA7), t2.writes[0].data)
        assertEquals(listOf(0x00), t2.writes[1].data)
    }

    @Test
    fun probeTunerRecognizesFc0012AndConfiguresGpio6() {
        val t = FakeTransport()
        val dev = Rtl2832uDevice(t)
        // 读 #1 = 中继开启的 dummy 读；读 #2 = I2C 读芯片 ID → 0xA1
        t.readQueue.add(ByteArray(1))
        t.readQueue.add(byteArrayOf(0xA1.toByte()))
        assertEquals(Rtl2832uDevice.TUNER_FC0012, dev.probeTuner())
        // GPIO6 配成输出：GPD 清 bit6，GPOE 置 bit6
        val gpd = t.writes.first { it.value == Rtl2832uDevice.SYS_GPD }
        assertEquals(listOf(0x00), gpd.data)
        val gpoe = t.writes.first { it.value == Rtl2832uDevice.SYS_GPOE }
        assertEquals(listOf(0x40), gpoe.data)
        // 最后一步是关中继（page1 0x01 = 0x10）
        assertEquals((0x01 shl 8) or 0x20, t.writes.last().value)
        assertEquals(listOf(0x10), t.writes.last().data)
    }

    @Test
    fun probeTunerWithWrongIdStaysUnknown() {
        val t = FakeTransport()
        val dev = Rtl2832uDevice(t)
        t.readQueue.add(ByteArray(1))
        t.readQueue.add(byteArrayOf(0x00))
        assertEquals(Rtl2832uDevice.TUNER_UNKNOWN, dev.probeTuner())
        assertTrue(t.writes.none { it.value == Rtl2832uDevice.SYS_GPOE })
    }

    @Test
    fun failedRegisterWriteReportsHonestError() {
        val t = FakeTransport()
        t.writeOk = false
        val dev = Rtl2832uDevice(t)
        assertFalse(dev.writeReg(Rtl2832uDevice.BLOCK_USBB, Rtl2832uDevice.USB_SYSCTL, 0x09, 1))
        assertNotNull(dev.lastError)
    }
}
