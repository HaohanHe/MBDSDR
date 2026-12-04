package com.mbdsdr.spatial

import com.mbdsdr.spatial.sky.ExampleSites
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ExampleSitesTest {
    @Test
    fun builtInSitesAreExplicitNeutralExamples() {
        assertEquals(
            listOf(
                Triple(0.0, 0.0, "示例站点 0,0"),
                Triple(10.0, 20.0, "示例站点 A"),
                Triple(-10.0, -20.0, "示例站点 B"),
                Triple(20.0, 40.0, "示例站点 C"),
            ),
            ExampleSites.all,
        )
        assertTrue(ExampleSites.all.all { it.third.startsWith("示例站点") })
    }

    @Test
    fun builtInSitesCoverBothHemispheresWithNeutralLabels() {
        assertTrue(ExampleSites.all.any { it.first > 0 && it.second > 0 })
        assertTrue(ExampleSites.all.any { it.first < 0 && it.second < 0 })
        val labelPattern = Regex("^示例站点 [0-9A-C,]+$")
        assertTrue(ExampleSites.all.all { labelPattern.matches(it.third) })
    }
}
