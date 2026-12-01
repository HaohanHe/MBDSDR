package com.mbdsdr.spatial.dsp

import kotlin.math.PI
import kotlin.math.ceil
import kotlin.math.cos
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * NOAA POES APT 气象云图解码（A/B 双通道），依据 NOAA APT 公开格式与
 * 桌面参考 `mbdsdr_ai/noaa_apt_lite.py` 独立实现（同一条 DSP 链）：
 *
 * 1) 线性重采样到 12 480 Hz（=4160×3）。抗混叠靠上游 NFM 的 4.5 kHz
 *    信道低通；非 NFM 音频可能混叠，面板只在 NFM 下开放。
 * 2) 2400 Hz AM 副载波包络：`sqrt(prev²+cur²-2cosφ·prev·cur)/sinφ`。
 * 3) 视频低通到 2080 Hz（Kaiser 窗 sinc FIR，25 dB / 1 kHz 过渡带）。
 * 4) 抽取 3 倍到 4160 Hz（一像素一样本，2 行/秒）。
 * 5) 38 样本 ±1 同步方波做归一化互相关，锚定中间最强峰后按 2080 样点
 *    网格回溯/前推，锁定率 <0.6 或行数 <4 判「没有 APT」。
 * 6) 每行：sync 39 + space 47 + 图像 909 + 遥测 45，A/B 各 1040；
 *    取 A 偏移 86、B 偏移 1126，2%–98% 分位定标到 0..255。
 *
 * 输出 [Result.pixels] 是 A | 竖线 | B 的并排灰度 ARGB（宽 1820）。
 * 诚实边界：只有合成音频往返验证，没有真实 NOAA 音频；未做像素时钟
 * 微调（4160 固定）、未解遥测/温度、不做正北校正与地图投影；极性
 * 默认「亮=高幅度」，反相信号会整体反相。
 */
class AptDecoder(private val audioRateHz: Int) {

    companion object {
        const val VIDEO_RATE = 4_160
        const val WORK_RATE = 12_480
        const val SUBCARRIER_HZ = 2_400.0
        const val LINE_SAMPLES = 2_080
        const val SYNC_LEN = 39
        const val SPACE_LEN = 47
        const val IMAGE_LEN = 909
        const val TELEM_LEN = 45
        const val HALF = 1_040
        const val IMG_A_OFFSET = SYNC_LEN + SPACE_LEN
        const val IMG_B_OFFSET = HALF + IMG_A_OFFSET
        const val MIN_LINES = 4
        /** 并排预览：A | 2 px 分隔 | B。 */
        const val PREVIEW_WIDTH = IMAGE_LEN * 2 + 2

        private const val DEMOD_ATTEN_DB = 25.0
        private const val RESAMPLE_DELTA_HZ = 1_000.0
        private const val PEAK_THRESHOLD = 4.0
        private const val ANCHOR_THRESHOLD = 5.0
        private const val LOCK_MIN = 0.6

        /** 38 样本同步 guard：2 个 -1 开头 + 7 个完整周期 + 8 个 -1 尾。 */
        private val SYNC_GUARD = doubleArrayOf(
            -1.0, -1.0, -1.0, -1.0, 1.0, 1.0, -1.0, -1.0, 1.0, 1.0,
            -1.0, -1.0, 1.0, 1.0, -1.0, -1.0, 1.0, 1.0, -1.0, -1.0,
            1.0, 1.0, -1.0, -1.0, 1.0, 1.0, -1.0, -1.0, 1.0, 1.0,
            -1.0, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0, -1.0,
        )
    }

    /**
     * 解码一段单声道 PCM（16-bit）。
     *
     * [pixels] 只在 [present] 时有效；[channelA]/[channelB] 为逐行 0..255，
     * 供测试与后续增强使用。
     */
    data class Result(
        val present: Boolean,
        val reason: String?,
        val lines: Int,
        val lockRatio: Double,
        val width: Int,
        val height: Int,
        val pixels: IntArray,
        val channelA: Array<IntArray>,
        val channelB: Array<IntArray>,
    )

