package com.mbdsdr.spatial

import com.mbdsdr.spatial.poetics.Narrative
import com.mbdsdr.spatial.poetics.SkyFacts
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 叙事层诚实性：缺测绝不编造（spec §6 判据 20）。
 */
class NarrativeTest {

    private fun facts(
        siteLabel: String? = "示例站",
        siteIsExample: Boolean = false,
        moonPhaseLabel: String? = "满月",
        moonIlluminationPct: Int? = 98,
        planetsKnown: Boolean = true,
        visiblePlanets: List<String> = emptyList(),
        cloudKnown: Boolean = true,
        cloudPct: Int? = 20,
        lstHours: Double? = 21.0,
        targetName: String? = "木星",
        targetAltDeg: Double? = 12.4,
    ) = SkyFacts(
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

    @Test
    fun tonightLineStartsWithTonightAndCarriesMoonNumbers() {
        val line = Narrative.tonightLine(facts(visiblePlanets = listOf("木星", "土星")))
        assertTrue(line.startsWith("今夜："))
        assertTrue(line.contains("满月"))
        assertTrue(line.contains("照亮 98%"))
        assertTrue(line.contains("木星、土星"))
    }

    @Test
    fun missingMoonDataIsUnknownNotGuessed() {
        val line = Narrative.tonightLine(
            facts(moonPhaseLabel = null, moonIlluminationPct = null),
        )
        assertTrue(line.contains("月相未知"))
        assertTrue(line.contains("照亮比例未知"))
    }

    @Test
    fun unknownPlanetsAreNeverWrittenAsNone() {
        val line = Narrative.tonightLine(facts(planetsKnown = false, visiblePlanets = emptyList()))
        assertTrue(line.contains("可见行星：未知"))
        // 「无（」只允许出现在「行星数据已知且确实为空」时
        assertFalse(line.contains("无（"))
        assertFalse(line.contains("可见行星：无"))
    }

    @Test
    fun knownButEmptyPlanetsSayBelowHorizon() {
        val line = Narrative.tonightLine(facts(planetsKnown = true, visiblePlanets = emptyList()))
        assertTrue(line.contains("无（都在地平线下）"))
    }

    @Test
    fun visiblePlanetsAreListedByName() {
        val line = Narrative.tonightLine(facts(visiblePlanets = listOf("金星")))
        assertTrue(line.contains("可见行星：金星"))
    }

    @Test
    fun tonightLineStaysShort() {
        val line = Narrative.tonightLine(
            facts(
                moonPhaseLabel = null,
                moonIlluminationPct = null,
                planetsKnown = true,
                visiblePlanets = listOf("水星", "金星", "火星", "木星", "土星"),
                cloudKnown = false,
                cloudPct = null,
            ),
        )
        assertTrue("文案过长：$line", line.length <= 40)
    }

    @Test
    fun exampleSiteIsDeclaredNotYours() {
        val line = Narrative.siteLine(facts(siteLabel = "示例站", siteIsExample = true))
        assertTrue(line.orEmpty().contains("示例站"))
        assertTrue(line.orEmpty().contains("不是你所在地"))
        // 示例站址不得附带任何方位断言
        for (direction in listOf("北", "东", "南", "西")) {
            assertFalse("示例站文案出现方位断言：$direction", line.orEmpty().contains(direction))
        }
    }

    @Test
    fun trustedSiteHasNothingToExplain() {
        assertNull(Narrative.siteLine(facts(siteLabel = "某观测点", siteIsExample = false)))
    }

    @Test
    fun missingSiteAdmitsUnknownWithoutDirectionClaim() {
        val line = Narrative.siteLine(facts(siteLabel = null, siteIsExample = false))
        assertTrue(line.orEmpty().contains("站址未知"))
        for (direction in listOf("北", "东", "南", "西")) {
            assertFalse("缺站址文案出现方位断言：$direction", line.orEmpty().contains(direction))
        }
    }

    @Test
    fun targetWithoutAimIsAnInvitationNotAGuess() {
        assertEquals(
            "抬手指一颗星；停一秒，我告诉你它叫什么。",
            Narrative.targetLine(facts(targetName = null)),
        )
        assertEquals(
            "抬手指一颗星；停一秒，我告诉你它叫什么。",
            Narrative.targetLine(facts(targetAltDeg = null)),
        )
    }

    @Test
    fun targetBelowHorizonSaysSoWithoutAltitude() {
        val line = Narrative.targetLine(facts(targetName = "土星", targetAltDeg = -3.2))
        assertTrue(line.contains("土星"))
        assertTrue(line.contains("地平线"))
        assertFalse("落到地平线下不该再给高度：$line", line.contains("高度"))
    }

    @Test
    fun targetAltitudeIsRoundedToWholeDegrees() {
        assertEquals("木星：高度 12°", Narrative.targetLine(facts(targetName = "木星", targetAltDeg = 12.4)))
        assertEquals("土星：高度 0°", Narrative.targetLine(facts(targetName = "土星", targetAltDeg = 0.2)))
    }

    @Test
    fun missingCloudNeverClaimsClearSky() {
        val unknownCombo = listOf(
            facts(cloudKnown = false, cloudPct = null),
            facts(cloudKnown = true, cloudPct = null),
            facts(cloudKnown = false, cloudPct = 12),
        )
        for (f in unknownCombo) {
            val line = Narrative.conditionsLine(f)
            assertEquals("云量未知", line)
            assertFalse("缺云量文案不得说晴：$line", line.contains("晴"))
            assertFalse("缺云量文案不得说无云：$line", line.contains("无云"))
        }
    }

    @Test
    fun measuredCloudIsQuotedAsIs() {
        assertEquals("云量 35%", Narrative.conditionsLine(facts(cloudKnown = true, cloudPct = 35)))
    }

    @Test
    fun honestyLineSummarisesMissingFields() {
        val line = Narrative.honestyLine(
            facts(
                moonPhaseLabel = null,
                moonIlluminationPct = null,
                planetsKnown = false,
                cloudKnown = false,
                cloudPct = null,
                targetName = null,
                targetAltDeg = null,
            ),
        )
        assertTrue(line.orEmpty().startsWith("缺测："))
        assertTrue(line.orEmpty().contains("云量"))
        assertTrue(line.orEmpty().contains("行星"))
        assertTrue(line.orEmpty().contains("月相"))
        assertTrue(line.orEmpty().contains("目标"))
    }

    @Test
    fun honestyLineIsNullWhenEverythingIsKnown() {
        assertNull(Narrative.honestyLine(facts(visiblePlanets = listOf("木星"))))
    }

    @Test
    fun exampleSiteCountsAsMissingStation() {
        val line = Narrative.honestyLine(facts(siteLabel = "示例站", siteIsExample = true))
        assertTrue(line.orEmpty().contains("站址"))
    }

    @Test
    fun bannedPhrasesStayOutOfMissingDataCombos() {
        // 行星「已知但为空」是唯一允许出现「可见行星：无（…）」的组合，故本扫描
        // 的每个组合都显式取 planetsKnown=false（缺测），否则会误伤合法分支。
        val combos = listOf(
            facts(
                planetsKnown = false,
                moonPhaseLabel = null,
                moonIlluminationPct = null,
                cloudKnown = false,
                cloudPct = null,
            ),
            facts(planetsKnown = false, cloudKnown = false, cloudPct = null),
            facts(planetsKnown = false, moonPhaseLabel = null),
            facts(
                planetsKnown = false,
                moonPhaseLabel = null,
                moonIlluminationPct = null,
                cloudKnown = true,
                cloudPct = null,
            ),
        )
        for (f in combos) {
            for (line in listOf(Narrative.tonightLine(f), Narrative.conditionsLine(f))) {
                assertFalse("出现禁词「晴朗」：$line", line.contains("晴朗"))
                assertFalse("出现禁词「无云」：$line", line.contains("无云"))
                assertFalse("出现禁词「可见行星：无」：$line", line.contains("可见行星：无"))
            }
        }
    }
}
