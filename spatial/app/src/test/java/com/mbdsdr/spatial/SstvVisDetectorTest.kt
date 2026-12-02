package com.mbdsdr.spatial

import com.mbdsdr.spatial.dsp.SstvVisDetector
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import kotlin.math.PI
import kotlin.math.roundToInt
import kotlin.math.sin

/** SSTV VIS 头识别：用合成握手验证位序、偶校验、停止位与分块流式。 */
class SstvVisDetectorTest {

    private val rate = 48_000

    private fun tone(ms: Int, hz: Double, amp: Double = 8_000.0): ShortArray {
        val n = rate * ms / 1000
        return ShortArray(n) { i ->
            (amp * sin(2.0 * PI * hz * i / rate)).roundToInt().toShort()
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

    /** 生成一段标准 VIS：引导→间隔→引导→7 位→偶校验→停止位。 */
    private fun vis(
        code: Int,
        parityOverride: Int? = null,
        stopHz: Double = 1_200.0,
        preRoll: Boolean = false,
    ): ShortArray {
        val parts = mutableListOf<ShortArray>()
        if (preRoll) parts += tone(200, 1_000.0)
        parts += tone(300, 1_900.0)
        parts += tone(10, 1_200.0)
        parts += tone(300, 1_900.0)
        val bits = IntArray(7) { (code shr it) and 1 }
        for (b in bits) parts += tone(30, if (b == 1) 1_300.0 else 1_100.0)
        val parity = parityOverride ?: (bits.sum() % 2)
        parts += tone(30, if (parity == 1) 1_300.0 else 1_100.0)
        parts += tone(30, stopHz)
        return concat(parts)
    }

    @Test
    fun detectsRobot36VisAfterPreRoll() {
        val data = vis(8, preRoll = true)
        val hit = SstvVisDetector(rate).push(data, data.size)
        assertEquals(8, hit?.code)
        assertEquals("Robot 36", hit?.modeName)
    }

    @Test
    fun detectsRobot72VisCode() {
        val data = vis(12)
        val hit = SstvVisDetector(rate).push(data, data.size)
        assertEquals(12, hit?.code)
        assertEquals("Robot 72", hit?.modeName)
    }

    @Test
    fun unknownCodeKeepsRawValueWithoutInventingMode() {
        val detector = SstvVisDetector(rate)
        val data = vis(77)
        val hit = detector.push(data, data.size)
        assertEquals(77, hit?.code)
        assertEquals("未知模式", hit?.modeName)
    }

    @Test
    fun badParityOrMissingStopBitIsRejected() {
        val badParity = vis(8, parityOverride = (8.countOneBits() + 1) % 2)
        // code 8 的 7 位里只有 1 个 1 → 正确偶校验位是 1；这里改成相反值。
        assertNull(SstvVisDetector(rate).push(badParity, badParity.size))

        val noStop = vis(8, stopHz = 1_000.0)
        assertNull(SstvVisDetector(rate).push(noStop, noStop.size))
    }

    @Test
    fun noiseAloneDoesNotTriggerVis() {
        val noise = ShortArray(rate / 2) { i ->
            ((i * 37 % 200) - 100).toShort()
        }
        assertNull(SstvVisDetector(rate).push(noise, noise.size))
    }

    @Test
    fun arbitraryChunkSplitsKeepDetection() {
        val data = vis(95)
        val detector = SstvVisDetector(rate)
        var hit: SstvVisDetector.Hit? = null
        var at = 0
        while (at < data.size && hit == null) {
            val n = minOf(137, data.size - at)
            val chunk = data.copyOfRange(at, at + n)
            hit = detector.push(chunk, chunk.size)
            at += n
        }
        assertEquals(95, hit?.code)
        assertEquals("PD120", hit?.modeName)
    }
}
