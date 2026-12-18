package com.mbdsdr.spatial

import com.mbdsdr.spatial.poetics.Folklore
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 民俗层：节气映射正确、缺测不猜、文案不生成判断。 */
class FolkloreTest {

    @Test
    fun eclipticLongitudeMatchesKnownSolarPositions() {
        // 春分：太阳赤经 0h、赤纬 0° → 黄经 0°。
        assertEquals(0.0, Folklore.eclipticLongitudeDeg(0.0, 0.0), 0.01)
        // 夏至：赤经 6h（90°）、赤纬 +23.44° → 黄经 90°。
        assertEquals(90.0, Folklore.eclipticLongitudeDeg(90.0, 23.4393), 0.05)
        // 冬至：赤经 18h（270°）、赤纬 -23.44° → 黄经 270°。
        assertEquals(270.0, Folklore.eclipticLongitudeDeg(270.0, -23.4393), 0.05)
        assertTrue(Folklore.eclipticLongitudeDeg(Double.NaN, 0.0).isNaN())
    }

    @Test
    fun solarTermsFollowTheFifteenDegreeRule() {
        assertEquals("春分", Folklore.solarTerm(0.0))
        assertEquals("春分", Folklore.solarTerm(14.9))
        assertEquals("清明", Folklore.solarTerm(15.0))
        assertEquals("夏至", Folklore.solarTerm(90.0))
        assertEquals("秋分", Folklore.solarTerm(180.0))
        assertEquals("冬至", Folklore.solarTerm(270.0))
        assertEquals("立冬", Folklore.solarTerm(225.0))
        // 359° 属于惊蛰（345°–360°），不是春分。
        assertEquals("惊蛰", Folklore.solarTerm(359.9))
        assertNull("非有限值不猜节气", Folklore.solarTerm(Double.NaN))
        assertNull("负角度不猜节气", Folklore.solarTerm(-1.0))
    }

    @Test
    fun termLineReportsLongitudeWithoutInventing() {
        assertEquals("节气：立冬（黄经 225°）", Folklore.termLine(225.4))
        assertNull(Folklore.termLine(null))
        assertNull(Folklore.termLine(Double.NaN))
    }

    @Test
    fun moonAndConstellationLinesKeepMissingAsMissing() {
        assertEquals("月相：满月 · 照亮 100%", Folklore.moonLine("满月", 100))
        assertEquals("月相：满月", Folklore.moonLine("满月", null))
        assertNull(Folklore.moonLine(null, null))
        assertNull(Folklore.moonLine("", 120))
        assertEquals("星座：猎户座", Folklore.constellationLine("猎户座"))
        assertNull(Folklore.constellationLine("  "))
    }

    @Test
    fun linesAreOrderedAndSkipMissingItems() {
        val lines = Folklore.lines(225.0, "满月", 100, "猎户座")
        assertEquals(listOf("节气：立冬（黄经 225°）", "月相：满月 · 照亮 100%", "星座：猎户座"), lines)
        assertTrue(Folklore.lines(null, null, null, null).isEmpty())
        assertEquals(
            "民俗层已开启 · 节气：立冬（黄经 225°）",
            Folklore.hudLine(Folklore.lines(225.0, null, null, null)),
        )
        // 没有可用条目时也必须保留标注，判据 24 要求逐字可见。
        assertEquals("民俗层已开启", Folklore.hudLine(emptyList()))
    }

    @Test
    fun folkloreCopyDoesNotJudge() {
        val banned = listOf("运势", "吉凶", "宜忌", "财运", "健康", "预测", "必")
        val all = Folklore.lines(225.0, "满月", 100, "猎户座") +
            listOf(Folklore.HUD_LABEL, Folklore.hudLine(Folklore.lines(0.0, "新月", 0, null)))
        all.forEach { line ->
            banned.forEach { word ->
                assertTrue("民俗层文案含判断词 $word：$line", !line.contains(word))
            }
        }
    }
}
