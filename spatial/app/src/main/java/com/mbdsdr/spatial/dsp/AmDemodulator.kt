package com.mbdsdr.spatial.dsp

import kotlin.math.PI
import kotlin.math.exp
import kotlin.math.hypot
import kotlin.math.roundToInt

/**
 * 调幅（AM）解调：IQ8 → 单声道 16-bit PCM，用于航空波段等 AM 话音。
 *
 * * 与 NFM 一样先对复数 I/Q 做盒式抽取（2.4 Msps → 48 kHz 抽取 50），
 *   再取包络 `hypot(i, q)`。
 * * 用一阶高通（约 20 Hz）去掉载波直流，再按「满调制 AC ≈ 0.5」映射到 ±32767；
 *   不这样做会把载波当成巨大直流，听感里全是嗡声。
 * * 只做 AM；没有 AGC、静噪、SSB。
 */
class AmDemodulator(
    val sampleRateHz: Int,
    requestedAudioHz: Int = 48_000,
    private val dcCutoffHz: Double = 20.0,
) : IqAudioDemodulator {
    init {
        require(sampleRateHz > 0) { "采样率必须为正：$sampleRateHz" }
        require(requestedAudioHz > 0) { "音频采样率必须为正：$requestedAudioHz" }
        require(dcCutoffHz > 0.0) { "高通截止必须为正：$dcCutoffHz" }
    }

    override val decimation: Int =
        maxOf(1, (sampleRateHz.toDouble() / requestedAudioHz).roundToInt())
    override val audioRateHz: Int = sampleRateHz / decimation

    private val gain = 2.0 * 32767.0
    private val dcAlpha = 1.0 - exp(-2.0 * PI * dcCutoffHz / audioRateHz)
    private var sumI = 0.0
    private var sumQ = 0.0
    private var bucket = 0
    private var dc = 0.0
    private var dcReady = false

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
            val envelope = hypot(avgI, avgQ)
            if (!dcReady) {
                dc = envelope
                dcReady = true
                continue
            }
            dc += dcAlpha * (envelope - dc)
            out[written++] = ((envelope - dc) * gain)
                .roundToInt()
                .coerceIn(Short.MIN_VALUE.toInt(), Short.MAX_VALUE.toInt())
                .toShort()
        }
        return written
    }
}
