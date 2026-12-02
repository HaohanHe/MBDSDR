package com.mbdsdr.spatial

import com.mbdsdr.spatial.dsp.WfmDemodulator
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.sqrt

/** 单声道 WFM：两级抽取、鉴频、去加重、削顶，全部用合成 IQ8。 */
class WfmDemodulatorTest {

    /** 生成调频 IQ8（载波居中）：瞬时频偏 = deviation·sin(2π·tone·t)。 */
    private fun fmIq(
        sampleRate: Int,
        seconds: Double,
        toneHz: Double,
        deviationHz: Double,
        amplitude: Double = 100.0,
    ): ByteArray {
        val n = (sampleRate * seconds).roundToInt()
        val bytes = ByteArray(n * 2)
        var phase = 0.0
        for (k in 0 until n) {
            val t = k.toDouble() / sampleRate
            phase += 2.0 * PI * deviationHz * sin(2.0 * PI * toneHz * t) / sampleRate
            val i = (127.5 + amplitude * cos(phase)).roundToInt().coerceIn(0, 255)
            val q = (127.5 + amplitude * sin(phase)).roundToInt().coerceIn(0, 255)
            bytes[k * 2] = i.toByte()
            bytes[k * 2 + 1] = q.toByte()
        }
        return bytes
    }

    private fun capacity(bytes: Int, decimation: Int): Int = bytes / 2 / decimation + 1

    @Test
    fun decimatesThroughTwoHundredFortyKilohertz() {
        val wide = WfmDemodulator(2_400_000, 48_000)
        assertEquals(50, wide.decimation)
        assertEquals(48_000, wide.audioRateHz)

        val test = WfmDemodulator(240_000, 48_000)
        assertEquals(5, test.decimation)
        assertEquals(48_000, test.audioRateHz)

        val oneTwo = WfmDemodulator(1_200_000, 48_000)
        assertEquals(25, oneTwo.decimation)
        assertEquals(48_000, oneTwo.audioRateHz)
    }

    @Test
    fun demodulatesOneKilohertzBroadcastTone() {
        val rate = 1_200_000
        val iq = fmIq(rate, seconds = 0.1, toneHz = 1_000.0, deviationHz = 30_000.0)
        val demod = WfmDemodulator(rate, 48_000)
        val out = ShortArray(capacity(iq.size, demod.decimation))
        val n = demod.processIq8(iq, 0, iq.size, out)

        assertEquals(4_799, n)
        var crossings = 0
        for (i in 1 until n) {
            if (out[i - 1] < 0 && out[i] >= 0) crossings++
        }
        assertEquals(1_000.0, crossings / (n.toDouble() / demod.audioRateHz), 20.0)

        var sum = 0.0
        for (i in 0 until n) sum += out[i].toDouble() * out[i]
        val rms = sqrt(sum / n)
        assertTrue("RMS 应接近 30 kHz 频偏的幅度，实际 $rms", rms in 6_000.0..12_000.0)
    }

    @Test
    fun constantCarrierIsSilent() {
        val demod = WfmDemodulator(1_200_000, 48_000)
        val iq = ByteArray(50_000) { 127 }
        val out = ShortArray(capacity(iq.size, demod.decimation)) { 1 }
        val n = demod.processIq8(iq, 0, iq.size, out)
        assertTrue(n > 0)
        for (i in 0 until n) {
            assertTrue("无调制应为静音，index $i = ${out[i]}",
                kotlin.math.abs(out[i].toInt()) <= 1)
        }
    }

    @Test
    fun excessiveDeviationClipsInsteadOfWrapping() {
        val rate = 1_200_000
        val iq = fmIq(rate, seconds = 0.05, toneHz = 1_000.0, deviationHz = 100_000.0)
        val demod = WfmDemodulator(rate, 48_000)
        val out = ShortArray(capacity(iq.size, demod.decimation))
        val n = demod.processIq8(iq, 0, iq.size, out)
        var peak = 0
        for (i in 0 until n) {
            if (out[i].toInt() > peak) peak = out[i].toInt()
        }
        assertTrue("应削顶到接近 32767，实际 $peak", peak >= 31_000)
    }

    @Test
    fun bufferTooSmallIsRejectedLoudly() {
        val demod = WfmDemodulator(1_200_000, 48_000)
        try {
            demod.processIq8(ByteArray(2_000), 0, 2_000, ShortArray(1))
            fail("输出缓冲过小应抛 IllegalArgumentException")
        } catch (expected: IllegalArgumentException) {
            assertTrue(expected.message?.contains("音频输出缓冲太小") == true)
        }
    }

    @Test
    fun oddTrailingByteIsIgnored() {
        val demod = WfmDemodulator(1_200_000, 48_000)
        assertEquals(0, demod.processIq8(byteArrayOf(1, 2, 3), 0, 3, ShortArray(2)))
    }
}
