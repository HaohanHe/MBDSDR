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
        data class Loaded(
            val json: String,
            val audioUri: Uri?,
            /** 非空表示音频没准备好（频谱/时间轴仍可用）；调用方要如实显示。 */
            val audioFailure: String? = null,
        ) : Outcome()

        data class Failed(val reason: String) : Outcome()
    }

    fun load(context: Context): Outcome = try {
        val json = context.assets.open(BUNDLE_ASSET).bufferedReader(Charsets.UTF_8).use { it.readText() }
        val audio = runCatching { materializeAudio(context) }
        Outcome.Loaded(
            json = json,
            audioUri = audio.getOrNull(),
            audioFailure = audio.exceptionOrNull()?.let { describe(it) },
        )
    } catch (e: Exception) {
        Outcome.Failed(describe(e))
    }

    private fun describe(e: Throwable): String =
        "${e.javaClass.simpleName}: ${e.message ?: "无详情"}"

    /**
     * 把包内音频放进 cacheDir。**写完要对账字节数**：磁盘写满过之后，半截 wav
     * 留在缓存里会被当成可用文件，播放器只会静默无声，而界面没有任何提示。
     * 期望长度取自 `openFd().length`；资产若被压缩（拿不到长度）就退化为
     * 「非空即可用」，不因此把回放判死。
     */
    private fun materializeAudio(context: Context): Uri {
        val target = File(context.cacheDir, "replay/audio/demod.wav")
        val expected = runCatching {
            context.assets.openFd(AUDIO_ASSET).use { it.length }
        }.getOrNull()
        val usable = target.isFile && target.length() > 0L &&
            (expected == null || target.length() == expected)
        if (!usable) {
            target.parentFile?.mkdirs()
            val tmp = File(target.parentFile, "demod.wav.tmp")
            context.assets.open(AUDIO_ASSET).use { input ->
                tmp.outputStream().use { output -> input.copyTo(output) }
            }
            val written = tmp.length()
            if (expected != null && written != expected) {
                tmp.delete()
                throw IllegalStateException("回放音频写入不完整：$written/$expected 字节")
            }
            if (!tmp.renameTo(target)) {
                tmp.copyTo(target, overwrite = true)
                tmp.delete()
            }
        }
        return Uri.fromFile(target)
    }
}
