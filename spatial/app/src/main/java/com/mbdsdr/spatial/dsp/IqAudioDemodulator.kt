package com.mbdsdr.spatial.dsp

/**
 * IQ8 → 单声道 16-bit 音频的流式解调器。
 *
 * 实现必须保持内部相位/滤波状态，允许调用方按任意字节片段连续喂入；
 * [processIq8] 不依赖 Android，可在 JVM 单测里直接验证。
 */
interface IqAudioDemodulator {
    /** 输入采样率 → 音频采样率的抽取倍数（至少 1）。 */
    val decimation: Int

    /** 实际输出音频采样率（输入率整除抽取倍数）。 */
    val audioRateHz: Int

    /** 处理一段连续 IQ8（允许奇数字节），返回写入 [out] 的采样数。 */
    fun processIq8(bytes: ByteArray, offset: Int, length: Int, out: ShortArray): Int
}

/** 界面只暴露三种解调；诚实起见不把 SSB/数字模式列进来。 */
enum class DemodMode { NFM, AM, WFM }
