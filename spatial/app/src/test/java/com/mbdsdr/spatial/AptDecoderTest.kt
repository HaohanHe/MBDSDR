package com.mbdsdr.spatial

import com.mbdsdr.spatial.dsp.AptDecoder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.roundToInt
import kotlin.math.sqrt

/** APT：用合成 AM 音频（A=水平灰阶、B=竖条）走完整 DSP 链，不碰音频设备。 */
class AptDecoderTest {

    private val rate = 24_000
    private val lineSamples = 2_080
    private val imageLen = 909

    private val guard = doubleArrayOf(
        -1.0, -1.0, -1.0, -1.0, 1.0, 1.0, -1.0, -1.0, 1.0, 1.0,
        -1.0, -1.0, 1.0, 1.0, -1.0, -1.0, 1.0, 1.0, -1.0, -1.0,
        1.0, 1.0, -1.0, -1.0, 1.0, 1.0, -1.0, -1.0, 1.0, 1.0,
        -1.0, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0,
    )

    /**
     * 与 NOAA APT 公开行结构一致：sync 39 + space 47 + 图像 909 + 遥测 45。
     * [clockRatio]≠1 时把整段视频拉伸/压缩，模拟发射端像素时钟偏差
     * （1.004 = 每行多 0.4% 样本），只用于验证解码端的时钟恢复。
     */
    private fun aptAudio(
        a: Array<IntArray>,
        b: Array<IntArray>,
        fs: Int = rate,
        clockRatio: Double = 1.0,
    ): ShortArray {
        val sync = DoubleArray(39) {
            if (it < 38) (if (guard[it] > 0) 255.0 else 0.0) else 0.0
        }
        val telem = DoubleArray(45) { it * 255.0 / 44.0 }
        val video = DoubleArray(a.size * lineSamples)
        var at = 0
        for (r in a.indices) {
            fun block(values: DoubleArray) {
                for (v in values) video[at++] = v
            }
            block(sync)
            repeat(47) { video[at++] = 128.0 }
            block(DoubleArray(imageLen) { a[r][it].toDouble() })
            block(telem)
            block(sync)
            repeat(47) { video[at++] = 128.0 }
            block(DoubleArray(imageLen) { b[r][it].toDouble() })
            block(telem)
        }
        val stretched = if (clockRatio == 1.0) video else {
            val len = (video.size * clockRatio).roundToInt()
            DoubleArray(len) { i ->
                val pos = i / clockRatio
                val i0 = pos.toInt().coerceIn(0, video.size - 1)
                val i1 = (i0 + 1).coerceAtMost(video.size - 1)
                val frac = pos - i0
                video[i0] * (1.0 - frac) + video[i1] * frac
            }
        }
        val n = (stretched.size.toDouble() * fs / 4_160).roundToInt()
        val out = ShortArray(n)
        val step = 2.0 * PI * 2_400.0 / fs
        var phase = 0.0
        for (i in 0 until n) {
            val src = ((i.toLong() * 4_160) / fs).toInt().coerceIn(0, stretched.size - 1)
            val amp = 0.9 * (0.15 + stretched[src] / 255.0 * 0.85)
            out[i] = (amp * cos(phase) * 32_767.0).roundToInt().toShort()
            phase += step
        }
        return out
    }

    private fun testImages(lines: Int): Pair<Array<IntArray>, Array<IntArray>> {
        val a = Array(lines) { IntArray(imageLen) { p -> (p * 255.0 / (imageLen - 1)).roundToInt() } }
        for (row in a) {
            for (p in 0 until 60) row[p] = 0
            for (p in imageLen - 60 until imageLen) row[p] = 255
        }
        val b = Array(lines) {
            IntArray(imageLen) { p ->
                val band = p * 12 / imageLen
                if (band % 2 == 0) 255 else 0
            }
        }
        return Pair(a, b)
    }

    @Test
    fun decodesSyntheticAptIntoTwoChannels() {
        val (a, b) = testImages(lines = 60)
        val audio = aptAudio(a, b)
        val result = AptDecoder(rate).decode(audio, audio.size)

        assertTrue("应检测到 APT：${result.reason}", result.present)
        assertTrue("行数过少：${result.lines}", result.lines >= 10)
        assertTrue("锁定率过低：${result.lockRatio}", result.lockRatio > 0.6)
        assertEquals(imageLen, result.channelA[0].size)
        assertEquals(result.lines, result.channelB.size)

        // A=水平渐变（跨行几乎不变），B=竖条（行内方差大）。
        var aColStd = 0.0
        for (p in 0 until imageLen) {
            val mean = result.channelA.sumOf { it[p] }.toDouble() / result.lines
            var variance = 0.0
            for (r in 0 until result.lines) {
                val d = result.channelA[r][p] - mean
                variance += d * d
            }
            aColStd += sqrt(variance / result.lines)
        }
        aColStd /= imageLen
        var bRowStd = 0.0
        for (r in 0 until result.lines) {
            val mean = result.channelB[r].average()
            var variance = 0.0
            for (v in result.channelB[r]) {
                val d = v - mean
                variance += d * d
            }
            bRowStd += sqrt(variance / imageLen)
        }
        bRowStd /= result.lines

        assertTrue("A 通道应近似水平渐变，列标准差=$aColStd", aColStd < 15.0)
        assertTrue("B 通道应含竖直条带，行标准差=$bRowStd", bRowStd > 30.0)

        // 并排预览尺寸：A | 2 px 分隔 | B。
        assertEquals(AptDecoder.PREVIEW_WIDTH, result.width)
        assertEquals(result.lines * AptDecoder.PREVIEW_WIDTH, result.pixels.size)
    }

    @Test
    fun recoversPixelClockDrift() {
        // 发射端每行多 0.4% 样本：固定 2080 网格会逐行漂出 ±20 搜索窗，
        // 只能解出锚点附近几行；时钟恢复后远端行应全部参与。
        val (a, b) = testImages(lines = 60)
        val audio = aptAudio(a, b, clockRatio = 1.004)
        val result = AptDecoder(rate).decode(audio, audio.size)

        assertTrue("时钟偏差下应检测到 APT：${result.reason}", result.present)
        assertTrue("远端行丢失，只解出 ${result.lines} 行", result.lines >= 45)
        assertTrue("锁定率过低：${result.lockRatio}", result.lockRatio > 0.6)
    }

    @Test
    fun noiseWithoutSyncIsRejected() {
        var x = 12_345
        val noise = ShortArray(rate * 8) {
            x = (x * 1_103_515_245 + 12_345) and 0x7FFF_FFFF
            ((x % 2_000) - 1_000).toShort()
        }
        val result = AptDecoder(rate).decode(noise, noise.size)
        assertFalse("纯噪声不应判为 APT", result.present)
        assertEquals("no_sync", result.reason)
    }

    @Test
    fun tooShortAudioIsRejected() {
        val audio = ShortArray(rate) // 1 s < 4 行 × 0.5 s
        val result = AptDecoder(rate).decode(audio, audio.size)
        assertFalse(result.present)
        assertEquals("too_short", result.reason)
    }
}
