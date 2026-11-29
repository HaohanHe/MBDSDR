package com.mbdsdr.spatial.sdr

import com.mbdsdr.spatial.dsp.NfmDemodulator
import com.mbdsdr.spatial.dsp.SstvImageDecoder
import com.mbdsdr.spatial.dsp.SstvRobot36Decoder
import com.mbdsdr.spatial.dsp.SstvRobot72Decoder
import com.mbdsdr.spatial.dsp.SstvVisDetector
import java.io.File

/**
 * 离线 SSTV：把本应用录制的 IQ8 WAV 当 NFM 解调，再走 VIS 握手与
 * Robot 36/72 解码。
 *
 * 用途：真实 SSTV 多为偶发、单次几十秒，实时守听容易错过；先录基带，
 * 事后离线解，回放/解码都不改文件。链路与实时完全一致（同一个
 * [NfmDemodulator] / [SstvVisDetector] / [SstvRobot36Decoder]），
 * 所以离线能解，实时就能解，反之亦然。
 *
 * 诚实边界：只认本应用写出的规范 IQ8 WAV（格式不对直接报错）；只做 NFM；
 * 只支持 VIS 8/12（其它模式只报握手不出图）；最多处理 [maxSeconds] 秒，
 * 超过即停并如实标「limit」；未接真实 SSTV 空中样本。
 */
object RecordedSstvDecoder {

    /**
     * [hit] 为 null 表示整段都没找到 VIS；[decoder] 非 null 表示已识别制式、
     * 正在/已经解图（可能只解出部分行）。[stopReason] 取值 `complete` /
     * `eof` / `limit`；[error] 非 null 时其它字段都没有意义。
     */
    data class Result(
        val hit: SstvVisDetector.Hit?,
        val decoder: SstvImageDecoder?,
        val processedSeconds: Double,
        val durationSeconds: Double,
        val stopReason: String?,
        val error: String?,
    ) {
        val mode: String? get() = hit?.modeName
        val rows: Int get() = decoder?.rowsDecoded ?: 0
        val complete: Boolean get() = decoder?.complete == true
    }

    /** [maxSeconds] 限制处理时长（默认 100 s，覆盖一整幅 Robot 72）。 */
    fun decode(file: File, maxSeconds: Double = 100.0): Result {
        if (maxSeconds <= 0.0) {
            return Result(null, null, 0.0, 0.0, null, "maxSeconds 必须为正")
        }
        val reader = try {
            IqWavReader.open(file)
        } catch (e: Exception) {
            return Result(null, null, 0.0, 0.0, null, e.message ?: "无法打开录制")
        }
        reader.use {
            val demod = NfmDemodulator(reader.sampleRateHz, 48_000)
            val vis = SstvVisDetector(demod.audioRateHz)
            val iq = ByteArray(64 * 1024)
            val audio = ShortArray(iq.size / 2 / demod.decimation + 1)
            var decoder: SstvImageDecoder? = null
            var hit: SstvVisDetector.Hit? = null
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
                if (decoder == null) {
                    val h = vis.push(audio, count)
                    if (h != null &&
                        (h.code == SstvRobot36Decoder.VIS_CODE ||
                            h.code == SstvRobot72Decoder.VIS_CODE)
                    ) {
                        hit = h
                        decoder = when (h.code) {
                            SstvRobot36Decoder.VIS_CODE ->
                                SstvRobot36Decoder(demod.audioRateHz)
                            else -> SstvRobot72Decoder(demod.audioRateHz)
                        }
                        // VIS 命中点在同一段音频里，后面紧跟图像行，继续喂。
                        decoder.push(audio, count)
                    }
                } else {
                    decoder.push(audio, count)
                }
                if (decoder?.complete == true) {
                    stopReason = "complete"
                    break
                }
            }
            return Result(
                hit = hit,
                decoder = decoder,
                processedSeconds = processed,
                durationSeconds = reader.durationSeconds,
                stopReason = stopReason,
                error = null,
            )
        }
    }
}
