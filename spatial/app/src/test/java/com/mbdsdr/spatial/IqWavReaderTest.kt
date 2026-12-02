package com.mbdsdr.spatial

import com.mbdsdr.spatial.sdr.IqWavReader
import com.mbdsdr.spatial.sdr.IqWavRecorder
import com.mbdsdr.spatial.sdr.playRecordedSpectrum
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.File
import java.nio.file.Files
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.roundToInt
import kotlin.math.sin

/** 录制回放：规范 WAV 读回、坏文件明确拒绝、频谱回放与节流。 */
class IqWavReaderTest {

    private val rate = 8_000
    private val fftSize = 1024

    private fun tempDir(): File =
        Files.createTempDirectory("iqwav-read").toFile().also { it.deleteOnExit() }

    /** 生成一段复数单音（+1 kHz）并写成 IQ8 WAV。 */
    private fun toneWav(seconds: Double, freqHz: Double = 1_000.0): File {
        val file = File(tempDir(), "iq_145.800MHz_8ksps_test.wav")
        val frames = (rate * seconds).roundToInt()
        val payload = ByteArray(frames * 2)
        for (n in 0 until frames) {
            val phase = 2.0 * PI * freqHz * n / rate
            payload[n * 2] = (127.5 + 64.0 * cos(phase)).roundToInt()
                .coerceIn(0, 255).toByte()
            payload[n * 2 + 1] = (127.5 + 64.0 * sin(phase)).roundToInt()
                .coerceIn(0, 255).toByte()
        }
        val recorder = IqWavRecorder.open(file, rate)
        try {
            recorder.write(payload, 0, payload.size)
        } finally {
            recorder.close()
        }
        return file
    }

    private fun rawHeader(dataBytes: Int, channels: Int = 2, bits: Int = 8): ByteArray {
        val out = ByteArray(44)
        "RIFF".toByteArray().copyInto(out, 0)
        le32(36 + dataBytes).copyInto(out, 4)
        "WAVE".toByteArray().copyInto(out, 8)
        "fmt ".toByteArray().copyInto(out, 12)
        le32(16).copyInto(out, 16)
        le16(1).copyInto(out, 20)
        le16(channels).copyInto(out, 22)
        le32(rate).copyInto(out, 24)
        le32(rate * 2).copyInto(out, 28)
        le16(2).copyInto(out, 32)
        le16(bits).copyInto(out, 34)
        "data".toByteArray().copyInto(out, 36)
        le32(dataBytes).copyInto(out, 40)
        return out
    }

    @Test
    fun readsBackEveryByteInOrderAndStopsAtEof() {
        val file = toneWav(seconds = 0.5)
        val expected = file.readBytes().copyOfRange(44, file.length().toInt())

        IqWavReader.open(file).use { reader ->
            assertEquals(rate, reader.sampleRateHz)
            assertEquals(expected.size.toLong(), reader.dataBytes)
            assertEquals(0.5, reader.durationSeconds, 1e-9)

            val out = ByteArray(expected.size + 64)
            var filled = 0
            while (filled < expected.size) {
                val n = reader.readIq(out, filled, minOf(777, out.size - filled))
                assertTrue("读到 EOF 前不应返回 0", n > 0)
                filled += n
            }
            assertArrayEquals(expected, out.copyOf(filled))
            assertEquals(0, reader.readIq(out, 0, out.size))
            assertEquals(0.5, reader.positionSeconds, 1e-9)
        }
    }

