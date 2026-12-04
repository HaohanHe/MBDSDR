package com.mbdsdr.spatial

import com.mbdsdr.spatial.dsp.SstvPdDecoder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlin.math.sin

/** PD120：两行一组（Y0/Cr/Cb/Y1），用合成编码逐组比对。 */
class SstvPdDecoderTest {

    private val rate = 48_000
    private val ms = 48
    private val width = 640
    private val height = 496
    private val syncSamples = (20.0 * ms).roundToInt()
    private val porchEnd = ((20.0 + 2.08) * ms).roundToInt()
    private val porchSamples = porchEnd - syncSamples
    private val seg = (width * 0.19 * ms).roundToInt()

    /**
     * 合成 PD120 音频：20 ms 同步 + 2.08 ms 门廊 + Y0 + Cr + Cb + Y1。
     * [chroma] 同时给 Cr 与 Cb（0..255，128=中性）。
     */
    private fun pdAudio(
        image: IntArray,
        chroma: (row: Int, px: Int) -> Int = { _, _ -> 128 },
    ): ShortArray {
        val groups = height / 2
        val groupSamples = porchEnd + 4 * seg
        val out = ShortArray(groups * groupSamples)
        var at = 0
        var phase = 0.0
        fun tone(samples: Int, hz: Double) {
            val step = 2.0 * PI * hz / rate
            for (i in 0 until samples) {
                out[at++] = (8_000.0 * sin(phase)).roundToInt().toShort()
                phase += step
            }
        }
        for (g in 0 until groups) {
            val r0 = g * 2
            tone(syncSamples, 1_200.0)
            tone(porchSamples, 1_500.0)
            fun segment(value: (Int, Int) -> Int) {
                for (i in 0 until seg) {
                    val px = (i * width) / seg
                    val v = value(r0, px)
                    out[at++] = (8_000.0 * sin(phase)).roundToInt().toShort()
                    phase += 2.0 * PI * (1_500.0 + v / 255.0 * 800.0) / rate
                }
            }
            segment { r, px -> image[r * width + px] }
            segment { r, px -> chroma(r, px) }
            segment { r, px -> chroma(r, px) }
            segment { _, px -> image[(r0 + 1) * width + px] }
        }
        return out
    }

    @Test
    fun decodesGradientIntoGrayscaleRows() {
        val gradient = IntArray(width * height) {
            val px = it % width
            (20 + px * 215.0 / (width - 1)).roundToInt()
        }
        val audio = pdAudio(gradient)
        val decoder = SstvPdDecoder(rate, SstvPdDecoder.PdMode.PD120)
        decoder.push(audio, audio.size)

        assertTrue("应解满 496 行，实际 ${decoder.rowsDecoded}", decoder.complete)
        assertEquals(height, decoder.rowsDecoded)

        var sum = 0.0
        var n = 0
        for (row in 0 until height) {
            for (px in 0 until width) {
                val got = decoder.imageArgb[row * width + px] and 0xFF
                sum += abs(got - gradient[row * width + px])
                n++
            }
        }
        val mean = sum / n
        assertTrue("灰度平均误差过大：$mean", mean < 20.0)
        val mid = width / 2
        val actual = decoder.imageArgb[mid] and 0xFF
        assertTrue("中间像素 $actual 偏离 ${gradient[mid]}", abs(actual - gradient[mid]) < 25)
    }

    @Test
    fun decodesCrCbIntoColorWhenFullFrameArrives() {
        val y = IntArray(width * height) { 128 }
        val audio = pdAudio(y) { _, px ->
            when {
                px < 256 -> 80
                px < 384 -> 128
                else -> 176
            }
        }
        val decoder = SstvPdDecoder(rate, SstvPdDecoder.PdMode.PD120)
        decoder.push(audio, audio.size)
        assertTrue("应解满 496 行，实际 ${decoder.rowsDecoded}", decoder.complete)

        val left = decoder.imageArgb[128]
        val right = decoder.imageArgb[512]
        val lr = (left shr 16) and 0xFF
        val lg = (left shr 8) and 0xFF
        val lb = left and 0xFF
        val rr = (right shr 16) and 0xFF
        val rg = (right shr 8) and 0xFF
        val rb = right and 0xFF
        assertTrue("左侧应偏绿：R=$lr G=$lg B=$lb", lr < 95 && lb < 95 && lg > 150)
        assertTrue("右侧应偏品红：R=$rr G=$rg B=$rb", rr > 160 && rb > 170 && rg < 115)
    }

    @Test
    fun noiseWithoutSyncDecodesNothing() {
        var x = 12_345
        val noise = ShortArray(rate * 10) {
            x = (x * 1_103_515_245 + 12_345) and 0x7FFF_FFFF
            ((x % 2_000) - 1_000).toShort()
        }
        val decoder = SstvPdDecoder(rate, SstvPdDecoder.PdMode.PD120)
        decoder.push(noise, noise.size)
        assertEquals(0, decoder.rowsDecoded)
        assertFalse(decoder.complete)
    }
}