    fun decode(pcm: ShortArray, count: Int): Result {
        val seconds = count.toDouble() / audioRateHz
        if (seconds < 0.5 * MIN_LINES) {
            return empty("too_short", 0, 0.0)
        }
        var work = resample(pcm, count)
        var mean = 0.0
        for (v in work) mean += v
        mean /= work.size
        for (i in work.indices) work[i] -= mean

        var video = amEnvelope(work)
        val hLp = designLowpass(
            VIDEO_RATE / 2.0, WORK_RATE.toDouble(), DEMOD_ATTEN_DB, RESAMPLE_DELTA_HZ,
        )
        video = filterSame(video, hLp)
        // 12480 / 4160 = 3，抽取即一像素一样本。
        val v = DoubleArray(video.size / 3) { video[it * 3] }

        val sync = findLineStarts(v)
        val starts = sync.first
        val lockRatio = sync.second
        if (starts.size < MIN_LINES || lockRatio < LOCK_MIN) {
            return empty("no_sync", starts.size, lockRatio)
        }

        val rowsA = ArrayList<IntArray>(starts.size)
        val rowsB = ArrayList<IntArray>(starts.size)
        for (s in starts) {
            if (s < 0 || s + LINE_SAMPLES > v.size) continue
            val a = IntArray(IMAGE_LEN)
            val b = IntArray(IMAGE_LEN)
            for (p in 0 until IMAGE_LEN) {
                a[p] = gray(v[s + IMG_A_OFFSET + p])
                b[p] = gray(v[s + IMG_B_OFFSET + p])
            }
            rowsA.add(a)
            rowsB.add(b)
        }
        if (rowsA.size < MIN_LINES) {
            return empty("too_few_lines", rowsA.size, lockRatio)
        }

        val channelA = scalePercentile(rowsA)
        val channelB = scalePercentile(rowsB)
        val height = minOf(channelA.size, channelB.size)
        val pixels = IntArray(PREVIEW_WIDTH * height)
        for (r in 0 until height) {
            val base = r * PREVIEW_WIDTH
            for (p in 0 until IMAGE_LEN) {
                val ga = channelA[r][p]
                pixels[base + p] = argb(ga)
                val gb = channelB[r][p]
                pixels[base + IMAGE_LEN + 2 + p] = argb(gb)
            }
            pixels[base + IMAGE_LEN] = 0xFF59E3FF.toInt()
            pixels[base + IMAGE_LEN + 1] = 0xFF59E3FF.toInt()
        }
        return Result(
            present = true,
            reason = null,
            lines = height,
            lockRatio = lockRatio,
            width = PREVIEW_WIDTH,
            height = height,
            pixels = pixels,
            channelA = channelA,
            channelB = channelB,
        )
    }

    private fun empty(reason: String, lines: Int, lock: Double) = Result(
        present = false,
        reason = reason,
        lines = lines,
        lockRatio = lock,
        width = PREVIEW_WIDTH,
        height = 0,
        pixels = IntArray(0),
        channelA = emptyArray(),
        channelB = emptyArray(),
    )

    private fun argb(gray: Int): Int =
        (0xFF shl 24) or (gray shl 16) or (gray shl 8) or gray

    private fun gray(value: Double): Int =
        (value * 255.0).coerceIn(0.0, 255.0).roundToInt()

    /** 线性插值重采样到 [WORK_RATE]，返回 -1..1 量纲的 double。 */
    private fun resample(src: ShortArray, count: Int): DoubleArray {
        val outCount = (count.toDouble() * WORK_RATE / audioRateHz).roundToInt()
        val out = DoubleArray(outCount)
        if (outCount == 0) return out
        val step = audioRateHz.toDouble() / WORK_RATE
        for (i in 0 until outCount) {
            val pos = i * step
            val i0 = pos.toInt().coerceIn(0, count - 1)
            val i1 = (i0 + 1).coerceAtMost(count - 1)
            val frac = pos - i0
            out[i] = (src[i0] * (1.0 - frac) + src[i1] * frac) / 32_768.0
        }
        return out
    }

