package com.mbdsdr.spatial.sdr

import com.mbdsdr.spatial.net.RtlTcpProtocol
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlin.math.roundToLong

/**
 * SDR 面板的纯展示/输入逻辑（不碰 Compose/网络），便于 JVM 单测。
 */
object SdrFormat {

    /** 增益输入：留空/auto/自动＝AGC；手填 dB 换算成 0.1 dB；其余非法不猜。 */
    sealed class GainInput {
        object Auto : GainInput()
        data class Manual(val tenthDb: Int) : GainInput()
        object Invalid : GainInput()
    }

    /**
     * 解析增益输入（dB）：`""`/`auto`/`自动` → [GainInput.Auto]；
     * `0`–`49.6` → [GainInput.Manual]（0.1 dB 步进）；非法/越界 → [GainInput.Invalid]。
     */
    fun parseGainInput(text: String): GainInput {
        val raw = text.trim()
        if (raw.isEmpty() || raw.equals("auto", ignoreCase = true) || raw == "自动") {
            return GainInput.Auto
        }
        val db = raw.toDoubleOrNull() ?: return GainInput.Invalid
        if (!db.isFinite() || db < 0.0 ||
            db > RtlTcpProtocol.MAX_GAIN_TENTH_DB / 10.0
        ) {
            return GainInput.Invalid
        }
        return GainInput.Manual(Math.round(db * 10.0).toInt())
    }

    /**
     * 解析 PPM 校正：留空 → 0；整数且在 -1000–1000 → 值；其余 null（不猜）。
     */
    fun parsePpm(text: String): Int? {
        val raw = text.trim()
        if (raw.isEmpty()) return 0
        val ppm = raw.toIntOrNull() ?: return null
        if (ppm !in RtlTcpProtocol.MIN_PPM..RtlTcpProtocol.MAX_PPM) return null
        return ppm
    }

    /** 0.1 dB 单位 → 「自动」或「12.3 dB」。 */
    fun formatGainDb(tenthDb: Int?): String =
        tenthDb?.let { String.format(java.util.Locale.US, "%.1f dB", it / 10.0) } ?: "自动"

    /**
     * 把「MHz」输入解析成 Hz：允许 `145.8` / ` 145.800 ` / `24`。
     * 非法、非有限或超出 rtl_tcp 频率范围返回 null（不猜默认值）。
     */
    fun parseCenterHz(text: String): Long? {
        val raw = text.trim()
        if (raw.isEmpty()) return null
        val mhz = raw.toDoubleOrNull() ?: return null
        if (!mhz.isFinite() || mhz <= 0.0) return null
        val hz = Math.round(mhz * 1_000_000.0)
        if (hz < RtlTcpProtocol.MIN_FREQUENCY_HZ ||
            hz > RtlTcpProtocol.MAX_FREQUENCY_HZ
        ) {
            return null
        }
        return hz
    }

    /** Hz → 一行「xxxx.xxx MHz」。 */
    fun formatCenterMhz(hz: Long): String =
        String.format(java.util.Locale.US, "%.3f MHz", hz / 1_000_000.0)

    /**
     * 把幅度谱按峰值归一化到 [0,1] 供画柱；全零/非有限值都变 0。
     * 这不代表绝对功率，只是让画面可见。
     */
    fun normalizedBars(spectrum: FloatArray): FloatArray {
        var peak = 0f
        for (v in spectrum) {
            if (v.isFinite() && v > peak) peak = v
        }
        if (peak <= 1e-9f) return FloatArray(spectrum.size)
        return FloatArray(spectrum.size) { i ->
            val v = spectrum[i]
            if (!v.isFinite() || v <= 0f) 0f else (v / peak).coerceIn(0f, 1f)
        }
    }

    /** 跨度（±Hz）→「±1.200 MHz」；用于状态行说明频谱覆盖范围。 */
    fun formatSpanMhz(spanHz: Double): String =
        String.format(java.util.Locale.US, "±%.3f MHz", abs(spanHz) / 1_000_000.0)

    /**
     * 频谱画布横向比例（0=左端、0.5=中心、1=右端）→ 频率（Hz）。
     *
     * 频轴口径与 [SpectrumAnalyzer] 一致：左端 = 中心 − sr/2，右端 = 中心 + sr/2。
     * 比例非法/中心或采样率非正/结果超出 rtl_tcp 频率范围都返回 null，不夹到边界猜。
     */
    fun frequencyAtFraction(
        fraction: Double,
        centerHz: Long,
        sampleRateHz: Int,
    ): Long? {
        if (!fraction.isFinite() || fraction < 0.0 || fraction > 1.0) return null
        if (centerHz <= 0L || sampleRateHz <= 0) return null
        val hz = centerHz + (fraction - 0.5) * sampleRateHz
        if (hz < RtlTcpProtocol.MIN_FREQUENCY_HZ.toDouble() ||
            hz > RtlTcpProtocol.MAX_FREQUENCY_HZ.toDouble()
        ) {
            return null
        }
        return Math.round(hz)
    }

