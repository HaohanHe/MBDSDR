package com.mbdsdr.spatial.dsp

import kotlin.math.PI
import kotlin.math.cos

/**
 * SSTV VIS 头识别：从 48 kHz 单声道 PCM 里认出「这是哪种 SSTV 模式」。
 *
 * 只做**识别**，不出图：VIS 是 SSTV 传输开头的模式握手（1900 Hz 引导 →
 * 1200 Hz 间隔 → 1900 Hz 引导 → 7 个数据位 + 偶校验 + 1200 Hz 停止位，
 * 每位 30 ms，1100 Hz=0 / 1300 Hz=1）。本类按 10 ms 窗做 Goertzel，
 * 用状态机走完握手；校验失败/中途跑偏一律回到起点，不猜模式。
 *
 * 诚实边界：纯音频域识别，不知道信号强弱；识别到 VIS 不等于能解出图像；
 * 参数按 48 kHz 计算，其它采样率请在构造时传入。
 */
class SstvVisDetector(private val audioRateHz: Int = 48_000) {

    /** 识别结果：VIS 码 + 友好名（未知码保留码值，不编造模式）。 */
    data class Hit(val code: Int, val modeName: String)

    private enum class State { LEADER1, BREAK, LEADER2, BITS }

    private val windowSamples = (audioRateHz / 100).coerceAtLeast(1) // 10 ms
    private val window = ShortArray(windowSamples)
    private var filled = 0

    private var state = State.LEADER1
    private var leader1Windows = 0
    private var leader2Windows = 0
    private var bitIndex = 0
    private var bitWindows = 0
    private var bitZeroVotes = 0
    private var bitOneVotes = 0
    private var bitInvalidVotes = 0
    private var dataBits = IntArray(7)
    private var parityBit = 0

    /**
     * 追加一段 PCM；返回本次恰好完成的 VIS 识别结果，否则 null。
     * 允许任意分块：内部按 10 ms 窗累积，跨块状态保留。
     */
    fun push(samples: ShortArray, count: Int): Hit? {
        var i = 0
        while (i < count) {
            val take = minOf(windowSamples - filled, count - i)
            System.arraycopy(samples, i, window, filled, take)
            filled += take
            i += take
            if (filled == windowSamples) {
                filled = 0
                processWindow(window)?.let { return it }
            }
        }
        return null
    }

    fun reset() {
        filled = 0
        state = State.LEADER1
        leader1Windows = 0
        leader2Windows = 0
        bitIndex = 0
        bitWindows = 0
        bitZeroVotes = 0
        bitOneVotes = 0
        bitInvalidVotes = 0
        dataBits = IntArray(7)
        parityBit = 0
    }

    private fun processWindow(w: ShortArray): Hit? {
        val p1900 = power(w, 1_900.0)
        val p1200 = power(w, 1_200.0)
        val p1100 = power(w, 1_100.0)
        val p1300 = power(w, 1_300.0)
        val leader = p1900 > 4.0 * maxOf(p1200, p1100, p1300)
        val sync = p1200 > 4.0 * maxOf(p1900, p1100, p1300)
        return when (state) {
            State.LEADER1 -> {
                if (leader) {
                    if (++leader1Windows >= 20) {
                        state = State.BREAK
                        leader1Windows = 0
                    }
                } else {
                    leader1Windows = 0
                }
                null
            }
            State.BREAK -> {
                when {
                    sync -> {
                        state = State.LEADER2
                        leader2Windows = 0
                    }
                    leader -> Unit // 第一段引导还在继续
                    else -> state = State.LEADER1
                }
                null
            }
            State.LEADER2 -> {
                if (leader) {
                    leader2Windows++
                } else if (leader2Windows >= 20) {
                    // 引导结束，这一窗已经是第 0 位的第一个 10 ms。
                    state = State.BITS
                    beginBits()
                    collectBitWindow(p1100, p1300)
                } else {
                    state = State.LEADER1
                }
                null
            }
            State.BITS -> {
                if (bitIndex < 8) {
                    if (!collectBitWindow(p1100, p1300)) {
                        state = State.LEADER1
                        return null
                    }
                    if (bitWindows == 3) {
                        val bit = resolveBit()
                        if (bit < 0) {
                            state = State.LEADER1
                            return null
                        }
                        if (bitIndex < 7) dataBits[bitIndex] = bit else parityBit = bit
                        bitIndex++
                        bitWindows = 0
                        bitZeroVotes = 0
                        bitOneVotes = 0
                        bitInvalidVotes = 0
                    }
                    null
                } else {
                    // 停止位：1200 Hz，3 窗里至少 2 窗同步音。
                    if (sync) bitOneVotes++ else bitInvalidVotes++
                    if (++bitWindows < 3) return null
                    val ok = bitOneVotes >= 2
                    val code = if (ok) finish() else -1
                    state = State.LEADER1
                    return if (code >= 0) Hit(code, modeName(code)) else null
                }
            }
        }
    }

    private fun beginBits() {
        bitIndex = 0
        bitWindows = 0
        bitZeroVotes = 0
        bitOneVotes = 0
        bitInvalidVotes = 0
        dataBits = IntArray(7)
        parityBit = 0
    }

    /** 记录一个 10 ms 窗的位判决；返回 false 表示本窗无法归类（交回起点）。 */
    private fun collectBitWindow(p1100: Double, p1300: Double): Boolean {
        when {
            p1100 > p1300 * 1.2 -> bitZeroVotes++
            p1300 > p1100 * 1.2 -> bitOneVotes++
            else -> bitInvalidVotes++
        }
        bitWindows++
        return bitInvalidVotes < bitWindows // 至少有一窗能归类
    }

    /** 3 窗多数票；平票或全无效返回 -1。 */
    private fun resolveBit(): Int = when {
        bitZeroVotes > bitOneVotes && bitZeroVotes >= 2 -> 0
        bitOneVotes > bitZeroVotes && bitOneVotes >= 2 -> 1
        else -> -1
    }

    /** 校验偶校验并拼出 VIS 码；失败返回 -1。 */
    private fun finish(): Int {
        var ones = 0
        var code = 0
        for (i in 0 until 7) {
            if (dataBits[i] != 0) ones++
            code = code or (dataBits[i] shl i)
        }
        if (ones % 2 != parityBit) return -1
        return code
    }

    /** 常见 SSTV 模式码；查不到就保留码值，不编造名字。 */
    private fun modeName(code: Int): String = when (code) {
        8 -> "Robot 36"
        12 -> "Robot 72"
        40 -> "Martin M2"
        44 -> "Martin M1"
        56 -> "Scottie 2"
        60 -> "Scottie 1"
        95 -> "PD120"
        96 -> "PD180"
        else -> "未知模式"
    }

    /** 单频点功率（Goertzel），输入是 10 ms 的 PCM 窗。 */
    private fun power(w: ShortArray, freqHz: Double): Double {
        val n = w.size
        val coeff = 2.0 * cos(2.0 * PI * freqHz / audioRateHz)
        var s0 = 0.0
        var s1 = 0.0
        var s2 = 0.0
        for (v in w) {
            s0 = v / 32768.0 + coeff * s1 - s2
            s2 = s1
            s1 = s0
        }
        return s1 * s1 + s2 * s2 - coeff * s1 * s2
    }
}
