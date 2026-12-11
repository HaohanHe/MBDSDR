package com.mbdsdr.spatial

import com.mbdsdr.spatial.poetics.SkyFingerprint
import com.mbdsdr.spatial.poetics.Tarot
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 星象塔罗：确定性、目标绑定、文案边界与水印常驻。 */
class TarotTest {

    private fun fingerprint(
        minuteBucket: Long,
        visibleTargets: Set<String>,
        siteKey: String = "demo-site",
    ): SkyFingerprint = SkyFingerprint(
        minuteBucket = minuteBucket,
        siteKey = siteKey,
        visibleTargets = visibleTargets,
    )

    @Test
    fun sameFingerprintGivesSameCardAndText() {
        val first = fingerprint(28_684_070L, setOf("木星", "织女星", "月球"))
        val second = fingerprint(28_684_070L, setOf("木星", "织女星", "月球"))

        assertEquals(Tarot.fingerprintKey(first), Tarot.fingerprintKey(second))
        val a = Tarot.read(first)
        val b = Tarot.read(second)
        assertEquals(a.card.id, b.card.id)
        assertEquals(a.text, b.text)
        assertEquals(a.targetVisible, b.targetVisible)
        assertEquals(a.watermark, b.watermark)
    }

    @Test
    fun twoHundredMinuteBucketsCoverAtLeastEightCards() {
        // 牌面必须绑定可见目标，所以「可见目标全开」才能看出哈希分布；
        // 子集可见时只能落在子集对应的牌上，另立一例断言「不黏死」。
        val allTargets = Tarot.deck.map { it.target }.toSet()
        val ids = (0 until 200).map { bucket ->
            Tarot.read(fingerprint(bucket.toLong(), allTargets)).card.id
        }
        val distinct = ids.toSet().size
        assertTrue("覆盖下界：实际 $distinct 张", distinct >= 8)

        val subset = setOf("月球", "土星", "织女星", "木星", "火星", "太阳")
        val subsetIds = (0 until 200).map { bucket ->
            Tarot.read(fingerprint(bucket.toLong(), subset)).card.id
        }
        val allowed = Tarot.deck.filter { it.target in subset }.map { it.id }.toSet()
        assertTrue("必须是子集内的牌", subsetIds.all { it in allowed })
        assertTrue("子集内也不能黏死在一张", subsetIds.toSet().size >= 3)
    }

    @Test
    fun onlyVisibleTargetDecidesTheCard() {
        val reading = Tarot.read(fingerprint(1_000L, setOf("织女星")))
        assertTrue(reading.targetVisible)
        assertEquals("织女星", reading.card.target)
    }

    @Test
    fun emptyVisibleTargetsSaysNoMatchingTarget() {
        val reading = Tarot.read(fingerprint(1_000L, emptySet()))
        assertFalse(reading.targetVisible)
        assertTrue(reading.text.contains("没有对应"))
        assertTrue(reading.card.id in Tarot.deck.indices)
    }

    @Test
    fun nextMovesToADifferentVisibleCardWithoutWrappingAwayFromVisibility() {
        val allTargets = Tarot.deck.map { it.target }.toSet()
        val fp = fingerprint(4_321L, allTargets)
        val first = Tarot.read(fp)
        val second = Tarot.next(fp, first.card.id)
        assertTrue("下一张也必须是可见目标", second.targetVisible)
        assertTrue("下一张不能原地不动", second.card.id != first.card.id)
        val third = Tarot.next(fp, second.card.id)
        assertTrue(third.targetVisible)
        assertTrue(third.card.id != second.card.id)
    }

    @Test
    fun nextWrapsAroundWhenOnlyTheFirstCardIsVisible() {
        val card0 = Tarot.deck[0]
        val fp = fingerprint(9L, setOf(card0.target))
        // 从最后一张往后翻，环形扫描必须回到 0 号牌，而不是被边界卡住。
        val reading = Tarot.next(fp, Tarot.deck.last().id)
        assertTrue(reading.targetVisible)
        assertEquals(card0.id, reading.card.id)
    }

    @Test
    fun nextWithNothingVisibleAdvancesAndSaysNoTarget() {
        val fp = fingerprint(9L, emptySet())
        val after = 7
        val reading = Tarot.next(fp, after)
        assertFalse(reading.targetVisible)
        assertEquals((after + 1) % Tarot.deck.size, reading.card.id)
        assertEquals(Tarot.WATERMARK, reading.watermark)
    }

    @Test
    fun watermarkIsAlwaysTheConstant() {
        assertEquals("叙事娱乐 · 不是预测", Tarot.WATERMARK)
        val visible = Tarot.read(fingerprint(7L, setOf("月球")))
        val hidden = Tarot.read(fingerprint(7L, emptySet()))
        assertEquals(Tarot.WATERMARK, visible.watermark)
        assertEquals(Tarot.WATERMARK, hidden.watermark)
    }

    @Test
    fun deckHasTwentyTwoCardsWithUniqueIdsAndTargets() {
        assertEquals(22, Tarot.deck.size)
        assertEquals(22, Tarot.deck.map { it.id }.toSet().size)
        assertEquals((0..21).toList(), Tarot.deck.map { it.id }.sorted())
        assertEquals(22, Tarot.deck.map { it.target }.toSet().size)
        Tarot.deck.forEach { card ->
            assertTrue("牌 ${card.id} 缺目标", card.target.isNotBlank())
            assertTrue("牌 ${card.id} 缺牌名", card.nameZh.isNotBlank())
            assertTrue("牌 ${card.id} 缺动作提示", card.actionHint.isNotBlank())
        }
    }

    @Test
    fun poemsAvoidDigitsAndBannedWording() {
        val banned = listOf("治疗", "疾病", "财运", "投资", "生死", "一定", "必将", "预测", "运势")
        val digits = ('0'..'9').map { it.toString() }
        Tarot.deck.forEach { card ->
            assertTrue("牌 ${card.id} 诗句过长", card.poem.length <= 30)
            digits.forEach { digit ->
                assertFalse("牌 ${card.id} 诗句含数字 $digit", card.poem.contains(digit))
            }
            banned.forEach { word ->
                assertFalse("牌 ${card.id} 诗句含禁词 $word", card.poem.contains(word))
            }
            assertTrue("牌 ${card.id} 动作提示缺看点", card.actionHint.contains("看") || card.actionHint.contains("对准"))
        }
    }

    @Test
    fun readingTextAvoidsPredictionWording() {
        Tarot.deck.forEach { card ->
            val reading = Tarot.read(fingerprint(card.id.toLong(), setOf(card.target)))
            assertTrue("牌 ${card.id} 正文丢了牌名", reading.text.contains(card.nameZh))
            assertTrue("牌 ${card.id} 正文丢了目标", reading.text.contains(card.target))
            assertTrue("牌 ${card.id} 正文丢了动作", reading.text.contains(card.actionHint))
            assertFalse("牌 ${card.id} 正文含「预测」", reading.text.contains("预测"))
            assertFalse("牌 ${card.id} 正文含「必」", reading.text.contains("必"))
        }
        val hidden = Tarot.read(fingerprint(0L, emptySet()))
        assertFalse(hidden.text.contains("预测"))
        assertFalse(hidden.text.contains("必"))
    }
}
