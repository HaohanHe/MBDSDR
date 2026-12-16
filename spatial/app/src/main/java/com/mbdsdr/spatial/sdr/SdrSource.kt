package com.mbdsdr.spatial.sdr

/**
 * SdrPanel 消费的 SDR 源统一契约：网关 rtl_tcp（[SdrSession]）与本地 USB 直插
 * （[UsbSdrSession]）同形。`readSpectrumLoop`、解调、录制、音频与 UI 全部只认这一层，
 * 不关心字节来自 TCP 还是 USB 批量端点。
 */
interface SdrSource {
    /** 已建立的会话快照；未启动/已关闭为 null。 */
    val info: SdrSessionInfo?

    /** 读一段原始 I/Q8（短读允许）。未启动/已关闭/断开时抛 [com.mbdsdr.spatial.net.RtlTcpException]。 */
    fun readIq(buffer: ByteArray, offset: Int, length: Int): Int

    /** 活动会话内重调中心频率；未启动/已关闭时抛异常。 */
    fun retune(centerHz: Long)

    /** 关闭会话（幂等）。 */
    suspend fun close()
}
