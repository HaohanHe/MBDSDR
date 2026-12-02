package com.mbdsdr.spatial.audio

import android.content.Context
import android.media.MediaPlayer
import android.net.Uri

/** 停止只有「已确认释放」与「结果未知」两种；未知不等于停止。 */
sealed interface StopResult {
    data object Confirmed : StopResult
    data class Unknown(val message: String) : StopResult
}

/** 播放接口：便于在 UI 层替换实现，真机/单测都不依赖具体播放器。 */
interface AudioPlayback {
    /** @return 开始播放返回 true；URI 不可读或格式不支持返回 false，不抛异常。 */
    fun play(context: Context, uri: Uri, onFinished: (String?) -> Unit): Boolean

    /** 只有 release 成功才清引用；失败时保留实例供重试。 */
    fun stop(): StopResult

    /** 是否允许开始新曲；存在未确认释放的实例时为 false。 */
    val canStart: Boolean

    /** 最近一次失败或停止未知的原始原因，供 UI 如实显示。 */
    val lastError: String?

    /**
     * 最近一次播放走的是空间音频还是 2D，以及降级原因。
     * 默认 null（不额外显示）；空间音频实现会覆盖。
     */
    val modeNote: String? get() = null
}

/**
 * 用 [MediaPlayer] 播放包内录音。
 *
 * 完成回调不是完整性证据：只有当前会话的位置达到同一播放器在 prepare 后
 * 报告的 duration 才报 completed，否则报 failed。该证据不保证解码器逐字节
 * 消费；导出侧另对 RIFF/data 做严格完整性校验。停止/释放异常不静默吞掉。
 */
class MediaPlayerAudioPlayback : AudioPlayback {
    private val controller = AudioPlayerController { AndroidPlayer(MediaPlayer()) }

    override fun play(context: Context, uri: Uri, onFinished: (String?) -> Unit): Boolean =
        controller.play({ (it as AndroidPlayer).setDataSource(context, uri) }, onFinished)

    override fun stop(): StopResult = controller.stop()
    override val canStart: Boolean get() = controller.canStart
    override val lastError: String? get() = controller.lastError
}

/** 不依赖 Android 的播放器接缝；JVM 测试用 fake 覆盖生命周期与迟到回调。 */
internal interface AudioPlayer {
    fun prepare()
    fun start()
    fun reset()
    fun release()
    fun duration(): Int
    fun currentPosition(): Int
    fun setOnCompletionListener(listener: (AudioPlayer) -> Unit)
    fun setOnErrorListener(listener: (AudioPlayer) -> Unit)
}

/** 单会话播放状态机；所有回调都同时校验实例与代次。 */
internal class AudioPlayerController(private val createPlayer: () -> AudioPlayer) {
    private var player: AudioPlayer? = null
    private var generation = 0L
    var lastError: String? = null
        private set
    val canStart: Boolean get() = player == null

    fun play(configure: (AudioPlayer) -> Unit, onFinished: (String?) -> Unit): Boolean {
        if (player != null) {
            lastError = "请先重试停止旧播放器，确认释放后才能播放新录音"
            return false
        }
        lastError = null
        val created = try {
            createPlayer()
        } catch (e: Exception) {
            lastError = "播放失败：无法创建播放器（${e.describe()}）"
            return false
        }
        player = created
        val ticket = ++generation
        return try {
            configure(created)
            created.prepare()
            val duration = created.duration()
            if (duration <= 0) {
                return failStart(created, ticket, "播放失败：无法获得有效音频时长")
            }
            created.setOnCompletionListener { completed ->
                if (!isCurrent(completed, ticket)) return@setOnCompletionListener
                val position = try {
                    completed.currentPosition()
                } catch (e: Exception) {
                    -1
                }
                val error = if (position < duration) {
                    "播放未完整消费：位置 ${position}ms 未达到时长 ${duration}ms"
                } else {
                    null
                }
                finish(completed, ticket, error, onFinished)
            }
            created.setOnErrorListener { failed ->
                if (!isCurrent(failed, ticket)) return@setOnErrorListener
                finish(
                    failed,
                    ticket,
                    "播放器报告错误：文件不可读或格式不支持",
                    onFinished,
                )
            }
            created.start()
            true
        } catch (e: Exception) {
            failStart(created, ticket, "播放失败：${e.describe()}")
        }
    }

    fun stop(): StopResult {
        val current = player
        if (current == null) {
            lastError = null
            return StopResult.Confirmed
        }
        // 先废掉迟到回调，但释放失败时仍保留 current 供用户重试。
        generation++
        val error = releasePlayer(current)
        return if (error == null) {
            lastError = null
            StopResult.Confirmed
        } else {
            lastError = error
            StopResult.Unknown(error)
        }
    }

    private fun failStart(current: AudioPlayer, ticket: Long, reason: String): Boolean {
        if (!isCurrent(current, ticket)) return false
        generation++
        val releaseError = releasePlayer(current)
        lastError = listOfNotNull(reason, releaseError).joinToString("；")
        return false
    }

    private fun finish(
        current: AudioPlayer,
        ticket: Long,
        playbackError: String?,
        onFinished: (String?) -> Unit,
    ) {
        if (!isCurrent(current, ticket)) return
        generation++
        val releaseError = releasePlayer(current)
        val error = listOfNotNull(playbackError, releaseError)
            .joinToString("；")
            .takeIf { it.isNotBlank() }
        lastError = error
        onFinished(error)
    }

    /** 调用前必须已使该会话代次失效；只有 release 成功才清引用。 */
    private fun releasePlayer(current: AudioPlayer): String? {
        val failures = mutableListOf<String>()
        try {
            current.reset()
        } catch (e: Exception) {
            failures += "reset 失败（${e.describe()}）"
        }
        try {
            current.release()
        } catch (e: Exception) {
            failures += "release 失败（${e.describe()}）"
            return "停止结果未知：${failures.joinToString("，")}；旧音频可能仍在播放，请重试停止"
        }
        if (player === current) player = null
        return null
    }

    private fun isCurrent(candidate: AudioPlayer, ticket: Long): Boolean =
        player === candidate && generation == ticket

    private fun Exception.describe(): String =
        javaClass.simpleName + (message?.takeIf { it.isNotBlank() }?.let { "：$it" } ?: "")
}

private class AndroidPlayer(private val media: MediaPlayer) : AudioPlayer {
    override fun prepare() = media.prepare()
    override fun start() = media.start()
    override fun reset() = media.reset()
    override fun release() = media.release()
    override fun duration(): Int = media.duration
    override fun currentPosition(): Int = media.currentPosition
    override fun setOnCompletionListener(listener: (AudioPlayer) -> Unit) {
        media.setOnCompletionListener { listener(this) }
    }
    override fun setOnErrorListener(listener: (AudioPlayer) -> Unit) {
        media.setOnErrorListener { _, _, _ ->
            listener(this)
            true
        }
    }
    fun setDataSource(context: Context, uri: Uri) = media.setDataSource(context, uri)
}
