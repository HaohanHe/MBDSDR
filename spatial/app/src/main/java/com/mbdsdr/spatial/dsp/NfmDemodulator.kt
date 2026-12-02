package com.mbdsdr.spatial.dsp

import kotlin.math.PI
import kotlin.math.atan2
import kotlin.math.roundToInt

/**
 * 窄带调频（NFM）解调：IQ8 → 单声道 16-bit PCM。
 *
 * * 先对复数 I/Q 做盒式抽取（2.4 Msps → 48 kHz 时抽取 50），再在低采样率上
 *   做相位差鉴频：`atan2(q·I' − i·Q', i·I' + q·Q')`。这样每秒只有 4.8 万次
 *   atan2，而不是 240 万次，头显 CPU 扛得住。
 * * 鉴频前加两级四阶巴特沃斯信道低通（默认 4.5 kHz，音频率的 45% 封顶），
 *   抑制邻道/带外强信号：合成验证里 +20 kHz 强干扰会把不滤波的鉴频器推到
 *   满幅（RMS 32767），加滤波后回到与无干扰相同的 4629。
 * * 信道低通带宽可配（[channelCutoffHz]）：语音/SSTV 用默认 4.5 kHz；
 *   NOAA APT 是 ±17 kHz 频偏、边带到 ±20 kHz，必须放宽到约 20 kHz，
 *   否则带内边带被削掉、只剩载波，AM 包络直接丢失。
 * * 满量程按最大频偏 [maxDeviationHz] 映射到 ±32767；超出直接削顶。
 * * 只做 NFM，不做去加重/静噪/立体声；AM/SSB 不在本类范围。
 * * 音频带宽受信道低通限制（约 4.5 kHz），不适合宽带广播。
 */
class NfmDemodulator(
    val sampleRateHz: Int,
    requestedAudioHz: Int = 48_000,
    private val maxDeviationHz: Double = 5_000.0,
    channelCutoffHz: Double? = null,
) : IqAudioDemodulator {
    init {
        require(sampleRateHz > 0) { "采样率必须为正：$sampleRateHz" }
        require(requestedAudioHz > 0) { "音频采样率必须为正：$requestedAudioHz" }
        require(maxDeviationHz > 0.0) { "最大频偏必须为正：$maxDeviationHz" }
    }

    /** 抽取倍数：由输入采样率与目标音频率四舍五入得到，至少 1。 */
    override val decimation: Int =
        maxOf(1, (sampleRateHz.toDouble() / requestedAudioHz).roundToInt())

    /** 实际输出音频采样率（输入率整除抽取倍数）。 */
    override val audioRateHz: Int = sampleRateHz / decimation

    private val scale = 32767.0 * audioRateHz / (2.0 * PI * maxDeviationHz)
    // 信道低通：必须宽于「频偏 + 音频带宽」，否则高偏频信号（如 APT ±17 kHz）
    // 的边带被削掉，只剩载波，包络信息随之丢失。默认按语音 4.5 kHz。
    private val channelCutoffHz = channelCutoffHz
        ?: minOf(4_500.0, audioRateHz * 0.45)
    private val filterI = ChannelLowPass(
        minOf(this.channelCutoffHz, audioRateHz * 0.45), audioRateHz,
    )
    private val filterQ = ChannelLowPass(
        minOf(this.channelCutoffHz, audioRateHz * 0.45), audioRateHz,
    )
    private var sumI = 0.0
    private var sumQ = 0.0
    private var bucket = 0
    private var prevI = 0.0
    private var prevQ = 0.0
    private var havePrev = false

    /**
     * 处理一段连续 IQ8（允许奇数字节，末尾半样本忽略），写入 [out]。
     * [out] 至少要有 `length / 2 / decimation + 1` 个位置，否则直接拒绝，
     * 避免静默丢样本。返回写入的采样数。
     */
    override fun processIq8(bytes: ByteArray, offset: Int, length: Int, out: ShortArray): Int {
        require(offset >= 0 && length >= 0 && offset + length <= bytes.size) {
            "IQ 片段越界：offset=$offset length=$length size=${bytes.size}"
        }
        val capacity = length / 2 / decimation + 1
        require(out.size >= capacity) {
            "音频输出缓冲太小：需要至少 $capacity，收到 ${out.size}"
        }
        var written = 0
        var p = offset
        val end = offset + length - 1
        while (p < end) {
            val i = ((bytes[p].toInt() and 0xFF) - 127.5) / 128.0
            val q = ((bytes[p + 1].toInt() and 0xFF) - 127.5) / 128.0
            p += 2
            sumI += i
            sumQ += q
            bucket++
            if (bucket < decimation) continue

            val avgI = filterI.process(sumI / decimation)
            val avgQ = filterQ.process(sumQ / decimation)
            sumI = 0.0
            sumQ = 0.0
            bucket = 0
            if (!havePrev) {
                prevI = avgI
                prevQ = avgQ
                havePrev = true
                continue
            }
            val cross = avgQ * prevI - avgI * prevQ
            val dot = avgI * prevI + avgQ * prevQ
            val phase = atan2(cross, dot)
            prevI = avgI
            prevQ = avgQ
            out[written++] = (phase * scale)
                .roundToInt()
                .coerceIn(Short.MIN_VALUE.toInt(), Short.MAX_VALUE.toInt())
                .toShort()
        }
        return written
    }
}

/**
 * 两级 RBJ 二阶低通（4 阶 Butterworth：Q=0.5412 / 1.3066）。
 * 只处理一维实数（I 或 Q 各一份），流式保存历史；用于 NFM 信道滤波。
 */
private class ChannelLowPass(cutoffHz: Double, sampleRateHz: Int) {
    private val stages = arrayOf(0.54119610, 1.30656296).map { q ->
        val w = 2.0 * PI * cutoffHz / sampleRateHz
        val alpha = kotlin.math.sin(w) / (2.0 * q)
        val cosW = kotlin.math.cos(w)
        val a0 = 1.0 + alpha
        doubleArrayOf(
            (1.0 - cosW) / 2.0 / a0,
            (1.0 - cosW) / a0,
            (1.0 - cosW) / 2.0 / a0,
            -2.0 * cosW / a0,
            (1.0 - alpha) / a0,
        )
    }
    private val x1 = DoubleArray(2)
    private val x2 = DoubleArray(2)
    private val y1 = DoubleArray(2)
    private val y2 = DoubleArray(2)

    fun process(input: Double): Double {
        var v = input
        for (s in stages.indices) {
            val c = stages[s]
            val y = c[0] * v + c[1] * x1[s] + c[2] * x2[s] - c[3] * y1[s] - c[4] * y2[s]
            x2[s] = x1[s]
            x1[s] = v
            y2[s] = y1[s]
            y1[s] = y
            v = y
        }
        return v
    }
}
