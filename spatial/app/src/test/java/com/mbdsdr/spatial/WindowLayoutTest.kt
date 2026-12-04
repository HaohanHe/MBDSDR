package com.mbdsdr.spatial

import com.mbdsdr.spatial.ui.LayoutOpKind
import com.mbdsdr.spatial.ui.LayoutSide
import com.mbdsdr.spatial.ui.WindowLayout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class WindowLayoutTest {

    private val companions = WindowLayout.companions

    @Test
    fun definesFourCompanionWindowsWithUniqueIdsAndTags() {
        assertEquals(4, companions.size)
        val ids = listOf(WindowLayout.SKY_ID) + companions.map { it.id }
        assertEquals(ids.size, ids.toSet().size)
        assertEquals(companions.size, companions.map { it.tag }.toSet().size)
        assertTrue(companions.all { it.tag.isNotBlank() })
        assertTrue(companions.none { it.id == WindowLayout.SKY_ID })
    }

    @Test
    fun defaultSizesMatchDocumentedLayout() {
        val sizes = companions.associate { it.id to (it.widthDp to it.heightDp) }

        assertEquals(560 to 300, sizes["spectrum"])
        assertEquals(620 to 420, sizes["archive"])
        assertEquals(520 to 320, sizes["station"])
        assertEquals(560 to 620, sizes[WindowLayout.TASK_ID])
    }

    @Test
    fun workbenchIsACompactStageAnchoredControlPanel() {
        val spec = WindowLayout.WORKBENCH_SPEC

        assertEquals(820 to 500, spec.widthDp to spec.heightDp)
        assertEquals("immersive-sky", spec.anchorId)
        // 工作台意图偏左，把右侧留给望远镜；6.2.8 实测仍居中落位。
        assertEquals(LayoutSide.LEFT, spec.side)
        assertEquals("mbdsdr-workbench", spec.tag)
    }

    @Test
    fun everyCompanionAnchorsToAnExistingWindow() {
        val known = setOf(WindowLayout.SKY_ID) + companions.map { it.id }

        for (spec in companions) {
            assertTrue(spec.id, spec.anchorId in known)
            assertNotEquals(spec.id, spec.anchorId)
        }
    }

    @Test
    fun companionLayoutKeepsRelativePlacement() {
        val spectrum = WindowLayout.companion("spectrum")!!
        val archive = WindowLayout.companion("archive")!!
        val station = WindowLayout.companion("station")!!
        val task = WindowLayout.companion(WindowLayout.TASK_ID)!!

        assertEquals(WindowLayout.SKY_ID, spectrum.anchorId)
        assertEquals(LayoutSide.RIGHT, spectrum.side)
        assertEquals(WindowLayout.SKY_ID, archive.anchorId)
        assertEquals(LayoutSide.BELOW, archive.side)
        // 站址窗挂在回看窗下方，而不是直接从头顶垂下。
        assertEquals(archive.id, station.anchorId)
        assertEquals(LayoutSide.BELOW, station.side)
        // 任务窗挂在回看窗右侧；固定 tag 保证重复打开只复用。
        assertEquals(archive.id, task.anchorId)
        assertEquals(LayoutSide.RIGHT, task.side)
        assertTrue(task.tag.isNotBlank())
    }

    @Test
    fun resetPlanClosesCompanionsWithoutReopeningWallOfWindows() {
        val plan = WindowLayout.resetPlan()

        assertEquals(companions.size, plan.size)
        assertTrue(plan.all { it.kind == LayoutOpKind.CLOSE })
        assertEquals(companions.map { it.id }, plan.map { it.spec.id })
    }

    @Test
    fun resetPlanIsPureAndNeverTouchesSkyWindow() {
        val first = WindowLayout.resetPlan()
        val second = WindowLayout.resetPlan()

        assertEquals(first, second)
        assertTrue(first.none { it.spec.id == WindowLayout.SKY_ID })
    }

    @Test
    fun unknownCompanionIdReturnsNull() {
        assertEquals(null, WindowLayout.companion("missing"))
    }
}
