package com.mbdsdr.spatial.poetics

import java.util.zip.CRC32

/**
 * 事实层的天象指纹：塔罗只吃这一份输入，不额外取任何数据。
 *
 * [minuteBucket] 是 UTC 分钟桶，[siteKey] 是站址键，[visibleTargets] 是当前
 * 真正在地平线以上且数据可用的目标名集合。
 */
data class SkyFingerprint(
    val minuteBucket: Long,
    val siteKey: String,
    val visibleTargets: Set<String>,
)

/**
 * 一张牌：牌名 + 绑定的真实目标 + 一句诗 + 一句能立刻做的动作。
 *
 * [target] 只能是真实天象目标名，不许是「好运」「未来」这类无对应物的词。
 */
data class TarotCard(
    val id: Int,
    val nameZh: String,
    val target: String,
    val poem: String,
    val actionHint: String,
)

/**
 * 一次读牌结果：要么目标此刻真的可见，要么如实说没有可指目标。
 *
 * [watermark] 常驻，和 [text] 分开存，避免文案层把它连同正文一起改掉。
 */
data class TarotReading(
    val card: TarotCard,
    val targetVisible: Boolean,
    val text: String,
    val watermark: String,
)

/**
 * 星象塔罗：确定性叙事壳，只指路，不预测。
 *
 * 三条硬约束：
 * - 同一 [SkyFingerprint] 永远给同一张牌与同一段文案（无随机、无网络、无文件）；
 * - 每张牌绑定一个真实目标，选中的牌必须是此刻可见的目标，一张都不可见时
 *   明说「此刻没有对应的可指目标」，不编造目标；
 * - 水印 [WATERMARK] 常驻，文案不写医疗/财务/生死/预测承诺。
 */
object Tarot {
    const val WATERMARK = "叙事娱乐 · 不是预测"

    /** 22 张大阿卡纳，每张绑定一个不重复的真实目标。 */
    val deck: List<TarotCard> = listOf(
        TarotCard(0, "愚者", "天狼星", "冬夜最亮的一颗，正等着你抬头", "抬手对准它，看清就好"),
        TarotCard(1, "魔术师", "水星", "它离太阳太近，只在暮色里露个面", "对准它，看那一点微光"),
        TarotCard(2, "女祭司", "月球", "月亮不解释，它只是照着你的手", "对准月亮，慢慢看"),
        TarotCard(3, "女皇", "金星", "金星挂着，亮得不需要名字", "抬手对准它，停一会儿"),
        TarotCard(4, "皇帝", "太阳", "它每天都升起来，也每天落下去", "对准它，看一眼就好"),
        TarotCard(5, "教皇", "木星", "木星走得很慢，慢得像一句老话", "对准它，看它缓缓移动"),
        TarotCard(6, "恋人", "织女星", "夏夜头顶的织女，隔着银河等谁", "对准织女，停一会儿"),
        TarotCard(7, "战车", "火星", "火星带着一点红，稳稳走过夜空", "抬手对准它，看清那点红"),
        TarotCard(8, "力量", "心宿二", "天蝎之心的红光，比传说更安静", "对准这颗红星，安静地看"),
        TarotCard(9, "隐者", "土星", "土星提着光环，独自行走在黄道", "对准它，看光环的边"),
        TarotCard(10, "命运之轮", "北极星", "它几乎不动，所有转动都绕着它", "抬手对准它，再看别处也不迟"),
        TarotCard(11, "正义", "角宿一", "室女手里的麦穗，衡量夜里的光", "对准它，看看它此刻的位置"),
        TarotCard(12, "倒吊人", "参宿四", "猎户的肩头，红色在慢慢呼吸", "抬手对准它，看得久一点"),
        TarotCard(13, "死神", "猎户座", "猎户仍旧升起，腰带还在原处", "对准它，慢慢看"),
        TarotCard(14, "节制", "天津四", "天鹅尾端的白点，是夏夜的桥头", "抬手对准它，看一眼夜空"),
        TarotCard(15, "恶魔", "毕宿五", "金牛的眼睛，红得坦率又古老", "对准它，看这颗红色的眼睛"),
        TarotCard(16, "塔", "大角星", "牧夫座的那颗亮星，橙黄而且很老", "抬手对准它，停住视线"),
        TarotCard(17, "星星", "五车二", "御夫肩上的金黄，像夜里留的灯", "对准它，看它还亮着"),
        TarotCard(18, "月亮", "南河三", "小犬的眼睛，紧跟着猎人的脚步", "抬手对准它，看它跟着谁"),
        TarotCard(19, "太阳", "轩辕十四", "狮子心脏的蓝白，低低地亮着", "对准它，看清那点蓝白"),
        TarotCard(20, "审判", "北落师门", "南鱼嘴边的那颗，安静得快要被忘记", "抬手对准它，独自看一会儿"),
        TarotCard(21, "世界", "老人星", "南方低空的老人，只肯露一小会儿", "对准它，看一小会儿"),
    )

