package com.mbdsdr.spatial

import com.mbdsdr.spatial.dsp.NfmDemodulator
import com.mbdsdr.spatial.dsp.SpectrumAnalyzer
import com.mbdsdr.spatial.net.RtlTcpClient
import com.mbdsdr.spatial.net.RtlTcpProtocol
import com.mbdsdr.spatial.sdr.SdrFormat
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import kotlin.math.abs

/**
 * 头显 SDR 链的**真机**冒烟：连接本机 rtl_tcp → 调谐 → 读 IQ → FFT → NFM 解调。
 *
 * 默认跳过（无硬件/CI 无棒子时诚实 skip）：只有设置了 `MBDSDR_RTL_TCP=host:port`
 * 才执行。它验证的是 Kotlin 侧真实 socket 路径与协议，不验证 PICO 真机 UI/出声。
 * 只读：不写设备持久状态，也不改 rtl_tcp 的增益表。
 */
class RealSdrHardwareTest {

    private fun endpoint(): Pair<String, Int> {
        val spec = System.getenv("MBDSDR_RTL_TCP")?.trim().orEmpty()
        assumeTrue("未设置 MBDSDR_RTL_TCP，跳过真机 rtl_tcp 用例", spec.isNotEmpty())
        val host = spec.substringBeforeLast(':', "")
        val port = spec.substringAfterLast(':', "").toIntOrNull() ?: 0
        assumeTrue("MBDSDR_RTL_TCP 需要 host:port", host.isNotEmpty() && port in 1..65535)
        return host to port
    }

    @Test
    fun realRtlTcpChainProducesSpectrumAndNonSilentNfmAudio() {
        val (host, port) = endpoint()
        // 本机实测有强 FM 广播的频点；换机器时改环境变量/这里的频率即可。
        val centerHz = 100_100_000L
        val sampleRateHz = 2_400_000
        val fftSize = 1024
        val frames = 64

        RtlTcpClient().use { client ->
            val header = client.connect(host, port)
            assertTrue("tunerType 应为正数，收到 ${header.tunerType}", header.tunerType > 0)
            assertTrue("gainCount 至少 1，收到 ${header.gainCount}", header.gainCount >= 1)

            client.tune(centerHz, sampleRateHz, gainTenthDb = null, ppm = 0)

            val bytes = ByteArray(fftSize * 2 * frames)
            var filled = 0
            val deadline = System.currentTimeMillis() + 15_000
            while (filled < bytes.size) {
                val n = client.readIq(bytes, filled, bytes.size - filled)
                assertTrue("rtl_tcp 提前断开（已读 $filled/${bytes.size}）", n > 0)
                filled += n
                assertTrue("15 秒内没读满 ${frames} 帧", System.currentTimeMillis() < deadline)
            }

            // 用最后一帧算谱；前 63 帧留给 NFM，避免只看 0.4 ms 的偶然值。
            val lastFrame = ByteArray(fftSize * 2)
            System.arraycopy(bytes, bytes.size - lastFrame.size, lastFrame, 0, lastFrame.size)
            val iq = FloatArray(fftSize * 2)
            RtlTcpProtocol.decodeIq8(lastFrame, iq)
            val spectrum = SpectrumAnalyzer.magnitudeSpectrum(iq, fftSize)
            assertEquals(fftSize, spectrum.size)

            val peakHz = SdrFormat.peakFrequencyHz(spectrum, centerHz, sampleRateHz)
            val marginDb = SdrFormat.peakToNoiseDb(spectrum)
            assertNotNull("应能从真实帧估出峰值", peakHz)
            assertNotNull("应能从真实帧算出峰-噪", marginDb)
            // DC 伪峰已被跳过：峰值不该又落回中心 ±2 bin（该采样率下约 ±4.7 kHz）。
            assertTrue(
                "峰值仍被中心 DC 尖峰占住：${peakHz!! / 1e6} MHz",
                abs(peakHz - centerHz) > 5_000.0,
            )
            assertTrue("峰-噪过低（$marginDb dB），可能没信号或增益异常", marginDb!! >= 6.0)
            println("rtl_tcp tuner=${header.tunerType} gains=${header.gainCount}")
            println("peak=${peakHz / 1e6} MHz margin=${marginDb} dB")

            val demod = NfmDemodulator(sampleRateHz, 48_000)
            val out = ShortArray(bytes.size / 2 / demod.decimation + 1)
            val produced = demod.processIq8(bytes, 0, bytes.size, out)
            assertTrue("NFM 应产出音频样本，实际 $produced", produced > 100)
            var sum = 0.0
            for (i in 0 until produced) {
                val v = out[i].toDouble()
                sum += v * v
            }
            val rms = kotlin.math.sqrt(sum / produced)
            println("nfm samples=$produced rms=$rms")
            assertTrue("NFM 音频接近静音（RMS=$rms），可能没信号", rms > 100.0)
        }
    }
}
