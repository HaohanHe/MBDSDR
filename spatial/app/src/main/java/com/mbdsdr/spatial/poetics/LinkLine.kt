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
     *
     * 给了 AOS/LOS/现在时刻时，若正处过境窗口就标「正在过境」——同一个频点，
     * 「现在能收」和「过一会儿能收」是两回事；缺少窗口信息时不猜，保持原样。
     */
    fun passLink(
        name: String?,
        downlinkHz: Double?,
        stale: Boolean,
        passRiseUnix: Long = 0L,
        passLosUnix: Long = 0L,
        nowUnix: Long = 0L,
    ): String? {
        val pass = name?.trim().takeUnless { it.isNullOrEmpty() } ?: return null
        val hz = downlinkHz?.takeIf { it.isFinite() && it > 0.0 } ?: return null
        val inProgress = passRiseUnix > 0L && passLosUnix >= passRiseUnix &&
            nowUnix > 0L && nowUnix in passRiseUnix..passLosUnix
        val notes = listOfNotNull(
            if (inProgress) "正在过境" else null,
            if (stale) "上次结果" else null,
        )
        val suffix = if (notes.isEmpty()) "" else "（${notes.joinToString(" · ")}）"
        return "SDR：" + pass + " 下行 " +
            String.format(Locale.US, "%.4f", hz / 1e6) + " MHz" + suffix
    }

    /**
     * 紧凑 HUD 的 SDR 段（拼在站址/月色那一行末尾）。
     *
     * - 在收：报频率，不重复面板里已有的细节；
     * - 闲置且正处过境窗口（AOS..LOS）：说「正在过境」，这是此刻真正能收的；
     * - 闲置且过境还没开始：报到 AOS 的分钟数（不是到峰值——用户读的是
     *   「什么时候开始」）与下行频点；
     * - 闲置且刚落地平线：如实说刚结束，不再报这条的频点；
     * - 没有过境数据：只写「闲置」，不编一个「即将过境」。
     *
     * 时间只用调用方给的本机分钟桶，不在这里读时钟。老回执没有 LOS 时
     * 退回峰值口径（与 [com.mbdsdr.spatial.net.GatewayFormat.passTargets] 一致）。
     */
    fun sdrSegment(
        running: Boolean,
        centerMhzText: String?,
        passName: String?,
        passRiseUnix: Long = 0L,
        passLosUnix: Long = 0L,
        passPeakUnix: Long = 0L,
        downlinkHz: Double?,
        nowUnix: Long,
        stale: Boolean,
    ): String {
        if (running) {
            val mhz = centerMhzText?.trim().takeUnless { it.isNullOrEmpty() }
            return if (mhz == null) "接收中" else "接收中 $mhz"
        }
        val pass = passName?.trim().takeUnless { it.isNullOrEmpty() } ?: return "闲置"
        if (passRiseUnix <= 0L || nowUnix <= 0L) return "闲置"
        val los = when {
            passLosUnix > 0L -> passLosUnix
            passPeakUnix > 0L -> passPeakUnix
            else -> passRiseUnix
        }
        val hz = downlinkHz?.takeIf { it.isFinite() && it > 0.0 }
        val freq = hz?.let {
            " · " + String.format(Locale.US, "%.4f", it / 1e6) + " MHz"
        }.orEmpty()
        val suffix = if (stale) "（上次结果）" else ""
        return when {
            // 窗口内：这条频率现在就能收，不必写成「下一条」。
            nowUnix in passRiseUnix..los ->
                "闲置 · $pass 正在过境$freq$suffix"
            // 已落地平线（还在 60 s 容差里）：别把刚走过的过境说成「即将」。
            nowUnix > los ->
                "闲置 · $pass 刚刚落地平线$suffix"
            else -> {
                // 向上取整：还剩 59 s 时写「1 分钟后」，不写「0 分钟后」。
                val minutes = (passRiseUnix - nowUnix + 59L) / 60L
                val base = if (minutes <= 0L) {
                    "闲置 · 下一条过境 $pass 就在此刻"
                } else {
                    "闲置 · 下一条过境 $pass $minutes 分钟后"
                }
                base + freq + suffix
            }
        }
    }
}
