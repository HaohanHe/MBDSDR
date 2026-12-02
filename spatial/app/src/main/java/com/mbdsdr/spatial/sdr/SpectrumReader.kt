package com.mbdsdr.spatial.sdr

import android.os.SystemClock
import com.mbdsdr.spatial.dsp.SpectrumAnalyzer
import com.mbdsdr.spatial.net.RtlTcpException
import com.mbdsdr.spatial.net.RtlTcpProtocol
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext

private const val DEFAULT_FRAME_TIMEOUT_MS = 10_000L
private const val FRAME_TIMEOUT_MESSAGE = "超过 10 秒未凑满频谱帧"

/**
 * 在调用方上下文（面板使用 IO）拼满 IQ8 帧、解码并计算幅度谱。
 *
 * 每个完整帧（包括首帧）从第一次读取前开始计时；每次读取后及解码前检查，
 * 时钟回退也按失败处理。单次阻塞读取仍由 socket 超时兜底，这里不持锁，
 * 因此慢速短读不能在锁内无限延长整帧生命周期。[onFrame] 由调用方切到 UI 线程。
 *
 * [onIq] 在每次读取成功后拿到「本次实际读到的连续 IQ8 片段」，供基带录制落盘；
 * 它和频谱解码共用同一份字节，不额外读 socket，也不改变拼帧顺序。
 */
internal suspend fun readSpectrumLoop(
    read: (ByteArray, offset: Int, length: Int) -> Int,
    onFrame: suspend (FloatArray) -> Unit,
    onIq: ((ByteArray, offset: Int, length: Int) -> Unit)? = null,
    frameTimeoutMs: Long = DEFAULT_FRAME_TIMEOUT_MS,
    nowMs: () -> Long = SystemClock::elapsedRealtime,
) {
    val fftSize = SdrSession.DEFAULT_FFT_SIZE
    val bytes = ByteArray(fftSize * 2)
    val iq = FloatArray(fftSize * 2)
    while (currentCoroutineContext().isActive) {
        val frameStartedAtMs = nowMs()
        var filled = 0
        while (filled < bytes.size) {
            currentCoroutineContext().ensureActive()
            val n = read(bytes, filled, bytes.size - filled)
            if (n <= 0) throw RtlTcpException("rtl_tcp 没有返回数据")
            onIq?.invoke(bytes, filled, n)
            val ageMs = nowMs() - frameStartedAtMs
            if (ageMs < 0L || ageMs > frameTimeoutMs) {
                throw RtlTcpException(FRAME_TIMEOUT_MESSAGE)
            }
            filled += n
        }
        currentCoroutineContext().ensureActive()
        val ageMs = nowMs() - frameStartedAtMs
        if (ageMs < 0L || ageMs > frameTimeoutMs) {
            throw RtlTcpException(FRAME_TIMEOUT_MESSAGE)
        }
        RtlTcpProtocol.decodeIq8(bytes, iq)
        val frame = withContext(Dispatchers.Default) {
            SpectrumAnalyzer.magnitudeSpectrum(iq, fftSize)
        }
        currentCoroutineContext().ensureActive()
        onFrame(frame)
    }
}
