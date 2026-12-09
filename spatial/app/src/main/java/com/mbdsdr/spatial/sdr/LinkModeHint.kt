package com.mbdsdr.spatial.sdr

/**
 * 卫星下行链路 → SDR 面板的诚实提示。
 *
 * 只做「这颗星的链路是什么、该按哪种解调去听/解」的映射，不自动开始接收、
 * 不按默认值猜解调；未知或空模式必须如实说未知。
 */
object LinkModeHint {

    data class Hint(val title: String, val action: String)

    fun forMode(mode: String?): Hint? {
        val normalized = mode?.trim()?.lowercase().orEmpty()
        if (normalized.isEmpty()) return null
        return when (normalized) {
            "sstv" -> Hint(
                title = "SSTV 图像",
                action = "开始接收后打开「SSTV 解码」；也可录 IQ8 后离线解码",
            )
            "apt" -> Hint(
                title = "NOAA APT 云图",
                action = "开始接收后打开「APT 解码」（NFM ±17 kHz 信道）",
            )
            "lrpt" -> Hint(
                title = "Meteor LRPT",
                action = "面板内暂无 LRPT 解调，只能录音；不要按 APT 硬解",
            )
            "nfm" -> Hint(title = "NFM 语音/数据", action = "用 NFM 收听")
            "wfm" -> Hint(title = "WFM 广播", action = "用 WFM 收听")
            "am" -> Hint(title = "AM", action = "用 AM 收听")
            "usb" -> Hint(
                title = "USB（SSB）",
                action = "用 USB 收听；SSTV 还需先确认载波偏移",
            )
            "lsb" -> Hint(
                title = "LSB（SSB）",
                action = "用 LSB 收听；SSTV 还需先确认载波偏移",
            )
            else -> Hint(
                title = "未知链路：$normalized",
                action = "不按默认解调猜；请先核对卫星目录",
            )
        }
    }
}
