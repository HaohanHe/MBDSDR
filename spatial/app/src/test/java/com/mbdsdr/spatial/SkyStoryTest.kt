package com.mbdsdr.spatial

import com.mbdsdr.spatial.poetics.Narrative
import com.mbdsdr.spatial.poetics.SkyBody
import com.mbdsdr.spatial.poetics.SkyStory
import com.mbdsdr.spatial.poetics.Tarot
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 故事层输入汇总：名字桥接、地平线过滤、指向键与事实层缺测口径。
 *
 * 这里的名字桥接是星表/星历/牌面三方叫法不一致的唯一收敛点，
 * 任何一条桥断掉都会让塔罗「目标永远不可见」，所以逐条钉住。
 */
class SkyStoryTest {

    @Test
    fun visibleTargetsBridgesCatalogNamesToCardNames() {
        val visible = SkyStory.visibleTargets(
            listOf(
                SkyBody("天狼", 31.0),
                SkyBody("月亮", 22.0),
                SkyBody("参宿四", 12.0),
                SkyBody("心宿二", 5.0),
                SkyBody("勾陈一", 40.0),
            ),
        )
        assertTrue("天狼 → 天狼星", "天狼星" in visible)
        assertTrue("月亮 → 月球", "月球" in visible)
        assertTrue("参宿四 → 猎户座", "猎户座" in visible)
        assertTrue("勾陈一 → 北极星", "北极星" in visible)
        assertTrue("同名目标原样保留", "心宿二" in visible)
        // 原名与牌面名共存：参宿四自己也是牌面目标，不能被猎户座吞掉。
        assertTrue("源名本身是牌面目标时必须保留", "参宿四" in visible)
    }

    @Test
    fun belowHorizonAndBadAltitudesAreNotVisible() {
        val visible = SkyStory.visibleTargets(
            listOf(
                SkyBody("天狼", 0.0),
                SkyBody("织女一", -1.0),
                SkyBody("心宿二", Double.NaN),
                SkyBody("角宿一", 91.0),
                SkyBody(" ", 30.0),
            ),
        )
        assertTrue("地平线以下/坏数值/空名一律不算可见：$visible", visible.isEmpty())
    }

    @Test
    fun unknownSourceNameIsKeptVerbatim() {
        assertEquals("织女二", SkyStory.displayNameFor("织女二"))
        assertEquals("天狼星", SkyStory.displayNameFor(" 天狼 "))
    }

    @Test
    fun aimKeysSeparateStarsFromSolarBodies() {
        assertEquals("star:天狼", SkyStory.aimKey("天狼星"))
        assertEquals("star:勾陈一", SkyStory.aimKey("北极星"))
        assertEquals("body:moon", SkyStory.aimKey("月球"))
        assertEquals("body:jupiter", SkyStory.aimKey("木星"))
        assertEquals("star:参宿四", SkyStory.aimKey("猎户座"))
        assertEquals("star:心宿二", SkyStory.aimKey("心宿二"))
    }

    @Test
    fun everyDeckTargetHasAWorkingMapping() {
        Tarot.deck.forEach { card ->
            val key = SkyStory.aimKey(card.target)
            assertTrue(
                "牌 ${card.id} ${card.target} 指向键不合法：$key",
                key.startsWith("star:") || key.startsWith("body:"),
            )
            val source = SkyStory.sourceNameFor(card.target)
            val visible = SkyStory.visibleTargets(listOf(SkyBody(source, 30.0)))
            assertTrue(
                "牌 ${card.id} ${card.target} 的源名 $source 没能回声成牌面名",
                card.target in visible,
            )
        }
    }

    @Test
    fun missingFactsStayUnknownAndAreListed() {
        val facts = SkyStory.facts(
            siteLabel = null,
            siteIsExample = true,
            moonPhaseLabel = null,
            moonIlluminationPct = null,
            planetsKnown = false,
            visiblePlanets = emptyList(),
            cloudKnown = false,
            cloudPct = null,
            lstHours = null,
            targetName = null,
            targetAltDeg = null,
        )
        assertTrue(Narrative.tonightLine(facts).contains("未知"))
        val honesty = Narrative.honestyLine(facts)
        assertTrue("缺测必须点名站址", honesty!!.contains("站址"))
        assertTrue("缺测必须点名云量", honesty.contains("云量"))
        assertTrue("缺测必须点名月相", honesty.contains("月相"))
        assertTrue("缺测必须点名行星", honesty.contains("行星"))
        // 无目标时不硬塞一条「抬手指星」的假目标行。
        assertTrue(SkyStory.beats(facts).none { it.contains("抬手指") })
    }

    @Test
    fun beatsFollowReadingOrder() {
        val facts = SkyStory.facts(
            siteLabel = "观测包站址",
            siteIsExample = false,
            moonPhaseLabel = "满月",
            moonIlluminationPct = 100,
            planetsKnown = true,
            visiblePlanets = listOf("木星", "土星"),
            cloudKnown = true,
            cloudPct = 25,
            lstHours = 21.5,
            targetName = "木星",
            targetAltDeg = 42.4,
        )
        val beats = SkyStory.beats(facts)
        assertEquals(3, beats.size)
        assertTrue(beats[0].startsWith("今夜：满月"))
        assertTrue(beats[1].startsWith("木星：高度 42°"))
        assertEquals("云量 25%", beats[2])
        assertNull("数据齐全时不该再报缺测", Narrative.honestyLine(facts))

        // 示例站址是「事实不完整」，必须多一行点明不是你所在地，并在缺测里点名。
        val demo = facts.copy(siteLabel = "示例站点 A", siteIsExample = true)
        val demoBeats = SkyStory.beats(demo)
        assertEquals(4, demoBeats.size)
        assertTrue("示例站址必须点明不是你所在地", demoBeats[1].contains("不是你所在地"))
        assertTrue(Narrative.honestyLine(demo)!!.contains("站址"))
    }

    @Test
    fun siteKeyIsStableAndAnonymous() {
        val a = SkyStory.siteKey("示例站点 A", 0.0, 0.0)
        val b = SkyStory.siteKey("示例站点 A", 0.0, 0.0)
        assertEquals(a, b)
        assertEquals("示例站点 A|0.00|0.00", a)
        assertEquals("未知站址|0.00|0.00", SkyStory.siteKey("  ", 0.0, 0.0))
    }
}
