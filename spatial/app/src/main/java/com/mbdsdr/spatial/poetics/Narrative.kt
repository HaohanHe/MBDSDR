package com.mbdsdr.spatial.poetics

import java.util.Locale

/**
 * 事实层的只读快照。字段可为 `null` 表示「缺测」，不允许调用方用默认值填空。
 */
data class SkyFacts(
    val siteLabel: String?,
    val siteIsExample: Boolean,
    val moonPhaseLabel: String?,
    val moonIlluminationPct: Int?,
    val planetsKnown: Boolean,
    val visiblePlanets: List<String>,
    val cloudKnown: Boolean,
    val cloudPct: Int?,
    val lstHours: Double?,
    val targetName: String?,
    val targetAltDeg: Double?,
)

/**
 * 叙事文案层（M7.1）：把 [SkyFacts] 翻成短句。
 *
 * 只改写措辞，不产生新数字：句中每个数字都来自事实层字段；缺测写「未知」，
 * 不按「晴天 / 无云 / 今夜可见」这类乐观假设降级（spec §6 判据 20）。
 * 纯函数：无 Android 依赖、无随机、无网络，同一输入必然同一输出。
 */
object Narrative {

    private const val NO_TARGET_HINT = "抬手指一颗星；停一秒，我告诉你它叫什么。"

    fun tonightLine(f: SkyFacts): String {
        val moon = f.moonPhaseLabel?.takeIf { it.isNotBlank() } ?: "月相未知"
        val lit = f.moonIlluminationPct?.let { "照亮 $it%" } ?: "照亮比例未知"
        val planets = when {
            !f.planetsKnown -> "可见行星：未知"
            f.visiblePlanets.isEmpty() -> "可见行星：无（都在地平线下）"
            else -> "可见行星：" + f.visiblePlanets.joinToString("、")
        }
        return "今夜：$moon · $lit · $planets"
    }

    fun siteLine(f: SkyFacts): String? {
        val label = f.siteLabel?.takeIf { it.isNotBlank() }
            ?: return "站址未知：方位不代表你所在地。"
        if (!f.siteIsExample) return null
        return "$label：不是你所在地，方位不代表你家窗外。"
    }

    fun targetLine(f: SkyFacts): String {
        val name = f.targetName?.takeIf { it.isNotBlank() }
        val alt = f.targetAltDeg
        if (name == null || alt == null) return NO_TARGET_HINT
        if (alt < 0.0) return "$name：已落到地平线下"
        val deg = String.format(Locale.US, "%d", Math.round(alt).toInt())
        return "$name：高度 $deg°"
    }

    fun conditionsLine(f: SkyFacts): String {
        val pct = f.cloudPct
        if (!f.cloudKnown || pct == null) return "云量未知"
        return String.format(Locale.US, "云量 %d%%", pct)
    }

    fun honestyLine(f: SkyFacts): String? {
        val missing = mutableListOf<String>()
        if (f.siteLabel.isNullOrBlank() || f.siteIsExample) missing += "站址"
        if (!f.cloudKnown || f.cloudPct == null) missing += "云量"
        if (f.moonPhaseLabel.isNullOrBlank()) missing += "月相"
        if (f.moonIlluminationPct == null) missing += "照亮"
        if (!f.planetsKnown) missing += "行星"
        if (f.targetName.isNullOrBlank() || f.targetAltDeg == null) missing += "目标"
        if (missing.isEmpty()) return null
        return "缺测：" + missing.joinToString(" · ")
    }
}
