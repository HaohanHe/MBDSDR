package com.mbdsdr.spatial.audio

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import java.io.Closeable

/**
 * 实时 NFM 音频输出（单声道 16-bit PCM）。
 *
 * * 用 `WRITE_NON_BLOCKING`：缓冲满时直接丢这一小段，绝不阻塞负责读 SDR 与
 *   画频谱的线程。丢音频比卡住频谱可接受，且不会伪装成「一直在播」。
 * * 不做音频焦点/音量管理；音量走系统媒体音量。
 * * 未在 PICO 真机验证过实际出声/延迟；构造或写入失败会把原因交给面板。
 */
class LiveAudioSink(val sampleRateHz: Int) : Closeable {
    private var track: AudioTrack? = null

    /** 打开并开始播放；设备不支持该采样率/单声道时抛 [IllegalStateException]。 */
    fun start() {
        if (track != null) return
        val minBytes = AudioTrack.getMinBufferSize(
            sampleRateHz,
            AudioFormat.CHANNEL_OUT_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBytes <= 0) {
            throw IllegalStateException("设备不支持 ${sampleRateHz} Hz 单声道 16-bit 输出")
        }
        val bufferBytes = maxOf(minBytes * 2, sampleRateHz / 5 * 2)
        val created = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                    .build(),
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(sampleRateHz)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build(),
            )
            .setBufferSizeInBytes(bufferBytes)
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()
        if (created.state != AudioTrack.STATE_INITIALIZED) {
            runCatching { created.release() }
            throw IllegalStateException("AudioTrack 初始化失败（采样率 $sampleRateHz）")
        }
        created.play()
        track = created
    }

    /** 非阻塞写入；返回实际写入的采样数，负数表示不可用/失败（不抛给接收线程）。 */
    fun write(samples: ShortArray, count: Int): Int {
        val t = track ?: return -1
        return try {
            t.write(samples, 0, count, AudioTrack.WRITE_NON_BLOCKING)
        } catch (e: Exception) {
            -2
        }
    }

    override fun close() {
        val t = track ?: return
        track = null
        runCatching { t.pause() }
        runCatching { t.flush() }
        runCatching { t.stop() }
        runCatching { t.release() }
    }
}
