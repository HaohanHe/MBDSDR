package com.mbdsdr.spatial.sdr

import android.os.SystemClock
import com.mbdsdr.spatial.dsp.SpectrumAnalyzer
import com.mbdsdr.spatial.net.RtlTcpProtocol
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext

/**
 * 回放已录 IQ8：按 [fps] 帧率，把每步读到的**末尾** 1024 个复数样本做成幅度谱。
 *
 * * 只做频谱/瀑布可视化，不解调、不出声；与实时接收共用同一套
 *   [SpectrumAnalyzer] 与面板画布。
 * * 按墙钟节流：第 N 步的位置对应 `N·(1/fps)` 秒，读盘比实时快时用 [pause] 等；
 *   测试可注入 no-op pause。
 * * 读到剩余不足一帧就正常结束（不抛错、不补零造谱）。
 */
internal suspend fun playRecordedSpectrum(
    reader: IqWavReader,
    onFrame: suspend (FloatArray, Double) -> Unit,
    fps: Int = DEFAULT_FPS,
    fftSize: Int = SdrSession.DEFAULT_FFT_SIZE,
    pause: suspend (Long) -> Unit = { delay(it) },
    nowMs: () -> Long = SystemClock::elapsedRealtime,
) {
    require(fps in 1..50) { "回放帧率需为 1–50，收到 $fps" }
    val frameBytes = fftSize * 2
    val samplesPerStep = maxOf(reader.sampleRateHz / fps, fftSize)
    val stepBytes = samplesPerStep * 2
    val chunk = ByteArray(stepBytes)
    val iq = FloatArray(fftSize * 2)
    val startedAtMs = nowMs()

    while (currentCoroutineContext().isActive) {
        var filled = 0
        while (filled < chunk.size) {
            currentCoroutineContext().ensureActive()
            val n = reader.readIq(chunk, filled, chunk.size - filled)
            if (n <= 0) break
            filled += n
        }
        if (filled < frameBytes) return

        val frame = chunk.copyOfRange(filled - frameBytes, filled)
        RtlTcpProtocol.decodeIq8(frame, iq)
        val spectrum = withContext(Dispatchers.Default) {
            SpectrumAnalyzer.magnitudeSpectrum(iq, fftSize)
        }
        currentCoroutineContext().ensureActive()
        val position = reader.positionSeconds
        onFrame(spectrum, position)

        val waitMs = startedAtMs + (position * 1000.0).toLong() - nowMs()
        if (waitMs > 0L) pause(waitMs)
    }
}

/** 每秒更新的画面步数：5 帧足够看清变化，又不会让 2.4 Msps 的读盘压满 UI。 */
internal const val DEFAULT_FPS = 5
