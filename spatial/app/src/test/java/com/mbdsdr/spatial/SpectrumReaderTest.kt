package com.mbdsdr.spatial

import com.mbdsdr.spatial.dsp.SpectrumAnalyzer
import com.mbdsdr.spatial.net.RtlTcpException
import com.mbdsdr.spatial.sdr.SdrSession
import com.mbdsdr.spatial.sdr.readSpectrumLoop
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlinx.coroutines.runBlocking

/**
 * 离线确定性拼帧：短读、完整帧 TTL、时钟回退与无数据失败。
 *
 * 机制用例一律显式传 [timeoutMs]，不靠生产默认值；默认预算本身由末尾两例钉住
 * （必须容得下 12 s 的最坏授权续租，理由见 `SpectrumReader` 注释）。
 */
class SpectrumReaderTest {
    private class StopAfterFrame : Exception()

    private val frameBytes = SdrSession.DEFAULT_FFT_SIZE * 2
    private val timeoutMs = 10_000L
    private val timeoutMessage = "超过 ${timeoutMs / 1000} 秒未凑满频谱帧"

    @Test
    fun completeFrameFromShortReadsEmitsOneFrame() = runBlocking {
        val source = ByteArray(frameBytes) { (it * 37 + 11).toByte() }
        val chunkSizes = listOf(1, 17, 511, frameBytes - 529)
        val frames = mutableListOf<FloatArray>()
        var chunkIndex = 0
        var sourceOffset = 0

        val failure = runCatching {
            readSpectrumLoop(
                read = { buffer, offset, length ->
                    assertEquals(sourceOffset, offset)
                    val count = minOf(chunkSizes[chunkIndex], length)
                    source.copyInto(buffer, offset, sourceOffset, sourceOffset + count)
                    sourceOffset += count
                    chunkIndex++
                    count
                },
                onFrame = {
                    frames += it.copyOf()
                    throw StopAfterFrame()
                },
                frameTimeoutMs = timeoutMs,
                nowMs = { 0L },
            )
        }.exceptionOrNull()

        assertTrue(failure is StopAfterFrame)
        assertEquals(chunkSizes.size, chunkIndex)
        assertEquals(frameBytes, sourceOffset)
        assertEquals(1, frames.size)
        val iq = FloatArray(SdrSession.DEFAULT_FFT_SIZE * 2) { index ->
            val raw = source[index].toInt() and 0xFF
            (raw - 127.5f) / 128f
        }
        assertArrayEquals(
            SpectrumAnalyzer.magnitudeSpectrum(iq, SdrSession.DEFAULT_FFT_SIZE),
            frames.single(),
            0f,
        )
    }

    @Test
    fun iqHookReceivesEveryReadSliceInOrder() = runBlocking {
        val source = ByteArray(frameBytes) { (it * 13 + 5).toByte() }
        val chunkSizes = listOf(3, 250, frameBytes - 253)
        val recorded = mutableListOf<Byte>()
        var chunkIndex = 0
        var sourceOffset = 0

        val failure = runCatching {
            readSpectrumLoop(
                read = { buffer, offset, length ->
                    val count = minOf(chunkSizes[chunkIndex], length)
                    source.copyInto(buffer, offset, sourceOffset, sourceOffset + count)
                    sourceOffset += count
                    chunkIndex++
                    count
                },
                onFrame = { throw StopAfterFrame() },
                onIq = { buffer, offset, length ->
                    for (i in 0 until length) recorded += buffer[offset + i]
                },
                frameTimeoutMs = timeoutMs,
                nowMs = { 0L },
            )
        }.exceptionOrNull()

        assertTrue(failure is StopAfterFrame)
        assertTrue(source.contentEquals(recorded.toByteArray()))
    }

    @Test
    fun partialByteTrickleExceedsBudgetBeforeEmitting() = runBlocking {
        var elapsedMs = 0L
        var readCalls = 0
        var frameCalls = 0

        val failure = runCatching {
            readSpectrumLoop(
                read = { buffer, offset, _ ->
                    buffer[offset] = 64.toByte()
                    elapsedMs += 4_001L
                    readCalls++
                    1
                },
                onFrame = { frameCalls++ },
                frameTimeoutMs = timeoutMs,
                nowMs = { elapsedMs },
            )
        }.exceptionOrNull()

        assertTrue(failure is RtlTcpException)
        assertTrue(failure?.message?.contains(timeoutMessage) == true)
        assertEquals(3, readCalls)
        assertEquals(0, frameCalls)
    }