    /** 两采样鉴别器：对 2400 Hz 调幅信号输出慢变包络。 */
    private fun amEnvelope(x: DoubleArray): DoubleArray {
        val phi = 2.0 * PI * SUBCARRIER_HZ / WORK_RATE
        val cosPhi2 = 2.0 * cos(phi)
        val sinPhi = sin(phi)
        val out = DoubleArray(x.size)
        for (i in x.indices) {
            val prev = if (i == 0) x[0] else x[i - 1]
            val cur = x[i]
            val v = prev * prev + cur * cur - cosPhi2 * prev * cur
            out[i] = sqrt(maxOf(v, 0.0)) / sinPhi
        }
        if (out.size > 1) out[0] = out[1]
        return out
    }

    /** 归一化互相关找行同步，返回 (行首样点位置, 锁定率)。 */
    private fun findLineStarts(v: DoubleArray): Pair<IntArray, Double> {
        val n = v.size
        if (n < LINE_SAMPLES) return Pair(IntArray(0), 0.0)
        var mean = 0.0
        for (t in v) mean += t
        mean /= n
        var varSum = 0.0
        for (t in v) {
            val d = t - mean
            varSum += d * d
        }
        val std = sqrt(varSum / n) + 1e-12
        val half = SYNC_GUARD.size / 2
        val tpl = SYNC_GUARD.copyOf()
        var tplMean = 0.0
        for (t in tpl) tplMean += t
        tplMean /= tpl.size
        var tplNorm = 0.0
        for (i in tpl.indices) {
            tpl[i] -= tplMean
            tplNorm += tpl[i] * tpl[i]
        }
        tplNorm = sqrt(tplNorm) + 1e-12
        for (i in tpl.indices) tpl[i] /= tplNorm

        val corr = DoubleArray(n)
        for (i in 0 until n) {
            var acc = 0.0
            for (j in tpl.indices) {
                val idx = i + j - half
                if (idx in 0 until n) acc += ((v[idx] - mean) / std) * tpl[j]
            }
            corr[i] = acc
        }

        val peaks = ArrayList<Int>()
        var i = 1
        while (i < n - 1) {
            if (corr[i] >= PEAK_THRESHOLD &&
                corr[i] >= corr[i - 1] && corr[i] > corr[i + 1]
            ) {
                if (peaks.isEmpty() || i - peaks.last() >= (LINE_SAMPLES * 0.8).toInt()) {
                    peaks.add(i)
                } else if (corr[i] > corr[peaks.last()]) {
                    peaks[peaks.size - 1] = i
                }
            }
            i++
        }
        if (peaks.isEmpty()) return Pair(IntArray(0), 0.0)

        val midLo = (n * 0.15).toInt()
        val midHi = (n * 0.85).toInt()
        var anchor = -1
        var anchorCorr = 0.0
        for (p in peaks) {
            if (p < midLo || p > midHi) continue
            if (corr[p] > anchorCorr) {
                anchorCorr = corr[p]
                anchor = p
            }
        }
        if (anchor < 0) {
            for (p in peaks) {
                if (corr[p] > anchorCorr) {
                    anchorCorr = corr[p]
                    anchor = p
                }
            }
        }
        if (anchor < 0 || anchorCorr < ANCHOR_THRESHOLD) return Pair(IntArray(0), 0.0)

        val maxK = n / LINE_SAMPLES + 2
        val centers = ArrayList<Int>()
        var expected = 0
        var cleanLocked = 0
        for (k in -maxK..maxK) {
            val c0 = anchor + k * LINE_SAMPLES
            val lo = c0 - 20
            val hi = c0 + 20
            if (lo < 0 || hi >= n) continue
            var best = -1
            var bestCorr = 0.0
            for (j in lo..hi) {
                if (corr[j] > bestCorr) {
                    bestCorr = corr[j]
                    best = j
                }
            }
            val start = c0 - half
            val clean = start - LINE_SAMPLES >= 0 && start + 2 * LINE_SAMPLES <= n
            if (clean) expected++
            if (best >= 0 && bestCorr >= PEAK_THRESHOLD) {
                centers.add(best)
                if (clean) cleanLocked++
            }
        }
        val lock = if (expected == 0) 0.0 else cleanLocked.toDouble() / expected
        val starts = centers.map { it - half }.distinct().sorted()
        // APT 每行有两个完全相同的 sync（A/B），互相关无法区分 A/B 相位。
        // 若锚点落在 B sync，A/B 通道会被交换，且 B 通道相对 A 错一行。
        // 定相规则（与 Python 自检同口径）：两个候选相位里取「离录制开头
        // 最近的 sync」——行首位置更小的那个，不随中间最强峰落点漂移。
        var phased = starts
        if (phased.isNotEmpty()) {
            val sameFirst = phased.firstOrNull { it >= 0 }
            val alt = phased.map { it - LINE_SAMPLES / 2 }.filter { it >= 0 }.sorted()
            if (alt.isNotEmpty() &&
                (sameFirst == null || alt.first() < sameFirst)
            ) {
                phased = alt
            }
        }
        return Pair(
            phased.filter { it >= 0 && it + LINE_SAMPLES <= n }.toIntArray(),
            lock,
        )
    }