    /** 稳定指纹键：同一分钟桶 + 同一站址 → 同一字符串，用来喂 CRC32。 */
    fun fingerprintKey(fp: SkyFingerprint): String = "${fp.minuteBucket}|${fp.siteKey}"

    /**
     * 读一张牌：CRC32 决定起始牌位，从该位环形扫描，取第一张目标此刻可见的牌。
     * 扫完一圈都不可见时仍返回起始牌，但如实标记 [TarotReading.targetVisible] 为 false。
     */
    fun read(fp: SkyFingerprint): TarotReading = scan(fp, startIndex(fingerprintKey(fp)))

    /**
     * 下一张牌：从 [afterId] 的后一张开始按同一规则环形扫描。
     *
     * 挥手「下一张牌」用它；仍然只落在可见目标上，扫完一圈没有可见目标时
     * 停在后一张牌并如实说「此刻指不到」——不为了「下一张」去编一个目标。
     */
    fun next(fp: SkyFingerprint, afterId: Int): TarotReading {
        val size = deck.size
        val start = ((afterId + 1) % size + size) % size
        return scan(fp, start)
    }

    /** 从 [start] 位开始环形扫描第一张可见牌；全不可见时返回起始牌并标 false。 */
    private fun scan(fp: SkyFingerprint, start: Int): TarotReading {
        val size = deck.size
        for (step in 0 until size) {
            val card = deck[(start + step) % size]
            if (card.target in fp.visibleTargets) {
                return TarotReading(card, true, visibleText(card), WATERMARK)
            }
        }
        val fallback = deck[start]
        return TarotReading(fallback, false, hiddenText(fallback), WATERMARK)
    }

    /** 可见时的正文：牌名、目标、动作都在，读完能直接照做。 */
    private fun visibleText(card: TarotCard): String =
        "${card.nameZh} · ${card.poem} 对准 ${card.target}：${card.actionHint}"

    /** 不可见时的正文：明说没有可指目标，不拿别的目标顶替。 */
    private fun hiddenText(card: TarotCard): String =
        "此刻没有对应的可指目标。${card.nameZh} 指向 ${card.target}，现在看不到它，先看看别的地方。"

    /** 起始牌位：CRC32 取模，再经过一次雪崩混合，避免相邻分钟桶取模后聚在同一张牌上。 */
    private fun startIndex(key: String): Int {
        val crc = CRC32()
        crc.update(key.toByteArray(Charsets.UTF_8))
        val mixed = mix(crc.value.toInt()).toLong() and 0xFFFFFFFFL
        return (mixed % deck.size).toInt()
    }

    /** 纯整数混合：定长、无分配、无随机源。 */
    private fun mix(seed: Int): Int {
        var x = seed
        x = x xor (x ushr 16)
        x *= 0x7FEB352D
        x = x xor (x ushr 15)
        x *= 0x2545F491
        x = x xor (x ushr 16)
        return x
    }
}
