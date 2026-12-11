package com.mbdsdr.spatial.task

import android.content.Context
import android.net.Uri
import java.io.File

/**
 * 内置回放档案：由仓库里**真实 OTA 采集**的 RTL-SDR FM IQ 导出（0.512 s）。
 *
 * 只做两件事：读 `assets/replay/bundle.json`，把包内音频复制到缓存目录供
 * MediaPlayer 播放。档案本身不合成、不补站址；回放标注由界面负责。
 */
object BuiltinReplayArchive {
    const val BUNDLE_ASSET = "replay/bundle.json"
    const val AUDIO_ASSET = "replay/audio/demod.wav"
    const val SOURCE_LABEL =
        "内置回放档案 · 真实 OTA 采集 FM 88.1 MHz · 2026-10-28 08:55:58Z · 0.512 s（非实时）"

    /**
     * 读取结果。失败必须带原因：内置回放是「没有硬件时」的默认演示，
     * 读不到时静默当成「没有观测包」会让界面看起来只是缺数据，查不出真因。
     */
    sealed class Outcome {
        data class Loaded(val json: String, val audioUri: Uri?) : Outcome()
        data class Failed(val reason: String) : Outcome()
    }

    fun load(context: Context): Outcome = try {
        val json = context.assets.open(BUNDLE_ASSET).bufferedReader(Charsets.UTF_8).use { it.readText() }
        Outcome.Loaded(json, materializeAudio(context))
    } catch (e: Exception) {
        Outcome.Failed("${e.javaClass.simpleName}: ${e.message ?: "无详情"}")
    }

    private fun materializeAudio(context: Context): Uri? = try {
        val target = File(context.cacheDir, "replay/audio/demod.wav")
        if (!target.isFile || target.length() == 0L) {
            target.parentFile?.mkdirs()
            context.assets.open(AUDIO_ASSET).use { input ->
                val tmp = File(target.parentFile, "demod.wav.tmp")
                tmp.outputStream().use { output -> input.copyTo(output) }
                if (!tmp.renameTo(target)) {
                    tmp.copyTo(target, overwrite = true)
                    tmp.delete()
                }
            }
        }
        Uri.fromFile(target)
    } catch (e: Exception) {
        null
    }
}
