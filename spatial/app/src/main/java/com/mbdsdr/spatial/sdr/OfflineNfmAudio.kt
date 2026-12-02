package com.mbdsdr.spatial.sdr

import com.mbdsdr.spatial.dsp.NfmDemodulator
import java.io.File

/**
 * 离线 NFM：把本应用录制的 IQ8 WAV 流式解调成 48 kHz 单声道 PCM。
 *
 * [maxDeviationHz] 必须按信号选：语音/SSTV 约 5 kHz（默认），NOAA APT 是
 * ±17 kHz——沿用 5 kHz 会在解调输出端削顶，AM 包络信息直接丢失。桌面参考
 * `tools/onboarding/onboard.py` 的 APT 路径同样用 `max_dev=17_000`。
 * [channelCutoffHz] 是 I/Q 信道低通：默认按语音 4.5 kHz；APT 必须放宽到
 * 约 20 kHz，否则 17 kHz 偏频的边带被削掉、只剩载波，包络随之丢失。
 *
 * 只认 [IqWavReader] 能打开的文件；格式错误原样报错，不猜格式。
 * [onAudio] 收到「音频块 + 有效样本数 + 实际音频率」，返回 false 时提前停止。
 */
internal object OfflineNfmAudio {

    /**
     * [stopReason]：`eof` / `limit` / `callback` / null（出错时看 [error]）。
     * [audioRateHz] 是 NFM 抽取后的实际音频率，供解码器构造。
     */
    data class Stats(
        val processedSeconds: Double,
        val durationSeconds: Double,
        val audioRateHz: Int,
        val stopReason: String?,
        val error: String?,
    )

    fun stream(
        file: File,
        maxSeconds: Double,
        maxDeviationHz: Double,
        channelCutoffHz: Double? = null,
        onAudio: (ShortArray, Int, Int) -> Boolean,
    ): Stats {
        if (maxSeconds <= 0.0) {
            return Stats(0.0, 0.0, 0, null, "maxSeconds 必须为正")
        }
        if (maxDeviationHz <= 0.0) {
            return Stats(0.0, 0.0, 0, null, "maxDeviationHz 必须为正")
        }
        val reader = try {
            IqWavReader.open(file)
        } catch (e: Exception) {
            return Stats(0.0, 0.0, 0, null, e.message ?: "无法打开录制")
        }
        reader.use {
            val demod = NfmDemodulator(
                reader.sampleRateHz, 48_000, maxDeviationHz, channelCutoffHz,
            )
            val iq = ByteArray(64 * 1024)
            val audio = ShortArray(iq.size / 2 / demod.decimation + 1)
            var processed = 0.0
            var stopReason: String? = null
            while (true) {
                if (reader.positionSeconds >= maxSeconds) {
                    stopReason = "limit"
                    break
                }
                val n = reader.readIq(iq, 0, iq.size)
                if (n <= 0) {
                    stopReason = "eof"
                    break
                }
                processed += n / 2.0 / reader.sampleRateHz
                val count = demod.processIq8(iq, 0, n, audio)
                if (count <= 0) continue
                if (!onAudio(audio, count, demod.audioRateHz)) {
                    stopReason = "callback"
                    break
                }
            }
            return Stats(
                processedSeconds = processed,
                durationSeconds = reader.durationSeconds,
                audioRateHz = demod.audioRateHz,
                stopReason = stopReason,
                error = null,
            )
        }
    }
}
