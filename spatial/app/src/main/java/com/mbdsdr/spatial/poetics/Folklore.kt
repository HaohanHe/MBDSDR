package com.mbdsdr.spatial.poetics

import java.util.Locale

/**
 * 民俗层（可选，默认关闭）：只做文化映射，不做判断。
 *
 * 硬约束（spec §8.5 / 判据 24）：
 * - 只输出节气、月相、星座名这类文化叫法；
 * - 不生成运势、吉凶、宜忌、财运、健康等结论，也不替用户做决定；
 * - 不替代任何天文数字：节气由太阳黄经推得，月相沿用事实层。
 *
 * 为什么不做干支日：干支日需要离线可核验的历法锚点，仓库里没有经三方
 * 校验的数据文件；宁可不写，也不编一个「看起来像」的干支。
 */
object Folklore {

    /** 开启后 HUD 常驻的标注（判据 24 要求逐字可见）。 */
    const val HUD_LABEL = "民俗层已开启"

    /** 24 节气，按太阳黄经 0°（春分）起、每 15° 一个。 */
    private val TERMS = listOf(
        "春分", "清明", "谷雨", "立夏", "小满", "芒种",
        "夏至", "小暑", "大暑", "立秋", "处暑", "白露",
        "秋分", "寒露", "霜降", "立冬", "小雪", "大雪",
        "冬至", "小寒", "大寒", "立春", "雨水", "惊蛰",
    )

    /** 黄赤交角（度）。与星表/星历同一取值口径，不另引一套常数。 */
    private const val OBLIQUITY_DEG = 23.4393

    private fun norm360(v: Double): Double = ((v % 360.0) + 360.0) % 360.0

    /**
     * 由赤经/赤纬求太阳黄经（度）。
     *
     * λ = atan2(sinα·cosε + tanδ·sinε, cosα)
     * 只用于节气命名，不参与指向；缺测（非有限）返回 NaN。
     */
    fun eclipticLongitudeDeg(raDeg: Double, decDeg: Double): Double {
        if (!raDeg.isFinite() || !decDeg.isFinite()) return Double.NaN
        val a = Math.toRadians(raDeg)
        val d = Math.toRadians(decDeg)
        val e = Math.toRadians(OBLIQUITY_DEG)
        val lambda = Math.atan2(
            kotlin.math.sin(a) * kotlin.math.cos(e) + kotlin.math.tan(d) * kotlin.math.sin(e),
            kotlin.math.cos(a),
        )
        return norm360(Math.toDegrees(lambda))
    }

    /** 黄经 → 节气名；非有限或越界返回 null，不猜一个最近的节气。 */
    fun solarTerm(eclipticLonDeg: Double): String? {
        if (!eclipticLonDeg.isFinite()) return null
        // 黄经定义域是 [0, 360)；负数/超界说明输入坏了，不归一化后硬套一个节气。
        if (eclipticLonDeg < 0.0 || eclipticLonDeg >= 360.0) return null
        val idx = (eclipticLonDeg / 15.0).toInt()
        return TERMS.getOrNull(idx)
    }

    /** 「节气：立冬（黄经 225°）」；黄经缺测整行返回 null。 */
    fun termLine(eclipticLonDeg: Double?): String? {
        val lon = eclipticLonDeg?.takeIf { it.isFinite() } ?: return null
        val term = solarTerm(lon) ?: return null
        return "节气：" + term + "（黄经 " +
            String.format(Locale.US, "%.0f", norm360(lon)) + "°）"
    }

    /** 「月相：满月 · 照亮 100%」；两项都缺就不写这一行。 */
    fun moonLine(phaseZh: String?, illuminationPct: Int?): String? {
        val name = phaseZh?.takeIf { it.isNotBlank() }
        val pct = illuminationPct?.takeIf { it in 0..100 }
        if (name == null && pct == null) return null
        val parts = ArrayList<String>(2)
        name?.let { parts += it }
        pct?.let { parts += "照亮 $it%" }
        return "月相：" + parts.joinToString(" · ")
    }

    /** 「星座：猎户座」；名称来自星表映射，缺测返回 null。 */
    fun constellationLine(nameZh: String?): String? {
        val name = nameZh?.takeIf { it.isNotBlank() } ?: return null
        return "星座：$name"
    }

    /**
     * 民俗层要显示的行（不含 [HUD_LABEL] 本身，标注由 UI 常驻）。
     * 顺序固定：节气 → 月相 → 星座；缺项不占位。
     */
    fun lines(
        eclipticLonDeg: Double?,
        moonPhaseZh: String?,
        moonIlluminationPct: Int?,
        constellationZh: String?,
    ): List<String> = listOfNotNull(
        termLine(eclipticLonDeg),
        moonLine(moonPhaseZh, moonIlluminationPct),
        constellationLine(constellationZh),
    )

    /** HUD 一行摘要：标注在最前，后面接可用条目；没有条目也保留标注。 */
    fun hudLine(itemLines: List<String>): String {
        if (itemLines.isEmpty()) return HUD_LABEL
        return HUD_LABEL + " · " + itemLines.joinToString(" · ")
    }
}
