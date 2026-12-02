package com.mbdsdr.spatial.audio

import android.content.Context
import android.net.Uri
import com.pico.spatial.core.ecs.ObjectAudioComponent
import com.pico.spatial.core.ecs.audio.AudioPlayerController
import com.pico.spatial.core.ecs.audio.Directivity
import com.pico.spatial.core.ecs.audio.DistanceAttenuationMode
import com.pico.spatial.core.ecs.resource.AudioResource
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * 包内录音的空间化播放：`AudioResource` + `ObjectAudioComponent`。
 *
 * 与原生 `MediaPlayer` 不同，PICO Spatial 的音频资源可以挂到带
 * `ObjectAudioComponent` 的 Entity 上，由引擎按
 * [SpatialAudioAnchor] 的世界方向做 HRTF 渲染。没有可用 Entity 时不假装成功，
 * 直接返回 false，让上层退回 [MediaPlayerAudioPlayback]。
 */
class SpatialAudioResourcePlayback(private val anchor: SpatialAudioAnchor) {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var controller: AudioPlayerController? = null
    private var resource: AudioResource? = null
    private var completionJob: Job? = null
    private var generation = 0L

    var lastError: String? = null
        private set
    var modeNote: String? = null
        private set

    val canStart: Boolean get() = controller == null

    fun play(context: Context, uri: Uri, onFinished: (String?) -> Unit): Boolean {
        if (controller != null) {
            lastError = "请先重试停止旧空间音频，确认释放后才能播放新录音"
            return false
        }
        val entity = anchor.entity
        if (entity == null) {
            lastError = anchor.fallbackReason
            return false
        }
        lastError = null
        val ticket = ++generation
        return try {
            if (entity.components.get(ObjectAudioComponent::class.java) == null) {
                entity.components.set(
                    ObjectAudioComponent(
                        1.0f,
                        Directivity(0.235f, 0.675f),
                        DistanceAttenuationMode.FIXED,
                        0.0f,
                        1.0f,
                    ),
                )
            }
            val loaded = AudioResource.load("mbdsdr-bundle-${System.nanoTime()}", uri, context)
            val created = entity.prepareAudio(loaded)
            created.setLoop(false)
            created.setVolume(1.0f)
            resource = loaded
            controller = created
            if (!created.play()) {
                throw IllegalStateException("空间音频播放器拒绝播放（可能是格式或解码不支持）")
            }
            modeNote = anchor.statusLine()
            completionJob = scope.launch {
                while (isActive && controller === created && generation == ticket) {
                    delay(250)
                    val done = runCatching { created.isCompleted() }.getOrDefault(false)
                    if (done) {
                        finish(created, ticket, onFinished)
                        break
                    }
                }
            }
            true
        } catch (e: Exception) {
            failStart(ticket, "空间音频播放失败：${e.message ?: e.javaClass.simpleName}")
            false
        }
    }

    fun stop(): StopResult {
        val current = controller
        if (current == null) {
            lastError = null
            modeNote = null
            return StopResult.Confirmed
        }
        generation++
        val error = release(current)
        return if (error == null) {
            lastError = null
            StopResult.Confirmed
        } else {
            lastError = error
            StopResult.Unknown(error)
        }
    }

    private fun finish(
        current: AudioPlayerController,
        ticket: Long,
        onFinished: (String?) -> Unit,
    ) {
        if (controller !== current || generation != ticket) return
        generation++
        val error = release(current)
        onFinished(error)
    }

    /** 启动失败时也走一遍释放；由调用方降级，不触发「播放结束」回调。 */
    private fun failStart(ticket: Long, reason: String) {
        if (generation != ticket) return
        releasePending()
        lastError = reason
    }

    /** 只有 stop/close 都成功才清引用；失败时保留实例供重试。 */
    private fun release(current: AudioPlayerController): String? {
        completionJob?.cancel()
        completionJob = null
        val failures = mutableListOf<String>()
        try {
            current.stop()
        } catch (e: Exception) {
            failures += "stop 失败（${e.describe()}）"
        }
        try {
            current.close()
        } catch (e: Exception) {
            failures += "close 失败（${e.describe()}）"
            return "停止结果未知：${failures.joinToString("，")}；旧音频可能仍在播放，请重试停止"
        }
        runCatching { resource?.close() }
        resource = null
        if (controller === current) controller = null
        modeNote = null
        return if (failures.isEmpty()) null else failures.joinToString("，")
    }

    /** 启动失败时也走一遍释放；失败原因并入 [lastError]。 */
    private fun releasePending() {
        completionJob?.cancel()
        completionJob = null
        val current = controller
        if (current != null) {
            runCatching { current.stop() }
            runCatching { current.close() }
        }
        runCatching { resource?.close() }
        controller = null
        resource = null
        modeNote = null
    }

    private fun Exception.describe(): String =
        javaClass.simpleName + (message?.takeIf { it.isNotBlank() }?.let { "：$it" } ?: "")
}

/**
 * 回放统一入口：优先空间音频，失败或没有 3D 场景时退回原生 [MediaPlayerAudioPlayback]。
 *
 * [modeNote] 会保留最后一行的「空间音频 / 为什么降级」，供界面在播放按钮下方显示。
 */
class SpatialBundlePlayback(
    private val anchor: SpatialAudioAnchor,
    private val fallback: AudioPlayback,
) : AudioPlayback {

    private val spatial = SpatialAudioResourcePlayback(anchor)
    private var usingSpatial = false
    private var modeNoteValue: String? = null

    override val modeNote: String? get() = modeNoteValue

    override fun play(context: Context, uri: Uri, onFinished: (String?) -> Unit): Boolean {
        if (anchor.isSpatialReady) {
            if (spatial.play(context, uri, onFinished)) {
                usingSpatial = true
                modeNoteValue = spatial.modeNote
                return true
            }
            modeNoteValue = (spatial.lastError ?: "空间音频不可用") + "；已降级为 2D 播放。"
        } else {
            modeNoteValue = anchor.fallbackReason
        }
        usingSpatial = false
        val started = fallback.play(context, uri, onFinished)
        if (modeNoteValue.isNullOrBlank()) {
            modeNoteValue = "已按 2D 播放（没有可用的 3D 声源锚点）"
        }
        return started
    }

    override fun stop(): StopResult {
        val spatialResult = spatial.stop()
        val fallbackResult = fallback.stop()
        usingSpatial = false
        return when {
            spatialResult is StopResult.Unknown -> spatialResult
            fallbackResult is StopResult.Unknown -> fallbackResult
            else -> StopResult.Confirmed
        }
    }

    override val canStart: Boolean get() = spatial.canStart && fallback.canStart

    override val lastError: String?
        get() = if (usingSpatial) {
            spatial.lastError
        } else {
            fallback.lastError ?: spatial.lastError
        }

    /** 当前是否真的在走空间音频；退出沉浸/换场景时 UI 可据此提示。 */
    val isSpatial: Boolean get() = usingSpatial
}