    /** 2%–98% 分位定标到 0..255。 */
    private fun scalePercentile(rows: ArrayList<IntArray>): Array<IntArray> {
        val total = rows.size * IMAGE_LEN
        val flat = IntArray(total)
        var at = 0
        for (row in rows) {
            System.arraycopy(row, 0, flat, at, IMAGE_LEN)
            at += IMAGE_LEN
        }
        val sorted = flat.clone()
        sorted.sort()
        val lo = sorted[((total - 1) * 0.02).toInt()]
        val hi = sorted[((total - 1) * 0.98).toInt()]
        val span = (hi - lo).coerceAtLeast(1)
        return Array(rows.size) { r ->
            val row = rows[r]
            IntArray(IMAGE_LEN) { p ->
                (((row[p] - lo).toDouble() / span) * 255.0).coerceIn(0.0, 255.0).roundToInt()
            }
        }
    }

    /** Kaiser 窗 sinc 低通，长度与 beta 用标准公式（与参考实现同口径）。 */
    private fun designLowpass(
        cutoffHz: Double,
        fs: Double,
        attenDb: Double,
        deltaHz: Double,
    ): DoubleArray {
        val nyq = fs / 2.0
        val cutoff = cutoffHz / nyq
        val deltaW = deltaHz / nyq
        var length = ceil((attenDb - 8.0) / (2.285 * PI * deltaW)).toInt() + 1
        if (length % 2 == 0) length++
        length = maxOf(length, 11)
        val beta = when {
            attenDb > 50.0 -> 0.1102 * (attenDb - 8.7)
            attenDb < 21.0 -> 0.0
            else -> 0.5842 * Math.pow(attenDb - 21.0, 0.4) + 0.07886 * (attenDb - 21.0)
        }
        val mid = (length - 1) / 2.0
        val h = DoubleArray(length)
        var sum = 0.0
        val i0Beta = besselI0(beta)
        for (i in 0 until length) {
            val t = i - mid
            val sinc = if (t == 0.0) cutoff else sin(PI * t * cutoff) / (PI * t)
            val ratio = if (mid == 0.0) 0.0 else t / mid
            val win = besselI0(beta * sqrt(maxOf(0.0, 1.0 - ratio * ratio))) / i0Beta
            h[i] = sinc * win
            sum += h[i]
        }
        for (i in h.indices) h[i] /= sum
        return h
    }

    private fun besselI0(x: Double): Double {
        var sum = 1.0
        var term = 1.0
        val q = x * x / 4.0
        var k = 1
        while (k <= 200) {
            term *= q / (k.toDouble() * k)
            sum += term
            if (term < sum * 1e-12) break
            k++
        }
        return sum
    }

    /** FIR 卷积（"same" 长度，零填充边界）。 */
    private fun filterSame(x: DoubleArray, h: DoubleArray): DoubleArray {
        val out = DoubleArray(x.size)
        val half = h.size / 2
        for (i in x.indices) {
            var acc = 0.0
            val lo = maxOf(0, i - half)
            val hi = minOf(x.size - 1, i + h.size - 1 - half)
            for (j in lo..hi) acc += x[j] * h[i - j + half]
            out[i] = acc
        }
        return out
    }
}
