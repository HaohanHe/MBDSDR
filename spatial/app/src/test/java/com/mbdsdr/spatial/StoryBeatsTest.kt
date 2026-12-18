package com.mbdsdr.spatial

import com.mbdsdr.spatial.poetics.IntroState
import com.mbdsdr.spatial.poetics.SkyFacts
import com.mbdsdr.spatial.poetics.StoryBeats
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 首戴 3 分钟脚本：时间轴选择、逐步降级、不生成运势判断。 */
class StoryBeatsTest {

    private val fullFacts = SkyFacts(
        siteLabel = "观测包站址",
        siteIsExample = false,
        moonPhaseLabel = "满月",
        moonIlluminationPct = 100,
        planetsKnown = true,
        visiblePlanets = listOf("木星"),
        cloudKnown = true,
        cloudPct = 20,
        lstHours = 21.0,
        targetName = null,
        targetAltDeg = null,
    )

    private fun healthy() = IntroState(
        baseReady = true,
        baseFailure = null,
        handReady = true,
        handReason = null,
        tourAvailable = true,
        tarotAvailable = true,
        gatewayPaired = true,
    )

    @Test
    fun sixBeatsInAscendingTimeCoverThreeMinutes() {
        val beats = StoryBeats.beats(fullFacts, healthy())
        assertEquals(6, beats.size)
        assertEquals(beats.map { it.atSec }.sorted(), beats.map { it.atSec })
        assertTrue(beats.first().atSec == 0)
        assertTrue(beats.last().atSec < StoryBeats.TOTAL_SEC)
        assertTrue(beats.none { it.degraded })
        assertTrue(beats.all { it.line.isNotBlank() })
    }

    @Test
    fun failingStepsDegradeWithReasonAndDoNotStopTheRest() {
        val beats = StoryBeats.beats(
            fullFacts,
            healthy().copy(
                baseReady = false,
                baseFailure = "assets 缺 sky_base.json",
                handReady = false,
                handReason = "手部追踪未授权",
                tourAvailable = false,
                tarotAvailable = false,
                gatewayPaired = false,
            ),
        )
        assertEquals(6, beats.size)
        assertTrue(beats[0].line.contains("assets 缺 sky_base.json"))
        assertTrue(beats[1].line.contains("手部追踪未授权"))
        assertTrue(beats[3].line.contains("导览跳过"))
        assertTrue(beats[4].line.contains("先不翻"))
        assertTrue(beats[5].line.contains("示例站址"))
        // 除「今夜」那句事实文案外，其余失败步骤都如实标降级。
        // 「今夜」写的是缺测=未知，不是不可用，所以它本身不算降级。
        assertTrue(listOf(0, 1, 3, 4, 5).all { beats[it].degraded })
        assertFalse(beats[2].degraded)
        // 失败步骤也保留后续步骤，不中断整段。
        assertTrue(beats.drop(1).any { it.atSec == 50 })
    }

    @Test
    fun beatSelectionFollowsElapsedSeconds() {
        val beats = StoryBeats.beats(fullFacts, healthy())
        assertEquals(0, StoryBeats.beatAt(beats, -5)!!.atSec)
        assertEquals(0, StoryBeats.beatAt(beats, 19)!!.atSec)
        assertEquals(20, StoryBeats.beatAt(beats, 20)!!.atSec)
        assertEquals(150, StoryBeats.beatAt(beats, 179)!!.atSec)
        assertEquals(150, StoryBeats.beatAt(beats, 9_999)!!.atSec)
        assertNull(StoryBeats.beatAt(emptyList(), 10))
    }

    @Test
    fun finishedSwitchesBackToStandingReadout() {
        assertFalse(StoryBeats.finished(StoryBeats.TOTAL_SEC - 1))
        assertTrue(StoryBeats.finished(StoryBeats.TOTAL_SEC))
    }

    @Test
    fun tourAndGatewayBeatsPointAtReachableEntries() {
        val beats = StoryBeats.beats(fullFacts, healthy())
        // 导览在控制台里；文案必须指到「控制台 → 导览」，不能只说「点导览」。
        assertTrue(beats[3].line.contains("控制台"))
        assertTrue(beats[3].line.contains("导览"))
        // 网关配对在工作台里，不能在文案里让用户在 HUD 上找不存在的按钮。
        val unpaired = StoryBeats.beats(
            fullFacts, healthy().copy(gatewayPaired = false),
        )
        assertTrue(unpaired[5].line.contains("工作台"))
        assertTrue(unpaired[5].line.contains("网关"))
        // 配对后指到真的能做的两件事：工作台「今晚」与常驻 SDR/GNSS 链路行，
        // 不能笼统说「台面上的接收」（那会读成「正在接收」）。
        assertTrue(beats[5].line.contains("今晚"))
        assertTrue(beats[5].line.contains("SDR"))
        assertTrue(beats[5].line.contains("GNSS"))
    }

    @Test
    fun introCopyAvoidsFortuneTelling() {
        val banned = listOf("运势", "财运", "预测", "注定", "必将")
        val beats = StoryBeats.beats(fullFacts, healthy())
        beats.forEach { beat ->
            banned.forEach { word ->
                assertFalse("开场第 ${beat.atSec}s 含禁词 $word：${beat.line}", beat.line.contains(word))
            }
        }
    }
}
