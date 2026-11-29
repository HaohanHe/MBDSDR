package com.mbdsdr.spatial.dsp

import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.roundToInt

/**
 * SSTV Robot 36 **灰度**解码（先只解亮度 Y，色度未合成）。
 *
 * 每行 150 ms：9 ms 1200 Hz 同步 → 3 ms 1500 Hz 门廊 → 88 ms 亮度
 * （1500 Hz=黑 … 2300 Hz=白，320 px）→ 4.5 ms 分隔 → 1.5 ms 门廊 →
 * 44 ms 色度（本类跳过）。解码靠「找同步 + 门廊」定位行首，再对每个像素
 * 取中心 26 个样点做过零插值估频；输出 320×240 的 ARGB 灰度图。
 *
 * 诚实边界：只认 Robot 36（VIS 8），只出灰度；黑电平/白电平按标准
 * 1500/2300 Hz 映射，未做斜率校准；像素边缘因 26 点窗跨界会有误差；
 * 只有合成编码验证，未接真实 SSTV 信号。
 */
class SstvRobot36Decoder(private val audioRateHz: Int = 48_000) {

    companion object {
        /** SSTV VIS 模式码：8 = Robot 36。 */
        const val VIS_CODE = 8

        const val WIDTH = 320
        const val HEIGHT = 240
        private const val Y_START_HZ = 1_500.0
        private const val Y_SPAN_HZ = 800.0
    }

    private val ms = (audioRateHz / 1000).coerceAtLeast(1)
    private val lineSamples = 150 * ms
    private val syncEnd = 9 * ms
    private val porchEnd = 12 * ms
    private val yEnd = 100 * ms

    private var buf = ShortArray(1 shl 16)
    private var size = 0

    /** 已解出的行数（0..240）。 */
    var rowsDecoded = 0
        private set

    /** 240 行全部解完；之后 [imageArgb] 完整。 */
    val complete: Boolean get() = rowsDecoded >= HEIGHT

    /** 320×240 灰度 ARGB；未解到的行为 0（透明/黑）。 */
    val imageArgb = IntArray(WIDTH * HEIGHT)

    /**
     * 追加 PCM；返回本次是否新解出至少一行。跨块状态保留，允许任意分块。
     * 识别不到同步时丢弃多余历史，只保留不到一行的尾部继续等。
     */
    fun push(samples: ShortArray, count: Int): Boolean {
        append(samples, count)
        var produced = false
        while (size >= lineSamples) {
            val offset = findLineStart()
            if (offset < 0) {
                val keep = lineSamples - 1
                if (size > keep) drop(size - keep)
                break
            }
            if (offset > 0) drop(offset)
            if (size < lineSamples) break
            if (!complete) {
                decodeRowInto(rowsDecoded)
                rowsDecoded++
                produced = true
            }
            drop(lineSamples)
        }
        return produced
    }

    fun reset() {
        size = 0
        rowsDecoded = 0
        imageArgb.fill(0)
    }

    private fun append(samples: ShortArray, count: Int) {
        if (size + count > buf.size) {
            var cap = buf.size
            while (cap < size + count) cap = cap shl 1
            buf = buf.copyOf(cap)
        }
        System.arraycopy(samples, 0, buf, size, count)
        size += count
    }

    private fun drop(n: Int) {
        if (n <= 0) return
        System.arraycopy(buf, n, buf, 0, size - n)
        size -= n
    }

