package com.mbdsdr.spatial

import com.mbdsdr.spatial.dsp.NfmDemodulator
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.sqrt

/** NFM 解调：抽取/鉴频/静音/削顶，全部用合成 IQ8，不碰音频设备。 */
class NfmDemodulatorTest {

    /** 生成单音调制的 FM IQ8：瞬时频偏 = deviation·sin(2π·tone·t)。 */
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
    fun decimatesToRequestedAudioRate() {
        val demod = NfmDemodulator(sampleRateHz = 2_400_000, requestedAudioHz = 48_000)
        assertEquals(50, demod.decimation)
        assertEquals(48_000, demod.audioRateHz)

        val other = NfmDemodulator(sampleRateHz = 2_048_000, requestedAudioHz = 48_000)
        assertEquals(43, other.decimation)
        assertEquals(47_627, other.audioRateHz)
    }

    @Test
    fun demodulatesOneKilohertzTone() {
        val rate = 240_000
        val iq = fmIq(rate, seconds = 0.2, toneHz = 1_000.0, deviationHz = 3_000.0)
        val demod = NfmDemodulator(rate, 48_000)
        val out = ShortArray(capacity(iq.size, demod.decimation))
        val n = demod.processIq8(iq, 0, iq.size, out)

        assertEquals(9_599, n)
        var crossings = 0
        for (i in 1 until n) {
            if (out[i - 1] < 0 && out[i] >= 0) crossings++
        }
        val seconds = n.toDouble() / demod.audioRateHz
        assertEquals(1_000.0, crossings / seconds, 20.0)

        var sum = 0.0
        for (i in 0 until n) sum += out[i].toDouble() * out[i]
        assertTrue("RMS 应接近 3 kHz 频偏的幅度", sqrt(sum / n) in 8_000.0..20_000.0)
    }

    @Test
    fun constantCarrierProducesSilence() {
        val demod = NfmDemodulator(240_000, 48_000)
        val iq = ByteArray(2_000) { 127 }
        val out = ShortArray(capacity(iq.size, demod.decimation)) { 1 }
        val n = demod.processIq8(iq, 0, iq.size, out)
        assertEquals(199, n)
        for (i in 0 until n) assertEquals(0, out[i].toInt())
    }

    @Test
    fun excessiveDeviationClipsInsteadOfWrapping() {
        val rate = 240_000
        val iq = fmIq(rate, seconds = 0.1, toneHz = 1_000.0, deviationHz = 40_000.0)
        val demod = NfmDemodulator(rate, 48_000)
        val out = ShortArray(capacity(iq.size, demod.decimation))
        val n = demod.processIq8(iq, 0, iq.size, out)
        var peak = 0
        for (i in 0 until n) {
            val v = out[i].toInt()
            if (v > peak) peak = v
            assertTrue("不应回绕成反号", v >= -32768)
        }
        assertTrue("应削顶到接近 32767，实际 $peak", peak >= 32_000)
    }

    @Test
    fun bufferTooSmallIsRejectedLoudly() {
        val demod = NfmDemodulator(240_000, 48_000)
        try {
            demod.processIq8(ByteArray(2_000), 0, 2_000, ShortArray(10))
            fail("输出缓冲过小应抛 IllegalArgumentException")
        } catch (expected: IllegalArgumentException) {
            assertTrue(expected.message?.contains("音频输出缓冲太小") == true)
        }
    }

    @Test
    fun oddTrailingByteIsIgnored() {
        val demod = NfmDemodulator(240_000, 48_000)
        val out = ShortArray(2)
        assertEquals(0, demod.processIq8(byteArrayOf(1, 2, 3), 0, 3, out))
    }
}