    @Test
    fun rejectsWrongLayoutsWithClearReasons() {
        val dir = tempDir()
        val notRiff = File(dir, "not-riff.wav").apply { writeBytes(ByteArray(64)) }
        assertRejects(notRiff, "RIFF/WAVE")

        val zeroData = File(dir, "unfinished.wav").apply { writeBytes(rawHeader(0)) }
        assertRejects(zeroData, "没有可回放的数据")

        val mono = File(dir, "mono.wav").apply {
            writeBytes(rawHeader(100, channels = 1) + ByteArray(100))
        }
        assertRejects(mono, "双声道")

        val sixteen = File(dir, "16bit.wav").apply {
            writeBytes(rawHeader(100, bits = 16) + ByteArray(100))
        }
        assertRejects(sixteen, "8-bit")

        val truncated = File(dir, "truncated.wav").apply {
            writeBytes(rawHeader(1_000) + ByteArray(50))
        }
        assertRejects(truncated, "被截断")
    }

    @Test
    fun parsesCenterFromRecordedNameOnly() {
        assertEquals(145_800_000L,
            IqWavReader.parseCenterHz("iq_145.800MHz_2400ksps_20261129T123456Z.wav"))
        assertEquals(100_000_000L,
            IqWavReader.parseCenterHz("iq_100.000MHz_2048ksps_x.wav"))
        assertNull(IqWavReader.parseCenterHz("recording.wav"))
        assertNull(IqWavReader.parseCenterHz("iq_abcMHz_2400ksps_x.wav"))
    }

    @Test
    fun latestPicksNewestReplayableWav() {
        val dir = tempDir()
        val old = File(dir, "iq_100.000MHz_8ksps_old.wav").apply {
            writeBytes(rawHeader(100) + ByteArray(100))
            setLastModified(1_000L)
        }
        val bad = File(dir, "broken.wav").apply {
            writeBytes(ByteArray(10))
            setLastModified(9_000L)
        }
        val fresh = File(dir, "iq_101.000MHz_8ksps_new.wav").apply {
            writeBytes(rawHeader(100) + ByteArray(100))
            setLastModified(5_000L)
        }
        assertEquals(fresh, IqWavReader.latest(dir))
        assertTrue(old.exists() && bad.exists())
        assertNull(IqWavReader.latest(tempDir()))
    }

    @Test
    fun playbackEmitsPacedFramesWithTonePeak() = runBlocking {
        val file = toneWav(seconds = 2.0)
        val frames = mutableListOf<FloatArray>()
        val positions = mutableListOf<Double>()
        IqWavReader.open(file).use { reader ->
            playRecordedSpectrum(
                reader = reader,
                onFrame = { spectrum, position ->
                    frames += spectrum
                    positions += position
                },
                fps = 5,
                fftSize = fftSize,
                pause = { /* 测试不等墙钟 */ },
                nowMs = { 0L },
            )
        }

        assertEquals(10, frames.size)
        assertEquals(0.2, positions.first(), 1e-9)
        assertEquals(2.0, positions.last(), 1e-9)

        // 复数 +1 kHz 单音：索引 640（= 1024/2 + 128），与 SpectrumAnalyzer 约定一致。
        val peak = frames.first().indices.maxByOrNull { frames.first()[it] }
        assertEquals(640, peak ?: -1)
    }

    @Test
    fun playbackStopsCleanlyWhenTailShorterThanOneFrame() = runBlocking {
        val file = toneWav(seconds = 0.3)
        var frames = 0
        IqWavReader.open(file).use { reader ->
            playRecordedSpectrum(
                reader = reader,
                onFrame = { _, _ -> frames++ },
                fps = 5,
                fftSize = fftSize,
                pause = { },
                nowMs = { 0L },
            )
        }
        assertEquals(1, frames)
    }

    private fun assertRejects(file: File, expected: String) {
        try {
            IqWavReader.open(file).close()
            fail("应当拒绝：${file.name}")
        } catch (e: IllegalArgumentException) {
            assertTrue("原因应包含“$expected”，实际：${e.message}",
                e.message?.contains(expected) == true)
        }
    }

    private fun le16(v: Int): ByteArray = ByteArray(2) { ((v ushr (8 * it)) and 0xFF).toByte() }

    private fun le32(v: Int): ByteArray = ByteArray(4) { ((v ushr (8 * it)) and 0xFF).toByte() }
}
