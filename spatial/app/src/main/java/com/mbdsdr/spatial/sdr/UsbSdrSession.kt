package com.mbdsdr.spatial.sdr

import android.content.Context
import android.hardware.usb.UsbDevice
import com.mbdsdr.spatial.net.RtlTcpException
import com.mbdsdr.spatial.sdr.usb.Fc0012Tuner
import com.mbdsdr.spatial.sdr.usb.Rtl2832uDevice
import com.mbdsdr.spatial.sdr.usb.UsbDeviceSdrTransport
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * 本地 USB 直插的 RTL2832U + FC0012 SDR 会话（U2）。
 *
 * - 与网关 rtl_tcp 的 [SdrSession] 同形（[SdrSource]）：`readIq` / `retune` / `close` / `info`；
 * - **不申请网关租约**（不同物理设备），也不改网关 /status 契约——「网关不碰 dongle」不破；
 * - 只支持 FC0012（用户实测 dongle）；频率上限按 FC0012 实测上界 948.5MHz 校验；
 * - 不把 USB 当 rtl_tcp 的替代品：头显里同一时刻只有一个 SDR 源（由 SdrPanel 切源时先关旧会话）。
 *
 * 诚实边界：USB 读回的 I/Q 由设备层直接交付给既有 SpectrumAnalyzer/解调链（零改动复用）。
 * 本类只在另一台电脑的手机 OTG 上可验；PICO 真机未验证。
 */
class UsbSdrSession(
    context: Context,
    device: UsbDevice,
) : SdrSource {
    private val transport = UsbDeviceSdrTransport(context, device)
    private val driver = Rtl2832uDevice(transport)
    private val stateLock = Any()
    private val tuneLock = Any()

    @Volatile
    private var state = STATE_IDLE

    @Volatile
    override var info: SdrSessionInfo? = null
        private set

    /** 诚实标签：SdrPanel 在连接状态里直接显示。 */
    val tunerLabel: String = "RTL2832U + FC0012（本地 USB 直插）"

    fun start(
        centerHz: Long,
        sampleRateHz: Int,
        gainTenthDb: Int? = null,
        ppm: Int = 0,
    ): SdrSessionInfo {
        synchronized(stateLock) {
            if (state != STATE_IDLE) throw RtlTcpException("本地 SDR 会话已启动或已关闭")
            state = STATE_STARTING
        }
        try {
            if (centerHz < MIN_CENTER_HZ || centerHz > MAX_CENTER_HZ) {
                throw RtlTcpException(
                    "本地 FC0012 频率范围 ${MIN_CENTER_HZ / 1_000_000}–${MAX_CENTER_HZ / 1_000_000.0} MHz，拒绝 $centerHz Hz",
                )
            }
            if (!Rtl2832uDevice.isSupportedSampleRate(sampleRateHz)) {
                throw RtlTcpException("RTL2832U 重采样器不支持的采样率：$sampleRateHz Hz")
            }
            transport.open()?.let { throw RtlTcpException(it) }
            if (!driver.writeReg(
                    Rtl2832uDevice.BLOCK_USBB,
                    Rtl2832uDevice.USB_SYSCTL,
                    0x09,
                    1,
                )
            ) {
                throw RtlTcpException("无法与 RTL2832U 通信：${driver.lastError ?: "设备无响应"}")
            }
            if (!driver.initBaseband()) {
                throw RtlTcpException("基带初始化失败：${driver.lastError ?: "寄存器写失败"}")
            }
            if (driver.probeTuner() != Rtl2832uDevice.TUNER_FC0012) {
                throw RtlTcpException("未发现 FC0012 调谐器（本期本地直插只支持 FC0012；芯片 ID 不符）")
            }
            if (!driver.setI2cRepeater(true)) {
                throw RtlTcpException("I2C 中继开启失败：${driver.lastError ?: "寄存器写失败"}")
            }
            var ok = Fc0012Tuner.init(driver)
            ok = ok && Fc0012Tuner.setGain(driver, gainTenthDb)
            ok = ok && Fc0012Tuner.setFrequency(driver, centerHz)
            driver.setI2cRepeater(false)
            if (!ok) {
                throw RtlTcpException("FC0012 初始化或调谐失败：${driver.lastError ?: "寄存器写失败"}")
            }
            val realRate = driver.setSampleRate(sampleRateHz, ppm)
                ?: throw RtlTcpException("采样率设置失败：${driver.lastError ?: "寄存器写失败"}")
            driver.resetBuffer()
            val built = SdrSessionInfo(
                endpointHost = "local-usb",
                endpointPort = 0,
                tunerType = Rtl2832uDevice.TUNER_FC0012,
                gainCount = Fc0012Tuner.GAINS_TENTH_DB.size,
                centerHz = centerHz,
                sampleRateHz = realRate,
            )
            synchronized(stateLock) {
                if (state != STATE_STARTING) throw RtlTcpException("本地 SDR 会话已停止")
                info = built
                state = STATE_ACTIVE
            }
            return built
        } catch (e: Exception) {
            closeSync()
            throw e
        }
    }

    override fun readIq(buffer: ByteArray, offset: Int, length: Int): Int {
        if (state == STATE_CLOSED) throw RtlTcpException("本地 SDR 会话已关闭")
        if (state != STATE_ACTIVE) throw RtlTcpException("本地 SDR 会话未启动")
        if (length <= 0) return 0
        val got = transport.bulkRead(buffer, offset, length, BULK_TIMEOUT_MS)
        if (got < 0) {
            throw RtlTcpException("本地 USB 批量读失败（设备已断开或传输错误）")
        }
        return got
    }

    override fun retune(centerHz: Long) {
        if (state != STATE_ACTIVE) throw RtlTcpException("本地 SDR 会话未启动或已关闭")
        if (centerHz < MIN_CENTER_HZ || centerHz > MAX_CENTER_HZ) {
            throw RtlTcpException(
                "本地 FC0012 频率范围 ${MIN_CENTER_HZ / 1_000_000}–${MAX_CENTER_HZ / 1_000_000.0} MHz，拒绝 $centerHz Hz",
            )
        }
        synchronized(tuneLock) {
            if (!driver.setI2cRepeater(true)) {
                throw RtlTcpException("I2C 中继开启失败：${driver.lastError ?: "寄存器写失败"}")
            }
            val ok = Fc0012Tuner.setFrequency(driver, centerHz)
            driver.setI2cRepeater(false)
            if (!ok) {
                throw RtlTcpException("FC0012 重新调谐失败：${driver.lastError ?: "无合法 PLL 组合"}")
            }
        }
        info = info?.copy(centerHz = centerHz)
    }

    override suspend fun close() = withContext(Dispatchers.IO) {
        closeSync()
    }

    private fun closeSync() {
        synchronized(stateLock) {
            if (state == STATE_CLOSED) return
            state = STATE_CLOSED
        }
        runCatching { driver.setI2cRepeater(false) }
        runCatching { driver.powerOff() }
        transport.close()
        info = null
    }

    companion object {
        const val MIN_CENTER_HZ = 24_000_000L
        /** FC0012 实测上界 948.5MHz（仓库 rtlsdr_params.py:216）。 */
        const val MAX_CENTER_HZ = Fc0012Tuner.MAX_FREQ_HZ
        const val BULK_TIMEOUT_MS = 2_000

        private const val STATE_IDLE = 0
        private const val STATE_STARTING = 1
        private const val STATE_ACTIVE = 2
        private const val STATE_CLOSED = 3
    }
}
