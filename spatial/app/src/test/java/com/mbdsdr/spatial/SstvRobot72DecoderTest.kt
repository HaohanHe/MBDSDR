package com.mbdsdr.spatial

import com.mbdsdr.spatial.dsp.SstvRobot72Decoder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlin.math.sin

/** Robot 72：每行 Y/Cr/Cb 三段全发，用合成编码逐行比对。 */
class SstvRobot72DecoderTest {

    private val rate = 48_000
    private val lineSamples = 300 * rate / 1000
    private val yStart = 10 * rate / 1000
    private val seg = (lineSamples - yStart) / 3

    /**
     * 按 Robot 72 时序合成音频：9 ms 同步 + 1 ms 门廊 + 三段等长
     * （Y / Cr / Cb，各 320 px）。[chroma] 同时给 Cr 与 Cb。
     */
    private fun robot72Audio(
        image: IntArray,
        lines: Int,
        chroma: (row: Int, px: Int) -> Int = { _, _ -> 128 },
    ): ShortArray {
        val out = ShortArray(lines * lineSamples)
        var at = 0
        var phase = 0.0
        fun tone(samples: Int, hz: Double) {
            val step = 2.0 * PI * hz / rate
            for (i in 0 until samples) {
                out[at++] = (8_000.0 * sin(phase)).roundToInt().toShort()
                phase += step
            }
        }
        for (row in 0 until lines) {
            tone(9 * rate / 1000, 1_200.0)
            tone(1 * rate / 1000, 1_500.0)
            for (segment in 0..2) {
                for (i in 0 until seg) {
                    val px = (i * SstvRobot72Decoder.WIDTH) / seg
                    val v = if (segment == 0) {
                        image[row * SstvRobot72Decoder.WIDTH + px]
                    } else {
                        chroma(row, px)
                    }
                    out[at++] = (8_000.0 * sin(phase)).roundToInt().toShort()
                    phase += 2.0 * PI * (1_500.0 + v / 255.0 * 800.0) / rate
                }
            }
        }
        return out
    }

    @Test
    fun decodesGradientIntoGrayscaleRows() {
        val gradient = IntArray(SstvRobot72Decoder.WIDTH * SstvRobot72Decoder.HEIGHT) {
            val px = it % SstvRobot72Decoder.WIDTH
            (20 + px * 215.0 / (SstvRobot72Decoder.WIDTH - 1)).roundToInt()
        }
        val audio = robot72Audio(gradient, SstvRobot72Decoder.HEIGHT)
        val decoder = SstvRobot72Decoder(rate)
        decoder.push(audio, audio.size)

        assertTrue("应解满 240 行，实际 ${decoder.rowsDecoded}", decoder.complete)
        assertEquals(SstvRobot72Decoder.HEIGHT, decoder.rowsDecoded)

        var sum = 0.0
        var n = 0
        for (row in 0 until SstvRobot72Decoder.HEIGHT) {
            for (px in 0 until SstvRobot72Decoder.WIDTH) {
                val got = decoder.imageArgb[row * SstvRobot72Decoder.WIDTH + px] and 0xFF
                sum += abs(got - gradient[row * SstvRobot72Decoder.WIDTH + px])
                n++
            }
        }
        val mean = sum / n
        assertTrue("灰度平均误差过大：$mean", mean < 20.0)
        val mid = SstvRobot72Decoder.WIDTH / 2
        val actual = decoder.imageArgb[mid] and 0xFF
        assertTrue("中间像素 $actual 偏离 ${gradient[mid]}", abs(actual - gradient[mid]) < 25)
    }

    @Test
    fun decodesCrCbIntoColorWhenFullFrameArrives() {
        val y = IntArray(SstvRobot72Decoder.WIDTH * SstvRobot72Decoder.HEIGHT) { 128 }
        // 40% 80 / 20% 128 / 40% 176：全帧中值稳定在 128，避开 50/50 边界。
        val audio = robot72Audio(y, SstvRobot72Decoder.HEIGHT) { _, px ->
            when {
                px < 128 -> 80
                px < 192 -> 128
                else -> 176
            }
        }
        val decoder = SstvRobot72Decoder(rate)
        decoder.push(audio, audio.size)
        assertTrue("应解满 240 行，实际 ${decoder.rowsDecoded}", decoder.complete)

        val left = decoder.imageArgb[64]
        val right = decoder.imageArgb[256]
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
        val noise = ShortArray(rate * 4) {
            x = (x * 1_103_515_245 + 12_345) and 0x7FFF_FFFF
            ((x % 2_000) - 1_000).toShort()
        }
        val decoder = SstvRobot72Decoder(rate)
        decoder.push(noise, noise.size)
        assertEquals(0, decoder.rowsDecoded)
    }
}
