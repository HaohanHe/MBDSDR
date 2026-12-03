package com.mbdsdr.spatial

import com.mbdsdr.spatial.sky.SkyTour
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 演示讲解必须和「实际指向的那颗星」一致。
 *
 * 背景：固定冬夜星历下，南河三可能落在地平线下，导览会用别的恒星补齐。
 * 旧脚本把站名硬编码成「南河三」，结果 HUD 标题是「毕宿五」、讲解却念南河三。
 * 这里锁住规则：诗句只能来自同一颗星，查不到就只报种类和高度。
 */
class DemoScriptTest {

    private fun stop(
        name: String,
        zh: String,
        kind: String = "恒星",
        altDeg: Double = 35.0,
    ) = SkyTour.Stop(name, zh, kind, altDeg, 120.0)

    @Test
    fun knownStarKeepsItsOwnPoeticLine() {
        val line = demoTourLine(stop("Betelgeuse", "参宿四"), 1)
        assertTrue(line.contains("第 2 站"))
        assertTrue(line.contains("参宿四"))
        assertTrue(line.contains("红超巨星"))
        assertFalse("不能把别的星的诗句安过来", line.contains("南河三"))
        assertFalse(line.contains("冬夜大三角"))
    }

    @Test
    fun aldebaranKeepsItsOwnLine() {
        val line = demoTourLine(stop("Aldebaran", "毕宿五"), 3)
        assertTrue(line.contains("毕宿五"))
        assertTrue(line.contains("金牛"))
        assertFalse("有诗句时不要退回高度播报", line.contains("此刻高度"))
    }

    @Test
    fun unknownStarFallsBackToHonestFacts() {
        val line = demoTourLine(stop("Alhena", "井宿三", altDeg = 41.4), 3)
        assertTrue(line.contains("第 4 站"))
        assertTrue(line.contains("井宿三"))
        assertTrue("未知星只报种类和高度", line.contains("41°"))
        assertFalse(line.contains("南河三"))
        assertFalse(line.contains("金色灯塔"))
    }
}