    /**
     * 录制时长 → 一行中文；用于停止后如实交代录了多久。
     * 非有限/负值写「—」，不猜时长。
     */
    fun formatDurationSeconds(seconds: Double): String {
        if (!seconds.isFinite() || seconds < 0.0) return "—"
        val total = seconds.roundToLong()
        return when {
            total < 60L -> String.format(java.util.Locale.US, "%.1f 秒", seconds)
            total < 3600L -> "${total / 60L} 分 ${String.format(java.util.Locale.US, "%02d", total % 60L)} 秒"
            else -> "${total / 3600L} 时 ${String.format(java.util.Locale.US, "%02d", (total % 3600L) / 60L)} 分"
        }
    }

    /** 文件大小 →「1.4 MB」；负值写「—」，按 1024 进制。 */
    fun formatBytes(bytes: Long): String {
        if (bytes < 0L) return "—"
        return if (bytes < 1024L * 1024L) {
            String.format(java.util.Locale.US, "%.1f KB", bytes / 1024.0)
        } else {
            String.format(java.util.Locale.US, "%.1f MB", bytes / (1024.0 * 1024.0))
        }
    }

    /**
     * 把任意长度 [values] 按列数做 max 抽取（窄峰不被抹平）；上采样时重复最近 bin。
     * [columns] <= 0 → 空数组；空输入 → 全 0（不画假数据）。
     */
    fun downsampleMax(values: FloatArray, columns: Int): FloatArray {
        if (columns <= 0) return FloatArray(0)
        if (values.isEmpty()) return FloatArray(columns)
        val n = values.size
        return FloatArray(columns) { i ->
            val start = (i.toLong() * n / columns).toInt()
            var end = ((i + 1).toLong() * n / columns).toInt()
            if (end <= start) end = start + 1
            var best = 0f
            for (j in start until minOf(end, n)) {
                val v = values[j]
                if (v.isFinite() && v > best) best = v
            }
            best
        }
    }

    /**
     * 瀑布配色：0 → 近黑蓝，0.35 → 深蓝，0.65 → 青，0.85 → 黄，1 → 白。
     * 非有限按 0；返回 ARGB。只是显示色阶，不是功率标定。
     */
    fun waterfallColor(level: Float): Int {
        val t = (if (level.isFinite()) level else 0f).coerceIn(0f, 1f)
        return when {
            t < 0.35f -> packLerp(0, 8, 20, 0, 64, 140, t / 0.35f)
            t < 0.65f -> packLerp(0, 64, 140, 0, 200, 220, (t - 0.35f) / 0.30f)
            t < 0.85f -> packLerp(0, 200, 220, 255, 220, 60, (t - 0.65f) / 0.20f)
            else -> packLerp(255, 220, 60, 255, 255, 255, (t - 0.85f) / 0.15f)
        }
    }

    private fun packLerp(
        r0: Int, g0: Int, b0: Int,
        r1: Int, g1: Int, b1: Int,
        f: Float,
    ): Int {
        val t = f.coerceIn(0f, 1f)
        val r = (r0 + (r1 - r0) * t).roundToInt().coerceIn(0, 255)
        val g = (g0 + (g1 - g0) * t).roundToInt().coerceIn(0, 255)
        val b = (b0 + (b1 - b0) * t).roundToInt().coerceIn(0, 255)
        return (0xFF shl 24) or (r shl 16) or (g shl 8) or b
    }

    /**
     * 相对 dB → 画柱高度 [0,1]：把 [floorDb, ceilDb] 线性映射到 [0,1]。
     *
     * null/非有限一律 0（空 bin 不画）；范围非法（ceil<=floor）时全 0。
     * 这是**显示映射**：不是功率标定，也不改变「相对幅度非 dBm」的口径。
     */
    /**
     * 峰-噪裕度（dB，相对幅度）：最强 bin ÷ 中位 bin，再取 20·log10。
     *
     * 只说明「这一帧里有没有明显高于本底的东西」，**不是 dBm、不是噪声系数**：
     * 中位数只是这一帧的显示用本底，未做校准/平均。中心 ±[dcHalfBins] 个 bin
     * 的 DC 伪峰不计入峰与中位数（N<64 的小数组不排除）。样本太少（非有限/
     * 非正被忽略后少于 8 个）或本底为 0 时返回 null，不硬凑一个数。
     */
    fun peakToNoiseDb(spectrum: FloatArray, dcHalfBins: Int = 2): Double? {
        if (spectrum.isEmpty()) return null
        val skip = dcBins(spectrum.size, dcHalfBins)
        val values = FloatArray(spectrum.size)
        var n = 0
        for (i in spectrum.indices) {
            if (skip != null && i in skip) continue
            val v = spectrum[i]
            if (v.isFinite() && v > 0f) values[n++] = v
        }
        if (n < 8) return null
        values.sort(0, n)
        val median = values[n / 2]
        val peak = values[n - 1]
        if (median <= 0f || peak <= 0f) return null
        return 20.0 * kotlin.math.log10(peak.toDouble() / median.toDouble())
    }

