package com.mbdsdr.spatial.audio

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import com.pico.spatial.audio.SpatialAudioTrackExtension
import java.io.Closeable

/**
 * 实时 NFM 音频输出（单声道 16-bit PCM）。
 *
 * * 用 `WRITE_NON_BLOCKING`：缓冲满时直接丢这一小段，绝不阻塞负责读 SDR 与
 *   画频谱的线程。丢音频比卡住频谱可接受，且不会伪装成「一直在播」。
 * * 有可用 3D 场景时，用 PICO `SpatialAudioTrackExtension` 把 AudioTrack 绑到
 *   [SpatialAudioAnchor] 的 Entity 上（OBJECT 模式），声源方向由
 *   `SpatialPlacement.worldDirection` 决定；没有场景或绑定失败时退回普通 2D
 *   AudioTrack，并把原因写进 [modeNote]。
 * * 不做音频焦点/音量管理；音量走系统媒体音量。
 * * 未在 PICO 真机验证过实际出声/延迟；构造或写入失败会把原因交给面板。
 */
class LiveAudioSink(
    val sampleRateHz: Int,
    private val context: Context? = null,
    private val anchor: SpatialAudioAnchor? = null,
) : Closeable {
    private var track: AudioTrack? = null
    private var extension: SpatialAudioTrackExtension? = null

    /** true 表示这次确实走 PICO 空间音频节点；false 表示已降级为 2D。 */
    var isSpatial: Boolean = false
        private set

    /** 给面板显示的一行说明：空间音频方向，或为什么降级为 2D。 */
    var modeNote: String? = null
        private set

    /** 打开并开始播放；设备不支持该采样率/单声道时抛 [IllegalStateException]。 */
    fun start() {
        if (track != null) return
        val spatialEntity = anchor?.takeIf { it.isSpatialReady }?.entity
        var created: AudioTrack? = null
        var usedSpatial = false
        var spatialFailure: String? = null

        if (spatialEntity != null) {
            val ext = SpatialAudioTrackExtension()
            try {
                val builder = newBuilder()
                ext.spatialAudioTrackExtensionConfig(
                    SpatialAudioTrackExtension.SpatialAudioMode.OBJECT,
                    false,
                    builder,
                )
                ext.attachToEntityWithBuilder(spatialEntity, builder)
                val spatialTrack = builder.build()
                if (spatialTrack.state != AudioTrack.STATE_INITIALIZED) {
                    runCatching { spatialTrack.release() }
                    throw IllegalStateException("空间音频 AudioTrack 初始化失败（采样率 $sampleRateHz）")
                }
                created = spatialTrack
                spatialTrack.play()
                extension = ext
                usedSpatial = true
                val enabled = runCatching { ext.enableSpatialAudio(true, spatialTrack) }
                    .getOrDefault(false)
                if (!enabled) {
                    runCatching { spatialTrack.stop() }
                    runCatching { spatialTrack.release() }
                    runCatching { ext.release() }
                    extension = null
                    created = null
                    usedSpatial = false
                    spatialFailure =
                        "PICO SpatialAudio 未能启用空间化（enableSpatialAudio 返回 false）"
                }
            } catch (e: Exception) {
                runCatching { ext.release() }
                created?.let { runCatching { it.stop() }; runCatching { it.release() } }
                created = null
                extension = null
                usedSpatial = false
                spatialFailure = "空间音频绑定失败：${e.message ?: e.javaClass.simpleName}"
            }
        }

        if (created == null) {
            val fallback = newBuilder().build()
            if (fallback.state != AudioTrack.STATE_INITIALIZED) {
                runCatching { fallback.release() }
                throw IllegalStateException("AudioTrack 初始化失败（采样率 $sampleRateHz）")
            }
            fallback.play()
            created = fallback
            usedSpatial = false
        }

        track = created
        isSpatial = usedSpatial
        modeNote = when {
            usedSpatial -> anchor?.statusLine() ?: "空间音频：3D 场景"
            spatialEntity == null -> anchor?.fallbackReason
                ?: "空间音频不可用：没有挂载 3D 场景，已按 2D 播放。"
            else -> (spatialFailure ?: "空间音频不可用") + "；已按 2D 播放。"
        }
    }

    private fun newBuilder(): AudioTrack.Builder {
        val minBytes = AudioTrack.getMinBufferSize(
            sampleRateHz,
            AudioFormat.CHANNEL_OUT_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBytes <= 0) {
            throw IllegalStateException("设备不支持 $sampleRateHz Hz 单声道 16-bit 输出")
        }
        val bufferBytes = maxOf(minBytes * 2, sampleRateHz / 5 * 2)
        return AudioTrack.Builder()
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
        extension?.let { runCatching { it.release() } }
        extension = null
        runCatching { t.pause() }
        runCatching { t.flush() }
        runCatching { t.stop() }
        runCatching { t.release() }
    }
}
