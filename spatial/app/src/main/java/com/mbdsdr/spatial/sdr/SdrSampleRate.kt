package com.mbdsdr.spatial.sdr

import com.mbdsdr.spatial.net.RtlTcpProtocol
import java.util.Locale

/** 一个可选的 I/Q 采样率档位（Hz 与显示文案）。 */
data class SdrSampleRateOption(val hz: Int, val label: String)

/**
 * 头显直连 rtl_tcp 的采样率档位表。
 *
 * 默认仍是 2.4 MS/s，不因为新增低档而改变既有默认；档位只在「开始接收」时
 * 通过 rtl_tcp 0x02 命令下发。250 kS/s 落在 RTL2832U 驱动的低带可用窗口
 * （225 kS/s < f ≤ 300 kS/s）内，适合 NOAA APT（±17 kHz 带宽）：
 * 120 s 原始 IQ8 约 60 MB，而 2.4 MS/s 同长度约 576 MB。
 *
 * 诚实边界：rtl_tcp 协议只收命令、不回读实际采样率；这里只保证命令已按
 * 选中值下发，录制 WAV 头与后续解调链使用同一选中值。设备若拒绝该档，
 * 需从频谱跨度/数据率侧自行发现，本版不做自动探测。
 */
object SdrSampleRates {
    /** 默认采样率（Hz）：与 SdrSession 既有默认一致，保持 2.4 MS/s。 */
    const val DEFAULT_HZ = 2_400_000

    /** 可选档位：低带 250 kS/s + 常用高带档，按从小到大排列。 */
    val all: List<SdrSampleRateOption> = listOf(
        SdrSampleRateOption(250_000, "250 kS/s"),
        SdrSampleRateOption(1_024_000, "1.024 MS/s"),
        SdrSampleRateOption(2_048_000, "2.048 MS/s"),
        SdrSampleRateOption(2_400_000, "2.4 MS/s"),
        SdrSampleRateOption(3_200_000, "3.2 MS/s"),
    )

    val default: SdrSampleRateOption
        get() = all.first { it.hz == DEFAULT_HZ }

    fun find(hz: Int): SdrSampleRateOption? = all.firstOrNull { it.hz == hz }

    /** 显示文案；未知值按 kS/s 原样显示，不猜成邻近档。 */
    fun label(hz: Int): String = find(hz)?.label
        ?: String.format(Locale.US, "%.1f kS/s", hz / 1000.0)

    /** 下发前校验；越界返回可读原因，合法返回 null。 */
    fun validate(hz: Int): String? = when {
        hz < RtlTcpProtocol.MIN_SAMPLE_RATE_HZ ->
            "采样率 $hz Hz 低于 rtl_tcp 下限 " +
                "${RtlTcpProtocol.MIN_SAMPLE_RATE_HZ} Hz"
        hz > RtlTcpProtocol.MAX_SAMPLE_RATE_HZ ->
            "采样率 $hz Hz 高于 rtl_tcp 上限 " +
                "${RtlTcpProtocol.MAX_SAMPLE_RATE_HZ} Hz"
        else -> null
    }
}
