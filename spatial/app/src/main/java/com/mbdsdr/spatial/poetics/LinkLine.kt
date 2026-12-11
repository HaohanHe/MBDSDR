package com.mbdsdr.spatial.poetics

import java.util.Locale

/**
 * 链路文案（SDR/GNSS）：把「读到了什么 / 为什么读不到」写成一行。
 *
 * 目的只有一个：SDR 与 GNSS 必须时刻可见，且不可读时不许装作正常。
 * 纯函数，措辞可被单测钉住；不参与任何网络或状态机。
 */
object LinkLine {

    /**
     * 沉浸 HUD 的链路行。
     *
     * - 未配对：明确写 GNSS 状态不可读（SDR 以本机直连状态为准）；
     * - 已配对但还没拿到 `/status`：写等待中，并带上权威端的当前状态文案；
     * - 已配对且拿到：原样转述硬件段，`stale=true` 时追加「上次结果」。
     */
    fun text(
        paired: Boolean,
        hardwareText: String?,
        status: String?,
        stale: Boolean,
    ): String {
        if (!paired) return "链路：未配对桌面网关 · GNSS 状态不可读"
        val hardware = hardwareText?.trim().orEmpty()
        if (hardware.isEmpty()) {
            val why = status?.trim().takeUnless { it.isNullOrEmpty() }
            return "链路：等待桌面 /status" + (why?.let { "（$it）" } ?: "")
        }
        return "链路：" + hardware + if (stale) "（上次结果）" else ""
    }

    /**
     * 星象牌旁的过境下行提示。频点只来自过境目录；名称或频点缺失就返回 null，
     * 不写「随便试试某个频率」。
     */
    fun passLink(name: String?, downlinkHz: Double?, stale: Boolean): String? {
        val pass = name?.trim().takeUnless { it.isNullOrEmpty() } ?: return null
        val hz = downlinkHz?.takeIf { it.isFinite() && it > 0.0 } ?: return null
        return "SDR：" + pass + " 下行 " +
            String.format(Locale.US, "%.4f", hz / 1e6) + " MHz" +
            if (stale) "（上次结果）" else ""
    }
}
