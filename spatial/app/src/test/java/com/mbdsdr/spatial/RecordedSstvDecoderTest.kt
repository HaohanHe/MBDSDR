package com.mbdsdr.spatial

import com.mbdsdr.spatial.sdr.IqWavRecorder
import com.mbdsdr.spatial.sdr.RecordedSstvDecoder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import kotlin.io.path.createTempDirectory
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.roundToInt
import kotlin.math.sin

/** 离线 SSTV：合成 IQ8 WAV → NFM → VIS → Robot 36 解码，走真实文件往返。 */
class RecordedSstvDecoderTest {

    private val rate = 192_000
    private val audioRate = 48_000

    private fun tone(ms: Int, hz: Double, amp: Double = 8_000.0): ShortArray {
        val n = audioRate * ms / 1000
        return ShortArray(n) { i ->
            (amp * sin(2.0 * PI * hz * i / audioRate)).roundToInt().toShort()
        }
    }

    private fun concat(parts: List<ShortArray>): ShortArray {
        val out = ShortArray(parts.sumOf { it.size })
        var at = 0
        for (p in parts) {
            System.arraycopy(p, 0, out, at, p.size)
            at += p.size
        }
        return out
    }

    /** 标准 VIS（以 code 8 为例）：引导→间隔→引导→7 位→偶校验→停止位。 */
    private fun vis(code: Int): ShortArray {
        val parts = mutableListOf<ShortArray>()
        parts += tone(300, 1_900.0)
        parts += tone(10, 1_200.0)
        parts += tone(300, 1_900.0)
        val bits = IntArray(7) { (code shr it) and 1 }
        for (b in bits) parts += tone(30, if (b == 1) 1_300.0 else 1_100.0)
        parts += tone(30, if (bits.sum() % 2 == 1) 1_300.0 else 1_100.0)
        parts += tone(30, 1_200.0)
        return concat(parts)
    }

    /** 一行 Robot 36：9 ms 同步 + 3 ms 门廊 + 88 ms 亮度 + 分隔/门廊 + 44 ms 色度。 */
    private fun robot36Line(gray: Int): ShortArray {
        val out = ShortArray(150 * audioRate / 1000)
        var at = 0
        var phase = 0.0
        fun tone(samples: Int, hz: Double) {
            val step = 2.0 * PI * hz / audioRate
            for (i in 0 until samples) {
                out[at++] = (8_000.0 * sin(phase)).roundToInt().toShort()
                phase += step
            }
        }
        tone(9 * audioRate / 1000, 1_200.0)
        tone(3 * audioRate / 1000, 1_500.0)
        val ySamples = 88 * audioRate / 1000
        for (i in 0 until ySamples) {
            out[at++] = (8_000.0 * sin(phase)).roundToInt().toShort()
            phase += 2.0 * PI * (1_500.0 + gray / 255.0 * 800.0) / audioRate
        }
        tone(45 * audioRate / 10_000, 1_500.0)
        tone(15 * audioRate / 10_000, 1_900.0)
        tone(44 * audioRate / 1000, 1_500.0)
        return out
    }

    /** 把 48 kHz 音频按 ±3 kHz 频偏调成 192 kHz FM IQ8（与 NFM 5 kHz 满量程一致）。 */
    private fun fmIq8(audio: ShortArray): ByteArray {
        val n = (audio.size.toLong() * rate / audioRate).toInt()
        val out = ByteArray(n * 2)
        val step = 2.0 * PI / rate
        var phase = 0.0
        for (k in 0 until n) {
            val a = audio[(k.toLong() * audioRate / rate).toInt()]
            phase += step * 3_000.0 * a / 32_768.0
            val i = (127.5 + 100.0 * cos(phase)).roundToInt().coerceIn(0, 255)
            val q = (127.5 + 100.0 * sin(phase)).roundToInt().coerceIn(0, 255)
            out[2 * k] = i.toByte()
            out[2 * k + 1] = q.toByte()
        }
        return out
    }

    private fun writeRecording(dir: File, iq: ByteArray): File {
        val file = File(dir, "iq_137.500MHz_192ksps_20261129T000000Z.wav")
        val recorder = IqWavRecorder.open(file, rate)
        try {
            recorder.write(iq, 0, iq.size)
        } finally {
            recorder.close()
        }
        return file
    }

    @Test
    fun decodesRobot36FromRecordedIqWav() {
        val audio = concat(listOf(vis(8), robot36Line(64), robot36Line(192)))
        val dir = createTempDirectory("mbdsdr-sstv").toFile()
        val file = writeRecording(dir, fmIq8(audio))
        try {
            val result = RecordedSstvDecoder.decode(file)
            assertNull("不应有错误：${result.error}", result.error)
            assertEquals(8, result.hit?.code)
            assertEquals("Robot 36", result.mode)
            assertTrue("应至少解出一行，实际 ${result.rows}", result.rows >= 1)
            assertNotNull(result.decoder)
            assertTrue("处理的时长应覆盖整段文件", result.processedSeconds > 1.0)
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun noiseWithoutVisReturnsNoHit() {
        var x = 12_345
        val iq = ByteArray(rate * 2) {
            x = (x * 1_103_515_245 + 12_345) and 0x7FFF_FFFF
            ((x shr 8) and 0xFF).toByte()
        }
        val dir = createTempDirectory("mbdsdr-noise").toFile()
        val file = writeRecording(dir, iq)
        try {
            val result = RecordedSstvDecoder.decode(file)
            assertNull(result.error)
            assertNull("纯噪声不应识别出 VIS", result.hit)
            assertEquals(0, result.rows)
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun nonWavFileIsRejected() {
        val dir = createTempDirectory("mbdsdr-bad").toFile()
        val file = File(dir, "iq_137.500MHz_192ksps_bad.wav")
        file.writeText("not a wav")
        try {
            val result = RecordedSstvDecoder.decode(file)
            assertNotNull("非 WAV 必须报错", result.error)
            assertNull(result.hit)
        } finally {
            dir.deleteRecursively()
        }
    }
}
