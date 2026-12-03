package com.mbdsdr.spatial

import com.mbdsdr.spatial.sdr.IqRecordingLimitException
import com.mbdsdr.spatial.sdr.IqWavRecorder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.File
import java.nio.file.Files
import java.time.Instant

/** IQ8 → 标准 8-bit 立体声 WAV：头字段、长度回填、上限与文件名。 */
class IqWavRecorderTest {

    private fun tempDir(): File =
        Files.createTempDirectory("iqwav-test").toFile().also { it.deleteOnExit() }

    private fun readAll(file: File): ByteArray = file.readBytes()

    private fun le32(bytes: ByteArray, at: Int): Long =
        (0 until 4).sumOf { (bytes[at + it].toLong() and 0xFF) shl (8 * it) }

    @Test
    fun writesCanonicalWavHeaderAndPatchesSizes() {
        val file = File(tempDir(), "nested/iq.wav")
        val payload = byteArrayOf(1, 2, 3, 4, 5, 6)
        val recorder = IqWavRecorder.open(file, sampleRateHz = 2_400_000)
        recorder.write(payload, 0, payload.size)
        val stats = recorder.close()

        val bytes = readAll(file)
        assertEquals(44 + payload.size, bytes.size)
        assertEquals("RIFF", String(bytes, 0, 4, Charsets.US_ASCII))
        assertEquals(36L + payload.size, le32(bytes, 4))
        assertEquals("WAVE", String(bytes, 8, 4, Charsets.US_ASCII))
        assertEquals("fmt ", String(bytes, 12, 4, Charsets.US_ASCII))
        assertEquals(16L, le32(bytes, 16))
        assertEquals(1, le16(bytes, 20))          // PCM
        assertEquals(2, le16(bytes, 22))          // I/Q 两声道
        assertEquals(2_400_000L, le32(bytes, 24))
        assertEquals(4_800_000L, le32(bytes, 28)) // byteRate
        assertEquals(2, le16(bytes, 32))
        assertEquals(8, le16(bytes, 34))
        assertEquals("data", String(bytes, 36, 4, Charsets.US_ASCII))
        assertEquals(payload.size.toLong(), le32(bytes, 40))
        assertTrue(payload.contentEquals(bytes.copyOfRange(44, bytes.size)))

        assertEquals(payload.size.toLong(), stats.bytes)
        assertEquals(payload.size / 2.0 / 2_400_000.0, stats.seconds, 1e-12)
    }

    @Test
    fun oddByteCountGetsPadByteButDataSizeStaysExact() {
        val file = File(tempDir(), "odd.wav")
        val recorder = IqWavRecorder.open(file, sampleRateHz = 1_000)
        recorder.write(byteArrayOf(9, 8, 7), 0, 3)
        val stats = recorder.close()

        val bytes = readAll(file)
        assertEquals(44 + 4, bytes.size)          // 3 字节数据 + 1 字节对齐
        assertEquals(36L + 4, le32(bytes, 4))
        assertEquals(3L, le32(bytes, 40))
        assertEquals(3L, stats.bytes)
    }

    @Test
    fun closeIsIdempotentAndWriteAfterCloseFailsLoudly() {
        val file = File(tempDir(), "closed.wav")
        val recorder = IqWavRecorder.open(file, sampleRateHz = 1_000)
        recorder.write(ByteArray(4), 0, 4)
        val first = recorder.close()
        val second = recorder.close()
        assertEquals(first.bytes, second.bytes)
        assertEquals(44 + 4, readAll(file).size)

        try {
            recorder.write(ByteArray(2), 0, 2)
            fail("关闭后写入必须抛 IllegalStateException")
        } catch (expected: IllegalStateException) {
            assertTrue(expected.message?.contains("录制已停止") == true)
        }
    }

    @Test
    fun streamingWriteAcrossBuffersKeepsOrder() {
        val file = File(tempDir(), "stream.wav")
        val recorder = IqWavRecorder.open(file, sampleRateHz = 2_400_000)
        recorder.write(byteArrayOf(11, 12), 0, 2)
        recorder.write(byteArrayOf(0, 21, 22, 0), 1, 2)
        val stats = recorder.close()

        val bytes = readAll(file)
        assertEquals(4L, stats.bytes)
        assertTrue(byteArrayOf(11, 12, 21, 22).contentEquals(bytes.copyOfRange(44, 48)))
    }

    @Test
    fun limitWritesRemainderThenFailsForNextCaller() {
        val file = File(tempDir(), "capped.wav")
        val recorder = IqWavRecorder.open(file, sampleRateHz = 1_000, maxDataBytes = 4)
        try {
            recorder.write(ByteArray(6) { 127 }, 0, 6)
            fail("超过上限必须抛 IqRecordingLimitException")
        } catch (expected: IqRecordingLimitException) {
            assertTrue(expected.message?.contains("4 GiB") == true)
        }
        val stats = recorder.close()
        assertEquals(4L, stats.bytes)
        assertEquals(4L, le32(readAll(file), 40))
    }

    @Test
    fun fileNameCarriesRetuneAndUtcStamp() {
        val unixMs = Instant.parse("2026-11-29T12:34:56Z").toEpochMilli()
        assertEquals(
            "iq_145.800MHz_2400ksps_20261129T123456Z.wav",
            IqWavRecorder.fileName(145_800_000L, 2_400_000, unixMs),
        )
        assertEquals(
            "iq_137.500MHz_2048ksps_20261129T123456Z.wav",
            IqWavRecorder.fileName(137_500_000L, 2_048_000, unixMs),
        )
        assertEquals(
            "iq_100.000MHz_333.3ksps_20261129T123456Z.wav",
            IqWavRecorder.fileName(100_000_000L, 333_333, unixMs),
        )
    }

    private fun le16(bytes: ByteArray, at: Int): Int =
        (bytes[at].toInt() and 0xFF) or ((bytes[at + 1].toInt() and 0xFF) shl 8)
}