    /**
     * 找行首：**锚定 1200 Hz → 1500 Hz 的跳变**（同步结束→门廊开始），
     * 行首 = 跳变点 − 9 ms。
     *
     * 不找「一段 1200 的开头」，是因为 VIS 停止位也是 1200：若从长 1200
     * 段的中间起算，会锁早几毫秒、把第一行的亮度采样整体前移。
     * 跳变是唯一的，锁点误差不超过 1 ms。
     *
     * 三重条件，缺一不可：
     * 1. 跳变前 3 ms 里 1200 压过 1500；
     * 2. 跳变后 3 ms 里 1500 压过 1200；
     * 3. 两个窗里的单频功率都占该窗总功率 20% 以上（纯单音约 50%）。
     * 第 3 条是给宽带噪声兜底的：白噪里某个 bin 偶然是另一个的 3 倍很常见，
     * 但它只占总功率的万分之几，冒充不了 SSTV 的连续单音。
     */
    private fun findLineStart(): Int {
        val win = 3 * ms
        var p = syncEnd
        while (p + win <= size) {
            val pre1200 = powerAt(p - win, win, 1_200.0)
            val pre1500 = powerAt(p - win, win, 1_500.0)
            if (pre1200 > 3.0 * pre1500 &&
                pre1200 > 0.2 * meanSquareAt(p - win, win)
            ) {
                val post1500 = powerAt(p, win, 1_500.0)
                val post1200 = powerAt(p, win, 1_200.0)
                if (post1500 > 2.5 * post1200 &&
                    post1500 > 0.2 * meanSquareAt(p, win)
                ) {
                    return p - syncEnd
                }
            }
            p += ms
        }
        return -1
    }

    private fun decodeRowInto(row: Int) {
        val span = yEnd - porchEnd
        val stepPx = span.toDouble() / WIDTH
        val window = 26
        val base = row * WIDTH
        for (p in 0 until WIDTH) {
            val center = porchEnd + (p + 0.5) * stepPx
            val lo = (center - window / 2).roundToInt()
                .coerceIn(porchEnd, yEnd - window)
            val freq = estimateFreq(lo, window)
            val value = ((freq - Y_START_HZ) / Y_SPAN_HZ * 255.0)
                .coerceIn(0.0, 255.0).roundToInt()
            imageArgb[base + p] = (0xFF shl 24) or (value shl 16) or (value shl 8) or value
        }
    }

    /** 过零插值估频：至少两个过零点时用首末零点间隔，否则退回计数近似。 */
    private fun estimateFreq(from: Int, length: Int): Double {
        var first = -1.0
        var last = -1.0
        var count = 0
        var prev = buf[from].toDouble()
        for (i in 1 until length) {
            val cur = buf[from + i].toDouble()
            if ((prev < 0 && cur >= 0) || (prev >= 0 && cur < 0)) {
                val frac = if (cur != prev) prev / (prev - cur) else 0.5
                val at = i - 1 + frac
                if (count == 0) first = at
                last = at
                count++
            }
            prev = cur
        }
        if (count >= 2 && last > first) {
            return (count - 1) * audioRateHz / (2.0 * (last - first))
        }
        val seconds = length.toDouble() / audioRateHz
        return (count + 1) / (2.0 * seconds)
    }

    /**
     * 单频点功率（Goertzel），按窗长平方归一化成幅度²，
     * 这样 9 ms 同步窗与 3 ms 门廊窗可以互相比较。
     */
    private fun powerAt(from: Int, length: Int, freqHz: Double): Double {
        if (length <= 0) return 0.0
        val coeff = 2.0 * cos(2.0 * PI * freqHz / audioRateHz)
        var s0 = 0.0
        var s1 = 0.0
        var s2 = 0.0
        for (i in 0 until length) {
            s0 = buf[from + i] / 32768.0 + coeff * s1 - s2
            s2 = s1
            s1 = s0
        }
        val raw = s1 * s1 + s2 * s2 - coeff * s1 * s2
        return raw / (length.toDouble() * length)
    }

    /** 窗内平均功率（归一化到 1.0 满幅），用来判断单频分量的占比。 */
    private fun meanSquareAt(from: Int, length: Int): Double {
        if (length <= 0) return 0.0
        var sum = 0.0
        for (i in 0 until length) {
            val v = buf[from + i] / 32768.0
            sum += v * v
        }
        return sum / length
    }
}
