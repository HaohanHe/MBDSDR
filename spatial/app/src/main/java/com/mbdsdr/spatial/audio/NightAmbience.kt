package com.mbdsdr.spatial.audio

import android.content.Context
import android.media.MediaPlayer
import android.util.Log

/**
 * 夜风底噪 + 锁定星点的轻“叮”。
 *
 * 这两段是**2D 环境声**，不做 HRTF：它们负责“有人在场”的氛围，
 * 真正需要方向感的 SDR 音频仍走 [SpatialAudioResourcePlayback]。
 * 资源是本地 WAV，不依赖网络；播放失败只记日志，不影响星空。
 */
object NightAmbience {
    private var ambient: MediaPlayer? = null
    private var chime: MediaPlayer? = null

    /** 循环播放夜风；重复调用不会叠第二层。 */
    fun start(context: Context) {
        if (ambient != null) return
        val app = context.applicationContext
        runCatching {
            val afd = app.assets.openFd("audio/night_wind.wav")
            try {
                val mp = MediaPlayer()
                mp.setDataSource(afd.fileDescriptor, afd.startOffset, afd.length)
                mp.isLooping = true
                mp.setVolume(0.32f, 0.32f)
                mp.prepare()
                mp.start()
                ambient = mp
                Log.i("MBDSDR-AUDIO", "night ambience started")
            } finally {
                runCatching { afd.close() }
            }
        }.onFailure { Log.e("MBDSDR-AUDIO", "night ambience failed", it) }
    }

    fun stop() {
        ambient?.let { mp ->
            runCatching { mp.stop() }
            runCatching { mp.release() }
        }
        ambient = null
        chime?.let { mp ->
            runCatching { mp.stop() }
            runCatching { mp.release() }
        }
        chime = null
        Log.i("MBDSDR-AUDIO", "night ambience stopped")
    }

    /** 每站锁定/转向完成时的一小声提示，不打断夜风。 */
    fun chime(context: Context) {
        val app = context.applicationContext
        runCatching {
            chime?.let { old ->
                runCatching { old.stop() }
                runCatching { old.release() }
            }
            chime = null
            val afd = app.assets.openFd("audio/lock_chime.wav")
            try {
                val mp = MediaPlayer()
                mp.setDataSource(afd.fileDescriptor, afd.startOffset, afd.length)
                mp.setVolume(0.55f, 0.55f)
                mp.setOnCompletionListener { done ->
                    runCatching { done.release() }
                    if (chime === done) chime = null
                }
                mp.prepare()
                mp.start()
                chime = mp
            } finally {
                runCatching { afd.close() }
            }
        }.onFailure { Log.e("MBDSDR-AUDIO", "chime failed", it) }
    }

    val isPlaying: Boolean get() = ambient?.isPlaying == true
}
