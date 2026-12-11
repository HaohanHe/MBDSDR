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

    /**
     * 紧凑 HUD 的 SDR 段（拼在站址/月色那一行末尾）。
     *
     * - 在收：报频率，不重复面板里已有的细节；
     * - 闲置且有下一条过境：报「几分钟后 + 下行频点」——这是此刻真正可做的事；
     * - 闲置且没有过境数据：只写「闲置」，不编一个「即将过境」。
     *
     * 时间只用调用方给的本机分钟桶，不在这里读时钟。
     */
    fun sdrSegment(
        running: Boolean,
        centerMhzText: String?,
        passName: String?,
        passPeakUnix: Long,
        downlinkHz: Double?,
        nowUnix: Long,
        stale: Boolean,
    ): String {
        if (running) {
            val mhz = centerMhzText?.trim().takeUnless { it.isNullOrEmpty() }
            return if (mhz == null) "接收中" else "接收中 $mhz"
        }
        val pass = passName?.trim().takeUnless { it.isNullOrEmpty() } ?: return "闲置"
        if (passPeakUnix <= 0L || nowUnix <= 0L) return "闲置"
        val minutes = (passPeakUnix - nowUnix) / 60
        val base = when {
            minutes < 0L -> "闲置 · 下一条过境 $pass 已过峰值"
            minutes == 0L -> "闲置 · 下一条过境 $pass 就在此刻"
            else -> "闲置 · 下一条过境 $pass $minutes 分钟后"
        }
        val hz = downlinkHz?.takeIf { it.isFinite() && it > 0.0 }
        // 过峰值后不再报频点：那条频率属于已经过去的机会，留着容易被当成「现在能收」。
        val freq = if (minutes >= 0L) {
            hz?.let { " · " + String.format(Locale.US, "%.4f", it / 1e6) + " MHz" }.orEmpty()
        } else {
            ""
        }
        return base + freq + if (stale) "（上次结果）" else ""
    }
}
