package com.mbdsdr.spatial.sdr

/**
 * 跨窗口的 SDR 运行时摘要：只装本机实际状态，不推断天线/信号质量。
 *
 * 面板（独立 Activity）写，天球 HUD（另一个 Activity）读；没有会话时整体
 * 为 null，HUD 明说未连接，而不是显示上一次的旧频率。
 */
data class SdrRuntimeStatus(
    val centerHz: Long,
    val recording: Boolean,
    val listening: Boolean,
    val demodMode: String,
    val dopplerFollow: Boolean,
    /** 当前帧的峰-噪裕度（dB，相对幅度，非 dBm）；还没算出来时为 null。 */
    val peakToNoiseDb: Double? = null,
)

object SdrRuntimeFormat {
    /** 一行 HUD 文案；null 表示没有活动会话。 */
    fun line(status: SdrRuntimeStatus?): String {
        if (status == null) return "未连接（在「工作台」开始接收）"
        val parts = mutableListOf(
            SdrFormat.formatCenterMhz(status.centerHz),
            "接收中",
        )
        if (status.listening) parts += "收听 ${status.demodMode}"
        if (status.recording) parts += "录制中"
        if (status.dopplerFollow) parts += "多普勒跟随"
        status.peakToNoiseDb?.takeIf { it.isFinite() }?.let {
            parts += String.format(java.util.Locale.US, "峰-噪 %.0f dB（相对）", it)
        }
        return parts.joinToString(" · ")
    }
}
