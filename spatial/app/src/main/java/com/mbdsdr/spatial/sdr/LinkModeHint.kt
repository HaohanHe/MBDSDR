package com.mbdsdr.spatial.sdr

import com.mbdsdr.spatial.dsp.DemodMode

/**
 * 卫星下行链路 → SDR 面板的诚实提示。
 *
 * 只做「这颗星的链路是什么、该按哪种解调去听/解」的映射，不自动开始接收、
 * 不按默认值猜解调；未知或空模式必须如实说未知。
 *
 * `recommended` 只是**预选**：面板可以在用户点了「收听」后把解调切过去，
 * 但仍然要人再点一次开始。它只在本机真的支持该解调时才非空——头显只有
 * NFM/AM/WFM（见 [DemodMode]），所以 SSB/数字链路一律返回 null，
 * 文案也必须说清「头显没有 SSB」，不能承诺面板做不到的事。
 */
object LinkModeHint {

    data class Hint(
        val title: String,
        val action: String,
        val recommended: DemodMode? = null,
    )

    fun forMode(mode: String?): Hint? {
        val normalized = mode?.trim()?.lowercase().orEmpty()
        if (normalized.isEmpty()) return null
        return when (normalized) {
            "sstv" -> Hint(
                title = "SSTV 图像",
                action = "开始接收后打开「SSTV 解码」；也可录 IQ8 后离线解码",
                // 目录只写了 SSTV 没有写调制：FM 转发器用 NFM、HF 用 SSB，
                // 不在这里替用户猜，解调仍由人选。
                recommended = null,
            )
            "apt" -> Hint(
                title = "NOAA APT 云图",
                action = "开始接收后打开「APT 解码」（NFM ±17 kHz 信道）",
                recommended = DemodMode.NFM,
            )
            "lrpt" -> Hint(
                title = "Meteor LRPT",
                action = "面板内暂无 LRPT 解调，只能录音；不要按 APT 硬解",
                recommended = null,
            )
            "nfm" -> Hint(
                title = "NFM 语音/数据",
                action = "用 NFM 收听",
                recommended = DemodMode.NFM,
            )
            "wfm" -> Hint(
                title = "WFM 广播",
                action = "用 WFM 收听",
                recommended = DemodMode.WFM,
            )
            "am" -> Hint(
                title = "AM",
                action = "用 AM 收听",
                recommended = DemodMode.AM,
            )
            "usb" -> Hint(
                title = "USB（SSB）",
                action = "头显只有 NFM/AM/WFM，没有 SSB 解调；这条链路需要在桌面解码，" +
                    "头显这次只能录音",
                recommended = null,
            )
            "lsb" -> Hint(
                title = "LSB（SSB）",
                action = "头显只有 NFM/AM/WFM，没有 SSB 解调；这条链路需要在桌面解码，" +
                    "头显这次只能录音",
                recommended = null,
            )
            else -> Hint(
                title = "未知链路：$normalized",
                action = "不按默认解调猜；请先核对卫星目录",
                recommended = null,
            )
        }
    }
}
