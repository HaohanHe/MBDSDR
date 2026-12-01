package com.mbdsdr.spatial

import com.mbdsdr.spatial.sdr.IqWavRecorder
import com.mbdsdr.spatial.sdr.RecordedAptDecoder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import kotlin.io.path.createTempDirectory
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.roundToInt
import kotlin.math.sin

/** 离线 APT：合成 ±17 kHz 频偏的 FM IQ8 WAV → NFM → 2400 Hz AM → A/B 图。 */
class RecordedAptDecoderTest {

    private val iqRate = 192_000
    private val audioRate = 48_000
    private val imageLen = 909

    private val guard = doubleArrayOf(
        -1.0, -1.0, -1.0, -1.0, 1.0, 1.0, -1.0, -1.0, 1.0, 1.0,
        -1.0, -1.0, 1.0, 1.0, -1.0, -1.0, 1.0, 1.0, -1.0, -1.0,
        1.0, 1.0, -1.0, -1.0, 1.0, 1.0, -1.0, -1.0, 1.0, 1.0,
        -1.0, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0,
    )

    /** 20 行 APT 合成音频：A=水平渐变（两侧黑白带），B=12 条竖带。 */
    private fun aptAudio(lines: Int): ShortArray {
        val lineSamples = 2_080
        val video = DoubleArray(lines * lineSamples)
        val sync = DoubleArray(39) {
            if (it < 38) (if (guard[it] > 0) 255.0 else 0.0) else 0.0
        }
        val telem = DoubleArray(45) { it * 255.0 / 44.0 }
        var at = 0
        for (r in 0 until lines) {
            fun block(values: DoubleArray) {
                for (v in values) video[at++] = v
            }
            val a = IntArray(imageLen) { p ->
                when {
                    p < 60 -> 0
                    p >= imageLen - 60 -> 255
                    else -> (p * 255.0 / (imageLen - 1)).roundToInt()
                }
            }
            val b = IntArray(imageLen) { p ->
                val band = p * 12 / imageLen
                if (band % 2 == 0) 255 else 0
            }
            block(sync)
            repeat(47) { video[at++] = 128.0 }
            block(DoubleArray(imageLen) { a[it].toDouble() })
            block(telem)
            block(sync)
            repeat(47) { video[at++] = 128.0 }
            block(DoubleArray(imageLen) { b[it].toDouble() })
            block(telem)
        }
        // 4160 视频率 → 48 kHz 音频，2400 Hz AM 副载波。
        val n = (video.size.toLong() * audioRate / 4_160).toInt()
        val out = ShortArray(n)
        val step = 2.0 * PI * 2_400.0 / audioRate
        var phase = 0.0
        for (i in 0 until n) {
            val src = (i.toLong() * 4_160 / audioRate).toInt().coerceIn(0, video.size - 1)
            val amp = 0.15 + video[src] / 255.0 * 0.85
            out[i] = (amp * cos(phase) * 30_000.0).roundToInt().toShort()
            phase += step
        }
        return out
    }

    /** APT 的真实频偏约 ±17 kHz。 */
    private fun fmIq8(audio: ShortArray, iqRate: Int = this.iqRate): ByteArray {
        val n = (audio.size.toLong() * iqRate / audioRate).toInt()
        val out = ByteArray(n * 2)
        val step = 2.0 * PI / iqRate
        var phase = 0.0
        for (k in 0 until n) {
            val a = audio[(k.toLong() * audioRate / iqRate).toInt()]
            phase += step * 17_000.0 * a / 32_768.0
            val i = (127.5 + 100.0 * cos(phase)).roundToInt().coerceIn(0, 255)
            val q = (127.5 + 100.0 * sin(phase)).roundToInt().coerceIn(0, 255)
            out[2 * k] = i.toByte()
            out[2 * k + 1] = q.toByte()
        }
        return out
    }

    private fun writeRecording(dir: File, iq: ByteArray,
                               iqRate: Int = this.iqRate): File {
        val ksps = iqRate / 1000
        val file = File(dir, "iq_137.100MHz_${ksps}ksps_20261129T000000Z.wav")
        val recorder = IqWavRecorder.open(file, iqRate)
        try {
            recorder.write(iq, 0, iq.size)
        } finally {
            recorder.close()
        }
        return file
    }

    @Test
    fun decodesAptFromRecordedIqWav() {
        val audio = aptAudio(lines = 20)
        val dir = createTempDirectory("mbdsdr-apt").toFile()
        val file = writeRecording(dir, fmIq8(audio))
        try {
            val result = RecordedAptDecoder.decode(file)
            assertNull("不应有错误：${result.error}", result.error)
            val apt = result.apt
            assertTrue("应检测到 APT：${apt?.reason}", apt?.present == true)
            assertTrue("行数过少：${apt?.lines}", (apt?.lines ?: 0) >= 8)
            assertEquals(imageLen, apt?.channelA?.get(0)?.size)
            assertTrue("处理时长应覆盖整段文件", result.processedSeconds > 9.0)
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun decodesAptFrom250kRecording() {
        // 250 kS/s 是新增低档：NFM 抽取到 50 kHz 后仍必须能解出 A/B。
        val audio = aptAudio(lines = 16)
        val dir = createTempDirectory("mbdsdr-apt-250k").toFile()
        val file = writeRecording(dir, fmIq8(audio, iqRate = 250_000), 250_000)
        try {
            val result = RecordedAptDecoder.decode(file)
            assertNull("不应有错误：${result.error}", result.error)
            val apt = result.apt
            assertTrue("250 kS/s 应检测到 APT：${apt?.reason}", apt?.present == true)
            assertTrue("行数过少：${apt?.lines}", (apt?.lines ?: 0) >= 8)
            assertEquals(imageLen, apt?.channelA?.get(0)?.size)
            assertTrue("处理时长应覆盖整段文件", result.processedSeconds > 7.0)
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun tooShortRecordingIsHonest() {
        val audio = aptAudio(lines = 20).copyOfRange(0, audioRate * 2)
        val dir = createTempDirectory("mbdsdr-apt-short").toFile()
        val file = writeRecording(dir, fmIq8(audio))
        try {
            val result = RecordedAptDecoder.decode(file)
            assertNull(result.error)
            assertFalse("2 s 不足以解出 APT", result.apt?.present == true)
            assertEquals("too_short", result.apt?.reason)
        } finally {
            dir.deleteRecursively()
        }
    }
}
