package com.mbdsdr.spatial

import com.mbdsdr.spatial.dsp.AmDemodulator
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import kotlin.math.PI
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.sqrt

/** AM 解调：包络 + 去载波、抽取、静音、削顶，全用合成 IQ8。 */
class AmDemodulatorTest {

    /** 生成调幅 IQ8：包络 = carrier·(1 + depth·sin(2π·tone·t))。 */
    private fun amIq(
        sampleRate: Int,
        seconds: Double,
        toneHz: Double,
        depth: Double,
        carrier: Double = 64.0,
    ): ByteArray {
        val n = (sampleRate * seconds).roundToInt()
        val bytes = ByteArray(n * 2)
        for (k in 0 until n) {
            val t = k.toDouble() / sampleRate
            val amplitude = carrier * (1.0 + depth * sin(2.0 * PI * toneHz * t))
            val i = (127.5 + amplitude).roundToInt().coerceIn(0, 255)
            bytes[k * 2] = i.toByte()
            bytes[k * 2 + 1] = 128.toByte()   // Q≈0：载波在中心，包络只落在 I 上
        }
        return bytes
    }

    private fun capacity(bytes: Int, decimation: Int): Int = bytes / 2 / decimation + 1

    @Test
    fun decimatesToRequestedAudioRate() {
        assertEquals(50, AmDemodulator(2_400_000, 48_000).decimation)
        assertEquals(48_000, AmDemodulator(2_400_000, 48_000).audioRateHz)
        assertEquals(43, AmDemodulator(2_048_000, 48_000).decimation)
    }

    @Test
    fun demodulatesOneKilohertzAmTone() {
        val rate = 240_000
        val iq = amIq(rate, seconds = 0.2, toneHz = 1_000.0, depth = 0.5)
        val demod = AmDemodulator(rate, 48_000)
        val out = ShortArray(capacity(iq.size, demod.decimation))
        val n = demod.processIq8(iq, 0, iq.size, out)

        assertEquals(9_599, n)
        var crossings = 0
        for (i in 1 until n) {
            if (out[i - 1] < 0 && out[i] >= 0) crossings++
        }
        assertEquals(1_000.0, crossings / (n.toDouble() / demod.audioRateHz), 20.0)

        var sum = 0.0
        for (i in 0 until n) sum += out[i].toDouble() * out[i]
        val rms = sqrt(sum / n)
        assertTrue("RMS 应在合理话音幅度，实际 $rms", rms in 8_000.0..14_000.0)
    }

    @Test
    fun unmodulatedCarrierFadesToSilenceAfterDcRemoval() {
        val rate = 240_000
        val iq = amIq(rate, seconds = 0.2, toneHz = 1_000.0, depth = 0.0)
        val demod = AmDemodulator(rate, 48_000)
        val out = ShortArray(capacity(iq.size, demod.decimation))
        val n = demod.processIq8(iq, 0, iq.size, out)
        for (i in 2_000 until n) {
            assertTrue("去载波后应接近静音，index $i = ${out[i]}", kotlin.math.abs(out[i].toInt()) < 1_000)
        }
    }

    @Test
    fun fullModulationClipsInsteadOfWrapping() {
        val rate = 240_000
        val iq = amIq(rate, seconds = 0.1, toneHz = 1_000.0, depth = 1.0)
        val demod = AmDemodulator(rate, 48_000)
        val out = ShortArray(capacity(iq.size, demod.decimation))
        val n = demod.processIq8(iq, 0, iq.size, out)
        var peak = 0
        for (i in 0 until n) {
            if (out[i].toInt() > peak) peak = out[i].toInt()
        }
        assertTrue("满调制应削顶到接近 32767，实际 $peak", peak >= 31_000)
    }

    @Test
    fun bufferTooSmallIsRejectedLoudly() {
        val demod = AmDemodulator(240_000, 48_000)
        try {
            demod.processIq8(ByteArray(2_000), 0, 2_000, ShortArray(10))
            fail("输出缓冲过小应抛 IllegalArgumentException")
        } catch (expected: IllegalArgumentException) {
            assertTrue(expected.message?.contains("音频输出缓冲太小") == true)
        }
    }

    @Test
    fun oddTrailingByteIsIgnored() {
        val demod = AmDemodulator(240_000, 48_000)
        assertEquals(0, demod.processIq8(byteArrayOf(1, 2, 3), 0, 3, ShortArray(2)))
    }
}
