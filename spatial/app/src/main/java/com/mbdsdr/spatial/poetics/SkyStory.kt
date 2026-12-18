package com.mbdsdr.spatial.poetics

import java.util.Locale

/**
 * 天球上一个「此刻在地平线以上」的目标。
 *
 * [nameZh] 沿用数据源自己的中文口径（星表叫「天狼」，行星叫「月亮」），
 * 不在这里擅自改写成大众叫法；改写只在 [SkyStory] 里做一次。
 */
data class SkyBody(val nameZh: String, val altDeg: Double)

/**
 * 故事层的输入汇总（M7.5）：把「哪个目标真的在地平线以上」算清楚，
 * 再交给 [Narrative] 与 [Tarot]。
 *
 * 为什么要有这一层
 * ----------------
 * 星表、星历、塔罗牌面各用一套中文叫法（天狼 / 天狼星，月亮 / 月球），
 * 直接按名字相等去比对，绝大多数牌会永远显示「目标不可见」。
 * 名字桥接必须只有一处，且可被单测逐条钉住。
 *
 * 纯逻辑：无 Android 依赖、无网络、无随机；输入是什么就只汇总什么。
 */
object SkyStory {

    /** 牌面名 → 数据源可能给出的中文名。没有登记的牌面名就是它自己。 */
    private val sourceNames: Map<String, Set<String>> = mapOf(
        "天狼星" to setOf("天狼"),
        "大角星" to setOf("大角"),
        "织女星" to setOf("织女一"),
        "北极星" to setOf("勾陈一"),
        "老人星" to setOf("老人"),
        "月球" to setOf("月亮"),
        // 猎户座不是一颗星：它的肩/腰带星升起，就算猎户座升起。
        "猎户座" to setOf("参宿四", "参宿七", "参宿五", "参宿一", "参宿二", "参宿三"),
    )

    /** 指向时必须落到一颗具体目标上的牌面名。 */
    private val aimPrimaries: Map<String, String> = mapOf(
        "猎户座" to "参宿四",
    )

    /** 走太阳系星历的牌面名 → [SolarSystem] 的 body id。 */
    private val bodyIds: Map<String, String> = mapOf(
        "太阳" to "sun",
        "月球" to "moon",
        "水星" to "mercury",
        "金星" to "venus",
        "火星" to "mars",
        "木星" to "jupiter",
        "土星" to "saturn",
    )

    /** 牌面名在数据源里的候选名；按声明顺序，第一个用来指向。 */
    fun sourceNamesFor(target: String): Set<String> = sourceNames[target] ?: setOf(target)

    /** 牌面名对应的主数据源名（指向与可见性判定都用它）。 */
    fun sourceNameFor(target: String): String =
        sourceNames[target]?.firstOrNull() ?: target

    /** 数据源中文名 → 牌面名；没登记的叫法原样返回，不强行改写成别的目标。 */
    fun displayNameFor(sourceZh: String): String {
        val name = sourceZh.trim()
        sourceNames.entries.firstOrNull { name in it.value }?.let { return it.key }
        return name
    }

    /**
     * 可见目标集合（牌面口径）。
     *
     * 只认高度 > 0 且数值有限的目标；地平线以下一概不算可见，
     * 不用「大概在那边」凑数。极端高度（>90°）说明输入坏了，也不收。
     *
     * 结果同时保留数据源原名与牌面名：`参宿四` 本身是牌面目标，
     * 不能因为它是 `猎户座` 的代表星就被别名吞掉；反过来 `天狼` 可见时
     * 也要让牌面 `天狼星` 成立。两套叫法共存，才不会有牌永远指不到。
     */
    fun visibleTargets(bodies: List<SkyBody>): Set<String> {
        val visible = bodies.asSequence()
            .filter { it.altDeg.isFinite() && it.altDeg > 0.0 && it.altDeg <= 90.0 }
            .map { it.nameZh.trim() }
            .filter { it.isNotEmpty() }
            .toSet()
        val out = LinkedHashSet(visible)
        for ((card, sources) in sourceNames) {
            if (card !in out && sources.any { it in visible }) out += card
        }
        return out
    }

    /** 可见行星中文名，保持输入顺序并去重；只做过滤，不重排亮度。 */
    fun visiblePlanets(bodies: List<SkyBody>): List<String> =
        bodies.asSequence()
            .filter { it.altDeg.isFinite() && it.altDeg > 0.0 && it.altDeg <= 90.0 }
            .map { it.nameZh.trim() }
            .filter { it.isNotEmpty() }
            .distinct()
            .toList()

    /**
     * 牌面目标的指向键：`body:<id>` 走太阳系，`star:<星表中文名>` 走星表。
     *
     * 输出只依赖输入字符串，调用方据此取真实方位；这里不算天球。
     */
    fun aimKey(target: String): String {
        aimPrimaries[target]?.let { return "star:$it" }
        bodyIds[target]?.let { return "body:$it" }
        return "star:" + sourceNameFor(target)
    }

    /** 站址键：进塔罗指纹，必须稳定且不含姓名/呼号/精确坐标。 */
    fun siteKey(siteLabel: String, latDeg: Double, lonDeg: Double): String {
        val label = siteLabel.trim().ifEmpty { "未知站址" }
        return String.format(Locale.US, "%s|%.2f|%.2f", label, latDeg, lonDeg)
    }

    /**
     * 组装事实层。缺测一律 `null` / `false`，不填默认值：
     * 云量未知就写未知，行星没算出来就不声称「今夜可见行星」。
     */
    fun facts(
        siteLabel: String?,
        siteIsExample: Boolean,
        moonPhaseLabel: String?,
        moonIlluminationPct: Int?,
        planetsKnown: Boolean,
        visiblePlanets: List<String>,
        cloudKnown: Boolean,
        cloudPct: Int?,
        lstHours: Double?,
        targetName: String?,
        targetAltDeg: Double?,
    ): SkyFacts = SkyFacts(
        siteLabel = siteLabel,
        siteIsExample = siteIsExample,
        moonPhaseLabel = moonPhaseLabel,
        moonIlluminationPct = moonIlluminationPct,
        planetsKnown = planetsKnown,
        visiblePlanets = visiblePlanets,
        cloudKnown = cloudKnown,
        cloudPct = cloudPct,
        lstHours = lstHours,
        targetName = targetName,
        targetAltDeg = targetAltDeg,
    )

    /**
     * HUD 的故事节拍：按读的顺序给短句，调用方逐行显示。
     *
     * 顺序固定为「今夜 → 站址（仅示例/未知）→ 目标（仅有目标）→ 云量」，
     * 空项不补占位行，避免 HUD 出现一排「未知」把星空顶掉。
     */
    fun beats(f: SkyFacts): List<String> = buildList {
        add(Narrative.tonightLine(f))
        Narrative.siteLine(f)?.let(::add)
        if (f.targetName != null && f.targetAltDeg != null) add(Narrative.targetLine(f))
        add(Narrative.conditionsLine(f))
    }
}
