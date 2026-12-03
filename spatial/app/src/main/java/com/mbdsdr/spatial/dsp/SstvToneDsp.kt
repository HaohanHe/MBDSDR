package com.mbdsdr.spatial.dsp

import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.roundToInt

/**
 * SSTV 单音行解码共用的纯数值工具（Robot 36 / Robot 72 共用）：
 * 过零插值瞬时频率、按像素时钟取窗均值、Goertzel 单频功率、YCbCr→ARGB。
 * 与桌面参考 `mbdsdr_ai/sstv_decoder.py` 的 `_instantaneous_frequency` /
 * `_freq_to_pixel_series` / `_ycbcr_to_rgb` 同口径。
 */
internal object SstvToneDsp {
    /** 亮度/色差黑电平与跨度：1500 Hz=0，2300 Hz=255。 */
    const val BLACK_HZ = 1_500.0
    const val SPAN_HZ = 800.0

    /**
     * 逐样点瞬时频率：去直流后找符号跳变，线性插值出过零位置，
     * 相邻两个过零点（半个周期）之间的样点填同一频率；首末之外保持 1500 Hz。
     */
    fun instantaneousFreq(
        buf: ShortArray,
        from: Int,
        length: Int,
        audioRateHz: Int,
    ): FloatArray {
        val fr = FloatArray(length) { BLACK_HZ.toFloat() }
        if (length < 4) return fr
        var mean = 0.0
        for (i in 0 until length) mean += buf[from + i]
        mean /= length
        val positions = DoubleArray(length / 4 + 2)
        var crossings = 0
        var prev = buf[from] - mean
        var prevPositive = prev >= 0.0
        for (i in 1 until length) {
            val cur = buf[from + i] - mean
            val positive = cur >= 0.0
            if (positive != prevPositive) {
                val frac = if (cur != prev) prev / (prev - cur) else 0.0
                if (crossings < positions.size) positions[crossings++] = i - 1 + frac
                prevPositive = positive
            }
            prev = cur
        }
        for (k in 0 until crossings - 1) {
            val a = positions[k]
            val b = positions[k + 1]
            if (b <= a) continue
            val freq = (audioRateHz / (2.0 * (b - a))).toFloat()
            val start = a.toInt().coerceIn(0, length - 1)
            val end = b.toInt().coerceIn(start + 1, length)
            for (i in start until end) fr[i] = freq
        }
        return fr
    }

    /** 按像素时钟取每像素中心 ±40% 像素窗的瞬时频率均值，映射到 0..255。 */
    fun pixelSeries(
        freq: FloatArray,
        pixelSamples: Double,
        width: Int,
        out: IntArray = IntArray(width),
    ): IntArray {
        val half = (pixelSamples * 0.4).roundToInt().coerceAtLeast(1)
        for (p in 0 until width) {
            val center = ((p + 0.5) * pixelSamples).roundToInt()
            val a = (center - half).coerceIn(0, freq.size - 1)
            val b = (center + half + 1).coerceIn(a + 1, freq.size)
            var sum = 0.0
            for (i in a until b) sum += freq[i]
            val meanF = sum / (b - a)
            out[p] = ((meanF - BLACK_HZ) / SPAN_HZ * 255.0)
                .coerceIn(0.0, 255.0).roundToInt()
        }
        return out
    }

    /**
     * 单频点功率（Goertzel），按窗长平方归一化成幅度²，
     * 这样 9 ms 同步窗与 3 ms 门廊窗可以互相比较。
     */
    fun powerAt(
        buf: ShortArray,
        from: Int,
        length: Int,
        freqHz: Double,
        audioRateHz: Int,
    ): Double {
        if (length <= 0) return 0.0
        val coeff = 2.0 * cos(2.0 * PI * freqHz / audioRateHz)
        var s0 = 0.0
        var s1 = 0.0
        var s2 = 0.0
        for (i in 0 until length) {
            s0 = buf[from + i] / 32_768.0 + coeff * s1 - s2
            s2 = s1
            s1 = s0
        }
        val raw = s1 * s1 + s2 * s2 - coeff * s1 * s2
        return raw / (length.toDouble() * length)
    }

    /** 窗内平均功率（归一化到 1.0 满幅），用来判断单频分量的占比。 */
    fun meanSquareAt(buf: ShortArray, from: Int, length: Int): Double {
        if (length <= 0) return 0.0
        var sum = 0.0
        for (i in 0 until length) {
            val v = buf[from + i] / 32_768.0
            sum += v * v
        }
        return sum / length
    }

    /**
     * BT.601 全范围 YCbCr→ARGB（与桌面参考 `_ycbcr_to_rgb` 同口径）。
     * [cb]/[cr] 是已做全帧直流恢复的 0..255（128=中性）。
     */
    fun ycbcrToArgb(y: Int, cb: Double, cr: Double): Int {
        val yy = y.toDouble()
        val cbv = cb - 128.0
        val crv = cr - 128.0
        val red = (yy + 1.402 * crv).coerceIn(0.0, 255.0).roundToInt()
        val green = (yy - 0.344136 * cbv - 0.714136 * crv)
            .coerceIn(0.0, 255.0).roundToInt()
        val blue = (yy + 1.772 * cbv).coerceIn(0.0, 255.0).roundToInt()
        return (0xFF shl 24) or (red shl 16) or (green shl 8) or blue
    }
}
