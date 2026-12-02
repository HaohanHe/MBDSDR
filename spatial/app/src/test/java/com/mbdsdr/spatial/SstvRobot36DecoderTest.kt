package com.mbdsdr.spatial

import com.mbdsdr.spatial.dsp.SstvRobot36Decoder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlin.math.sin

/** Robot 36 灰度解码：用合成编码器生成已知图像，再逐行比对。 */
class SstvRobot36DecoderTest {

    private val rate = 48_000
    private val lineSamples = 150 * rate / 1000

    /**
     * 按 Robot 36 时序合成音频：同步/门廊/88 ms 亮度/分隔/门廊/44 ms 色度。
     * 相位连续，避免换频时的人为咔哒声污染过零估计。
     * [chroma] 给每行每像素的色差 0..255（默认 128=中性）。
     */
    private fun robot36Audio(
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
            tone(3 * rate / 1000, 1_500.0)
            val ySamples = 88 * rate / 1000
            for (i in 0 until ySamples) {
                val px = (i * SstvRobot36Decoder.WIDTH) / ySamples
                val v = image[row * SstvRobot36Decoder.WIDTH + px]
                out[at++] = (8_000.0 * sin(phase)).roundToInt().toShort()
                phase += 2.0 * PI * (1_500.0 + v / 255.0 * 800.0) / rate
            }
            tone(45 * rate / 10_000, 1_500.0) // 4.5 ms
            tone(15 * rate / 10_000, 1_900.0) // 1.5 ms
            val uvSamples = 44 * rate / 1000
            for (i in 0 until uvSamples) {
                val px = (i * SstvRobot36Decoder.WIDTH) / uvSamples
                val v = chroma(row, px)
                out[at++] = (8_000.0 * sin(phase)).roundToInt().toShort()
                phase += 2.0 * PI * (1_500.0 + v / 255.0 * 800.0) / rate
            }
        }
        return out
    }

    @Test
    fun decodesGradientIntoGrayscaleRows() {
        val gradient = IntArray(SstvRobot36Decoder.WIDTH * SstvRobot36Decoder.HEIGHT) {
            val px = it % SstvRobot36Decoder.WIDTH
            (20 + px * 215.0 / (SstvRobot36Decoder.WIDTH - 1)).roundToInt()
        }
        val audio = robot36Audio(gradient, SstvRobot36Decoder.HEIGHT)
        val decoder = SstvRobot36Decoder(rate)
        decoder.push(audio, audio.size)

        assertTrue("应解满 240 行，实际 ${decoder.rowsDecoded}", decoder.complete)
        assertEquals(SstvRobot36Decoder.HEIGHT, decoder.rowsDecoded)

        var sum = 0.0
        var n = 0
        for (row in 0 until SstvRobot36Decoder.HEIGHT) {
            for (px in 0 until SstvRobot36Decoder.WIDTH) {
                val got = decoder.imageArgb[row * SstvRobot36Decoder.WIDTH + px] and 0xFF
                sum += abs(got - gradient[row * SstvRobot36Decoder.WIDTH + px])
                n++
            }
        }
        val mean = sum / n
        assertTrue("灰度平均误差过大：$mean", mean < 20.0)
        // 中间像素应落在真实值附近（边缘跨窗误差不在这一断言里）。
        val mid = SstvRobot36Decoder.WIDTH / 2
        val expected = gradient[mid]
        val actual = decoder.imageArgb[mid] and 0xFF
        assertTrue("中间像素 $actual 偏离 $expected", abs(actual - expected) < 25)
    }

    @Test
    fun decodesCbCrIntoColorWhenFullFrameArrives() {
        val y = IntArray(SstvRobot36Decoder.WIDTH * SstvRobot36Decoder.HEIGHT) { 128 }
        // 色差分布 40% 80 / 20% 128 / 40% 176：全帧中值稳定落在 128，
        // 不受左右边界像素干扰（对半分时 np.median 会取到边界值）。
        val audio = robot36Audio(y, SstvRobot36Decoder.HEIGHT) { _, px ->
            when {
                px < 128 -> 80
                px < 192 -> 128
                else -> 176
            }
        }
        val decoder = SstvRobot36Decoder(rate)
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
        // BT.601：Y=128、Cb=Cr=-48 → R≈61/G≈179/B≈43；+48 时 R≈195/G≈77/B≈213。
        assertTrue("左侧应偏绿：R=$lr G=$lg B=$lb", lr < 95 && lb < 95 && lg > 150)
        assertTrue("右侧应偏品红：R=$rr G=$rg B=$rb", rr > 160 && rb > 170 && rg < 115)
    }

    @Test
    fun chunkedPushStillDecodesLines() {
        val gray = IntArray(SstvRobot36Decoder.WIDTH * 3) { 128 }
        val audio = robot36Audio(gray, 3)
        val decoder = SstvRobot36Decoder(rate)
        var at = 0
        while (at < audio.size) {
            val n = minOf(503, audio.size - at)
            val chunk = audio.copyOfRange(at, at + n)
            decoder.push(chunk, chunk.size)
            at += n
        }
        assertEquals(3, decoder.rowsDecoded)
        assertFalse(decoder.complete)
        // 未解满 240 行前只有灰度：R/G/B 三通道相同。
        val mid = decoder.imageArgb[SstvRobot36Decoder.WIDTH / 2]
        assertEquals(mid and 0xFF, (mid shr 16) and 0xFF)
        assertEquals(mid and 0xFF, (mid shr 8) and 0xFF)
    }

    @Test
    fun visStopBitBeforeImageDoesNotShiftFirstRow() {
        // VIS 停止位是 30 ms 1200，紧接着就是第一行的 9 ms 同步（同为 1200）。
        // 若解码器锁在「1200 段开头」而不是「1200→1500 跳变」，第一行会整体前移。
        val gray = IntArray(SstvRobot36Decoder.WIDTH * 3) { 128 }
        val audio = robot36Audio(gray, 3)
        val stopBit = 30 * rate / 1000
        val joined = ShortArray(stopBit + audio.size)
        for (i in 0 until stopBit) {
            joined[i] = (8_000.0 * sin(2.0 * PI * 1_200.0 * i / rate)).roundToInt().toShort()
        }
        audio.copyInto(joined, stopBit)
        val decoder = SstvRobot36Decoder(rate)
        decoder.push(joined, joined.size)
        assertEquals(3, decoder.rowsDecoded)
        val mid = SstvRobot36Decoder.WIDTH / 2
        val actual = decoder.imageArgb[mid] and 0xFF
        assertTrue("第一行中间像素 $actual 偏离 128", abs(actual - 128) <= 6)
    }

    @Test
    fun noiseWithoutSyncDecodesNothing() {
        // 伪随机宽带噪声（LCG），比周期斜坡更接近真实底噪。
        var x = 12_345
        val noise = ShortArray(rate * 2) {
            x = (x * 1_103_515_245 + 12_345) and 0x7FFF_FFFF
            ((x % 2_000) - 1_000).toShort()
        }
        val decoder = SstvRobot36Decoder(rate)
        decoder.push(noise, noise.size)
        assertEquals(0, decoder.rowsDecoded)
        assertFalse(decoder.complete)
    }
}