    fun decibelsToLevels(
        powersDb: List<Float?>,
        floorDb: Float = -100f,
        ceilDb: Float = 0f,
    ): FloatArray {
        if (ceilDb <= floorDb) return FloatArray(powersDb.size)
        val span = ceilDb - floorDb
        return FloatArray(powersDb.size) { i ->
            val v = powersDb[i]
            if (v == null || !v.isFinite()) 0f
            else ((v - floorDb) / span).coerceIn(0f, 1f)
        }
    }

    /**
     * 找局部峰值 bin：严格高于左右邻居，且不低于全局峰值的 [minRel] 倍。
     *
     * 返回按频率升序的 bin 索引（最多 [maxCount] 个，优先取幅度最高的）。
     * 中心 DC 窗口内的 bin 不算峰、也不参与邻居比较（N<64 的小数组不排除）。
     * 空/过短/全零/全非有限 → 空列表，不造峰。
     */
    fun peakBins(
        spectrum: FloatArray,
        maxCount: Int = 3,
        minRel: Float = 0.5f,
        dcHalfBins: Int = 2,
    ): List<Int> {
        if (spectrum.size < 3 || maxCount <= 0) return emptyList()
        val skip = dcBins(spectrum.size, dcHalfBins)
        var peak = 0f
        for (i in spectrum.indices) {
            if (skip != null && i in skip) continue
            val v = spectrum[i]
            if (v.isFinite() && v > peak) peak = v
        }
        if (peak <= 1e-9f) return emptyList()
        val threshold = peak * minRel.coerceIn(0f, 1f)
        val hits = mutableListOf<Int>()
        for (i in 1 until spectrum.size - 1) {
            if (skip != null && i in skip) continue
            val v = spectrum[i]
            if (!v.isFinite() || v < threshold) continue
            // DC 窗口内的邻居不参与比较；否则紧挨着 DC 的真实小峰永远赢不了。
            val left = if (skip != null && i - 1 in skip) 0f
            else spectrum[i - 1].takeIf { it.isFinite() } ?: 0f
            val right = if (skip != null && i + 1 in skip) 0f
            else spectrum[i + 1].takeIf { it.isFinite() } ?: 0f
            if (v > left && v > right) hits.add(i)
        }
        return hits.sortedByDescending { spectrum[it] }.take(maxCount).sorted()
    }

    /**
     * 最强峰的估算频率（Hz）：按「bin i 覆盖 [f0+i·sr/N, f0+(i+1)·sr/N)」取
     * bin 中心，f0 = 中心频率 − sr/2。无有效峰/参数非法返回 null。
     *
     * 这是从相对幅度谱估出来的，不是校准过的绝对功率/载波频率；
     * 中心 DC 窗口（默认 ±2 bin）的伪峰不参与（N<16 的小数组不排除）。
     */
    fun peakFrequencyHz(
        spectrum: FloatArray,
        centerHz: Long,
        sampleRateHz: Int,
        dcHalfBins: Int = 2,
    ): Double? {
        if (spectrum.isEmpty() || centerHz <= 0L || sampleRateHz <= 0) return null
        val skip = dcBins(spectrum.size, dcHalfBins)
        var bestIdx = -1
        var best = 0f
        for (i in spectrum.indices) {
            if (skip != null && i in skip) continue
            val v = spectrum[i]
            if (!v.isFinite() || v <= best) continue
            best = v
            bestIdx = i
        }
        if (bestIdx < 0 || best <= 1e-9f) return null
        val n = spectrum.size
        val frac = (bestIdx + 0.5) / n - 0.5
        return centerHz.toDouble() + frac * sampleRateHz
    }

    /**
     * RTL-SDR 零中频的 DC 尖峰落在谱中心（索引 N/2）：峰值检测/峰-噪把它当伪峰跳过，
     * 否则调到一个安静频点时「估算峰值」会一直报中心频率。
     *
     * 只在真实 FFT 尺度（N ≥ 64）生效；几 bin 的小数组（单测）不排除，免得把整条谱排空。
     * 返回需要跳过的闭区间，null 表示不排除。真实载波正好在中心 ±[halfBins] 个 bin
     * 内时会被一起跳过——这是已知代价，面板文案写「已忽略中心 DC 尖峰」。
     */
    private fun dcBins(n: Int, halfBins: Int): IntRange? {
        if (halfBins <= 0 || n < 64) return null
        val center = n / 2
        return (center - halfBins).coerceAtLeast(0)..(center + halfBins).coerceAtMost(n - 1)
    }
}
