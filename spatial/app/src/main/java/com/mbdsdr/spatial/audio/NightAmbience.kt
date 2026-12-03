package com.mbdsdr.spatial.audio

import android.content.Context
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.media.SoundPool
import android.util.Log
import java.util.concurrent.Executors

/**
 * 夜风底噪 + 锁定星点的轻“叮”。
 *
 * 这两段是**2D 环境声**，不做 HRTF：它们负责“有人在场”的氛围，
 * 真正需要方向感的 SDR 音频仍走 [SpatialAudioResourcePlayback]。
 * 资源是本地 WAV，不依赖网络；播放失败只记日志，不影响星空。
 *
 * 提示音绝不能在主线程做同步 prepare：演示脚本每站都会响一次，
 * 冷启动后音频服务未就绪时会把整个 Stage 冻住（实测卡在第 5 站）。
 * 因此提示音改用 SoundPool，并在独立单线程里加载/播放。
 */
object NightAmbience {
    private var ambient: MediaPlayer? = null

    private val chimeExecutor = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "mbdsdr-chime").apply { isDaemon = true }
    }
    @Volatile private var chimePool: SoundPool? = null
    @Volatile private var chimeId = 0

    /** 循环播放夜风；重复调用不会叠第二层。 */
    fun start(context: Context) {
        if (ambient != null) return
        val app = context.applicationContext
        runCatching {
            val afd = app.assets.openFd("audio/night_wind.wav")
            val mp = MediaPlayer()
            try {
                mp.setDataSource(afd.fileDescriptor, afd.startOffset, afd.length)
            } finally {
                runCatching { afd.close() }
            }
            mp.isLooping = true
            mp.setVolume(0.32f, 0.32f)
            // 异步准备：冷启动后音频服务可能还没起来，同步 prepare 会卡主线程。
            mp.setOnPreparedListener { prepared ->
                if (ambient === prepared) runCatching { prepared.start() }
            }
            mp.setOnErrorListener { failed, _, _ ->
                if (ambient === failed) ambient = null
                runCatching { failed.release() }
                true
            }
            ambient = mp
            mp.prepareAsync()
            Log.i("MBDSDR-AUDIO", "night ambience preparing")
        }.onFailure { Log.e("MBDSDR-AUDIO", "night ambience failed", it) }
    }

    fun stop() {
        ambient?.let { mp ->
            runCatching { mp.stop() }
            runCatching { mp.release() }
        }
        ambient = null
        chimePool?.let { pool ->
            runCatching { pool.release() }
        }
        chimePool = null
        chimeId = 0
        Log.i("MBDSDR-AUDIO", "night ambience stopped")
    }

    /** 每站锁定/转向完成时的一小声提示，不打断夜风。 */
    fun chime(context: Context) {
        val app = context.applicationContext
        // 音频加载/播放全部移到独立线程，主线程只发一条任务。
        chimeExecutor.execute {
            runCatching {
                val pool = ensureChimePool(app) ?: return@runCatching
                val id = chimeId
                if (id == 0) return@runCatching
                pool.play(id, 0.55f, 0.55f, 1, 0, 1f)
            }.onFailure { Log.e("MBDSDR-AUDIO", "chime failed", it) }
        }
    }

    private fun ensureChimePool(app: Context): SoundPool? {
        chimePool?.let { return it }
        val pool = SoundPool.Builder()
            .setMaxStreams(2)
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ASSISTANCE_SONIFICATION)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                    .build(),
            )
            .build()
        runCatching {
            pool.setOnLoadCompleteListener { _, _, status ->
                if (status != 0) Log.e("MBDSDR-AUDIO", "chime load status=$status")
            }
            app.assets.openFd("audio/lock_chime.wav").use { afd ->
                chimeId = pool.load(afd, 1)
            }
            chimePool = pool
            Log.i("MBDSDR-AUDIO", "chime pool ready id=$chimeId")
        }.onFailure {
            runCatching { pool.release() }
            Log.e("MBDSDR-AUDIO", "chime pool failed", it)
            return null
        }
        return pool
    }

    val isPlaying: Boolean get() = ambient?.isPlaying == true
}