    @Test
    fun exactTtlMinusOneCompletesFrame() = runBlocking {
        var elapsedMs = 1_000L
        var readCalls = 0
        var frameCalls = 0

        val failure = runCatching {
            readSpectrumLoop(
                read = { buffer, offset, length ->
                    if (readCalls++ == 0) elapsedMs += timeoutMs - 1
                    buffer.fill(127.toByte(), offset, offset + length)
                    length
                },
                onFrame = {
                    frameCalls++
                    throw StopAfterFrame()
                },
                frameTimeoutMs = timeoutMs,
                nowMs = { elapsedMs },
            )
        }.exceptionOrNull()

        assertTrue(failure is StopAfterFrame)
        assertEquals(1, frameCalls)
        assertEquals(1, readCalls)
    }

    @Test
    fun ttlPlusOneFailsClosed() = runBlocking {
        var elapsedMs = 1_000L
        var frameCalls = 0

        val failure = runCatching {
            readSpectrumLoop(
                read = { buffer, offset, _ ->
                    buffer[offset] = 127.toByte()
                    elapsedMs += timeoutMs + 1
                    1
                },
                onFrame = { frameCalls++ },
                frameTimeoutMs = timeoutMs,
                nowMs = { elapsedMs },
            )
        }.exceptionOrNull()

        assertTrue(failure is RtlTcpException)
        assertTrue(failure?.message?.contains(timeoutMessage) == true)
        assertEquals(0, frameCalls)
    }

    @Test
    fun nonPositiveReadReportsNoData() = runBlocking {
        for (result in listOf(0, -1)) {
            var frameCalls = 0
            val failure = runCatching {
                readSpectrumLoop(
                    read = { _, _, _ -> result },
                    onFrame = { frameCalls++ },
                    frameTimeoutMs = timeoutMs,
                    nowMs = { 0L },
                )
            }.exceptionOrNull()

            assertTrue(failure is RtlTcpException)
            assertTrue(failure?.message?.contains("没有返回数据") == true)
            assertEquals(0, frameCalls)
        }
    }

    @Test
    fun clockRollbackFailsClosed() = runBlocking {
        var elapsedMs = 1_000L
        var frameCalls = 0

        val failure = runCatching {
            readSpectrumLoop(
                read = { buffer, offset, _ ->
                    buffer[offset] = 127.toByte()
                    elapsedMs--
                    1
                },
                onFrame = { frameCalls++ },
                frameTimeoutMs = timeoutMs,
                nowMs = { elapsedMs },
            )
        }.exceptionOrNull()

        assertTrue(failure is RtlTcpException)
        assertTrue(failure?.message?.contains(timeoutMessage) == true)
        assertEquals(0, frameCalls)
    }

    /**
     * 默认预算必须容得下一次「慢但成功」的授权续租。
     *
     * 续租（`SdrSession.readIq` → HTTP 连接 6 s + 读 6 s）就跑在 `read` 里面：
     * 默认预算若还是 10 s，一次 11 s 的续租会把健康会话按「拼帧超时」停掉，
     * 而真实原因（续租已成功）永远看不到。
     */
    @Test
    fun defaultBudgetToleratesElevenSecondRenewalInsideRead() = runBlocking {
        var elapsedMs = 0L
        var frameCalls = 0

        val failure = runCatching {
            readSpectrumLoop(
                read = { buffer, offset, length ->
                    elapsedMs += 11_000L      // 模拟续租耗时 11 s
                    buffer.fill(127.toByte(), offset, offset + length)
                    length
                },
                onFrame = {
                    frameCalls++
                    throw StopAfterFrame()
                },
                nowMs = { elapsedMs },
            )
        }.exceptionOrNull()

        assertTrue("11 s 续租后必须照常出帧，不能判成拼帧超时", failure is StopAfterFrame)
        assertEquals(1, frameCalls)
    }

    @Test
    fun defaultBudgetStillFailsPastFifteenSeconds() = runBlocking {
        var elapsedMs = 0L
        var frameCalls = 0

        val failure = runCatching {
            readSpectrumLoop(
                read = { buffer, offset, length ->
                    elapsedMs += 16_000L
                    buffer.fill(127.toByte(), offset, offset + length)
                    length
                },
                onFrame = { frameCalls++ },
                nowMs = { elapsedMs },
            )
        }.exceptionOrNull()

        assertTrue(failure is RtlTcpException)
        assertTrue(failure?.message?.contains("超过 15 秒未凑满频谱帧") == true)
        assertEquals(0, frameCalls)
    }
}
