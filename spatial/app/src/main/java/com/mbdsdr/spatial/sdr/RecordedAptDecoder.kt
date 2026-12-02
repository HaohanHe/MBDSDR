package com.mbdsdr.spatial.sdr

import com.mbdsdr.spatial.dsp.AptDecoder
import java.io.File

/**
 * 离线 APT：录制的 IQ8 WAV → NFM（**±17 kHz** 频偏）→ 2400 Hz AM → A/B 云图。
 *
 * NOAA APT 的频偏约 ±17 kHz，不能用语音/SSTV 的 5 kHz 档：5 kHz 档会把
 * 解调输出削顶，2400 Hz 副载波的幅度包络随之丢失，看到的只是方波。
 * 同时 I/Q 信道低通必须放宽到约 20 kHz——4.5 kHz 语音滤波会把 17 kHz
 * 偏频的边带削掉、只剩载波，包络同样消失。桌面参考
 * `tools/onboarding/onboard.py` 的 APT 路径同样用 17 kHz。
 *
 * 诚实边界：只认本应用写出的规范 IQ8 WAV；只做 NFM；最多 [maxSeconds] 秒；
 * 只有合成音频往返，**没有真实 NOAA 过境样本**。
 */
object RecordedAptDecoder {

    /** 默认上限 120 s：2 行/秒，正好覆盖一整幅 240 行 APT。 */
    const val MAX_SECONDS = 120.0

    /** NOAA APT 的标准频偏。 */
    const val DEVIATION_HZ = 17_000.0

    /** I/Q 信道低通：必须盖住 17 kHz 偏频的边带（音频 48 kHz 下取 20 kHz）。 */
    const val CHANNEL_CUTOFF_HZ = 20_000.0

    data class Result(
        val apt: AptDecoder.Result?,
        val processedSeconds: Double,
        val durationSeconds: Double,
        val stopReason: String?,
        val error: String?,
    )

    fun decode(file: File, maxSeconds: Double = MAX_SECONDS): Result {
        var buf = ShortArray(1 shl 16)
        var size = 0
        var audioRate = 0
        val stats = OfflineNfmAudio.stream(
            file, maxSeconds, DEVIATION_HZ, CHANNEL_CUTOFF_HZ,
        ) { audio, count, rate ->
            audioRate = rate
            if (size + count > buf.size) {
                var cap = buf.size
                while (cap < size + count) cap = cap shl 1
                buf = buf.copyOf(cap)
            }
            System.arraycopy(audio, 0, buf, size, count)
            size += count
            true
        }
        if (stats.error != null) {
            return Result(null, stats.processedSeconds, stats.durationSeconds, null, stats.error)
        }
        if (size <= 0 || audioRate <= 0) {
            return Result(
                null, stats.processedSeconds, stats.durationSeconds, stats.stopReason,
                "没有可解码的音频",
            )
        }
        val apt = AptDecoder(audioRate).decode(buf, size)
        return Result(apt, stats.processedSeconds, stats.durationSeconds, stats.stopReason, null)
    }
}
