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
 * * 满量程按最大频偏 [maxDeviationHz] 映射到 ±32767；超出直接削顶。
 * * 只做 NFM，不做去加重/静噪/立体声；AM/SSB 不在本类范围。
 * * 抽取会同时低通；音频带宽约为 `audioRateHz/2`，不适合宽带广播。
 */
class NfmDemodulator(
    val sampleRateHz: Int,
    requestedAudioHz: Int = 48_000,
    private val maxDeviationHz: Double = 5_000.0,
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

            val avgI = sumI / decimation
            val avgQ = sumQ / decimation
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
