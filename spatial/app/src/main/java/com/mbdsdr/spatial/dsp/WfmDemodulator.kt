package com.mbdsdr.spatial.dsp

import kotlin.math.PI
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.exp
import kotlin.math.roundToInt
import kotlin.math.sin

/**
 * 宽带调频（WFM，单声道）解调：IQ8 → 单声道 16-bit PCM。
 *
 * 与 NFM 的区别：广播频偏可达 75 kHz，必须先到约 240 kHz 中频再鉴频，
 * 不能直接抽到 48 kHz（会折叠立体声导频/副载波）。链路：
 *
 * 1. 盒式抽取到约 240 kHz 复数中频（2.4 M → 10）；
 * 2. 相位差鉴频，满量程按 75 kHz 频偏映射；
 * 3. 两级二阶低通（15 kHz）+ 5 倍抽取 → 约 48 kHz；
 * 4. 50 µs 去加重，再削顶。
 *
 * * 只解 L+R 单声道：不解 19 kHz 立体声导频、不解 RDS。
 * * 盒式抽取不是陡峭抗混叠滤波器；强邻频/镜像仍可能混进来，面板会写明。
 */
class WfmDemodulator(
    val sampleRateHz: Int,
    requestedAudioHz: Int = 48_000,
    maxDeviationHz: Double = 75_000.0,
    audioLowPassHz: Double = 15_000.0,
    deEmphasisSeconds: Double = 50e-6,
) : IqAudioDemodulator {
    init {
        require(sampleRateHz > 0) { "采样率必须为正：$sampleRateHz" }
        require(requestedAudioHz > 0) { "音频采样率必须为正：$requestedAudioHz" }
        require(maxDeviationHz > 0.0) { "最大频偏必须为正：$maxDeviationHz" }
        require(audioLowPassHz > 0.0) { "音频低通必须为正：$audioLowPassHz" }
        require(deEmphasisSeconds >= 0.0) { "去加重时间常数不能为负：$deEmphasisSeconds" }
    }

    private val stage1: Int =
        maxOf(1, (sampleRateHz.toDouble() / 240_000.0).roundToInt())
    private val stage2: Int =
        maxOf(1, (sampleRateHz.toDouble() / stage1 / requestedAudioHz).roundToInt())
    private val intermediateRateHz: Int = sampleRateHz / stage1

    override val decimation: Int = stage1 * stage2
    override val audioRateHz: Int = sampleRateHz / decimation

    private val discScale =
        32767.0 * intermediateRateHz / (2.0 * PI * maxDeviationHz)
    private val deEmphasisAlpha =
        if (deEmphasisSeconds > 0.0) {
            1.0 - exp(-1.0 / (audioRateHz * deEmphasisSeconds))
        } else {
            1.0
        }

    // 两级相同的 RBJ 低通（Q=0.707），合计约四阶。
    private val lp = LowPass(audioLowPassHz, intermediateRateHz.toDouble())
    private val lp2 = LowPass(audioLowPassHz, intermediateRateHz.toDouble())

    private var sumI = 0.0
    private var sumQ = 0.0
    private var count1 = 0
    private var prevI = 0.0
    private var prevQ = 0.0
    private var havePrev = false
    private var audioSum = 0.0
    private var count2 = 0
    private var deEmphasisY = 0.0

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
            count1++
            if (count1 < stage1) continue

            val avgI = sumI / stage1
            val avgQ = sumQ / stage1
            sumI = 0.0
            sumQ = 0.0
            count1 = 0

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

            val filtered = lp2.process(lp.process(phase * discScale))
            audioSum += filtered
            count2++
            if (count2 < stage2) continue

            val audio = audioSum / stage2
            audioSum = 0.0
            count2 = 0
            deEmphasisY += deEmphasisAlpha * (audio - deEmphasisY)
            out[written++] = deEmphasisY
                .roundToInt()
                .coerceIn(Short.MIN_VALUE.toInt(), Short.MAX_VALUE.toInt())
                .toShort()
        }
        return written
    }

    /** 直接型 II 二阶低通（RBJ cookbook）。 */
    private class LowPass(f0: Double, fs: Double) {
        private val b0: Double
        private val b1: Double
        private val b2: Double
        private val a1: Double
        private val a2: Double
        private var z1 = 0.0
        private var z2 = 0.0

        init {
            val w0 = 2.0 * PI * f0 / fs
            val cw = cos(w0)
            val alpha = sin(w0) / (2.0 * 0.70710678)
            val a0 = 1.0 + alpha
            b0 = (1.0 - cw) / 2.0 / a0
            b1 = (1.0 - cw) / a0
            b2 = (1.0 - cw) / 2.0 / a0
            a1 = -2.0 * cw / a0
            a2 = (1.0 - alpha) / a0
        }

        fun process(x: Double): Double {
            val y = b0 * x + z1
            z1 = b1 * x - a1 * y + z2
            z2 = b2 * x - a2 * y
            return y
        }
    }
}
