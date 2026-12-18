package com.mbdsdr.spatial.data

import java.util.Locale

/** 「此刻」面板的四行文案。 */
data class StationLines(
    val site: String,
    val time: String,
    val evidence: String,
    val blockers: List<String>,
    val hasSite: Boolean,
)

/**
 * 站址/时刻/证据/阻塞 → 展示文案。
 *
 * 站址来源不是 gnss/manual/gnss-local，或经纬度缺失时，只说「不知道你在哪」，
 * 绝不把缺失坐标渲染成 0.0。
 */
object StationFormat {
    private val KNOWN_SOURCES = setOf("gnss", "manual", "gnss-local")

    /**
     * 站址是否已知：经纬度非空且有限，来源是 gnss/manual/gnss-local。
     * `lines()` 与天空空态共用这一份判断，不出现第二套规则。
     */
    fun hasKnownSite(bundle: SpatialBundle): Boolean {
        val lat = bundle.site.latDeg
        val lon = bundle.site.lonDeg
        return lat != null && lon != null &&
            bundle.site.source in KNOWN_SOURCES &&
            lat.isFinite() && lon.isFinite()
    }

    fun lines(bundle: SpatialBundle?): StationLines {
        if (bundle == null) {
            return StationLines(
                site = "还没有加载观测包",
                time = "—",
                evidence = "—",
                blockers = emptyList(),
                hasSite = false,
            )
        }

        val lat = bundle.site.latDeg
        val lon = bundle.site.lonDeg
        val source = bundle.site.source

        val siteText: String
        val hasSite = hasKnownSite(bundle)
        if (hasSite) {
            val base = String.format(Locale.US, "%.4f, %.4f", lat, lon)
            val alt = bundle.site.altM
                ?.takeIf { it.isFinite() }
                ?.let { String.format(Locale.US, " · %.0f m", it) }
                .orEmpty()
            siteText = "$base$alt（${sourceLabel(source)}）"
        } else {
            siteText = "不知道你在哪（来源：${sourceLabel(source)}）"
        }

        return StationLines(
            site = siteText,
            time = timeText(bundle.time),
            evidence = evidenceText(bundle.evidence),
            blockers = bundle.blockers,
            hasSite = hasSite,
        )
    }

    /**
     * 来源中文名：spec 要求站址窗口显示「GNSS / 手填 / 未知」。
     * `none`/缺失写「未知」，不认识的真实来源保持原样（不臆造归类）。
     *
     * 沉浸 HUD 的权威端站址也用它，确保观测包与网关两条站址路径同一套叫法。
     */
    fun sourceLabel(source: String?): String = when {
        source == "gnss" -> "GNSS"
        source == "manual" -> "手填"
        source == "gnss-local" -> "本地 GNSS 直插"
        source == "none" || source.isNullOrBlank() -> "未知"
        else -> source
    }

    /**
     * 证据来源：内部码 `real_hw` 在「此刻」窗口直接露英文会被当成调试信息，
     * 写成中文 + 括号保留原码；未知码原样保留，不臆造归类。
     */
    private fun evidenceText(evidence: String?): String = when {
        evidence.isNullOrBlank() -> "—"
        evidence == "real_hw" -> "真实硬件采集（real_hw）"
        else -> evidence
    }

    /**
     * 沉浸 HUD 的权威端站址标签（来源 + 定位状态 + 定位年龄 + 陈旧）。
     *
     * `source=gnss` 只说明**这个站址是从 GNSS 来的**；GNSS 现在有没有定位要看
     * `/status.gnss.fix`。已知丢 fix 时必须写「GNSS（未定位）」——否则用户会
     * 把上一次定位的坐标当成此刻的位置。`fix` 未知（没取到状态）不额外加字，
     * 也不猜成已定位。
     *
     * `fixAgeSeconds` 是 `/status.gnss.fix_age_s`：串口还连着但不再出 NMEA 时，
     * 「已定位」这四个字会一直挂着，年龄才看得出这次解有多旧。缺值（老网关 /
     * 非有限数）不加字；负数是权威端时钟回拨，照实说「时刻异常」，绝不写成
     * 「0 秒前」冒充新鲜。
     */
    fun authorityLabel(
        source: String?,
        gnssFix: Boolean?,
        stale: Boolean,
        fixAgeSeconds: Double? = null,
    ): String {
        val label = when {
            source != "gnss" -> sourceLabel(source)
            gnssFix == false -> "GNSS（未定位）"
            else -> "GNSS" + fixAgeText(fixAgeSeconds)
        }
        return "权威端站址 · " + label + (if (stale) " · 上次" else "")
    }

    /** 定位年龄 → 紧凑后缀；只认有限数值，缺值/NaN 不占位。 */
    private fun fixAgeText(seconds: Double?): String {
        if (seconds == null || !seconds.isFinite()) return ""
        if (seconds < 0.0) return " · 定位时刻异常（时钟回拨）"
        if (seconds < 1.0) return " · 刚刚定位"
        if (seconds < 60.0) return " · 定位 ${seconds.toInt()} s 前"
        return " · 定位 ${(seconds / 60.0).toInt()} 分钟前"
    }

    /** 三段分别缺则写 `—`；三段全缺时整行只写一个 `—`。 */
    private fun timeText(time: ObsTime): String {
        val parts = listOf(time.utc, time.source, time.precision)
            .map { it?.takeIf { text -> text.isNotBlank() } ?: "—" }
        return if (parts.all { it == "—" }) "—" else parts.joinToString(" · ")
    }
}
