package com.mbdsdr.spatial

import com.mbdsdr.spatial.ui.ActionPaths
import com.mbdsdr.spatial.ui.InputPath
import com.mbdsdr.spatial.ui.KeyAction
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 判据 23 的表驱动测试：`ActionPaths.table` 是唯一事实源。
 *
 * 这里逐条钉住规范 §8.6 的六个关键动作与入口，任何「悄悄删掉冗余路径」的
 * 改动都会在这里变红，而不是等真机上发现只有一个入口。
 */
class ActionPathsTest {

    @Test
    fun tableCoversEveryDeclaredKeyAction() {
        assertEquals(KeyAction.values().toSet(), ActionPaths.table.keys)
    }

    @Test
    fun tableMatchesSpecRowByRow() {
        // 起停接收没有手势语义：第二入口是头显独立 SDR 窗口，不是「计划中的手势」。
        assertEquals(
            setOf(InputPath.HUD, InputPath.WINDOW),
            ActionPaths.table[KeyAction.START_RECEIVE],
        )
        assertEquals(
            setOf(InputPath.HUD, InputPath.WINDOW),
            ActionPaths.table[KeyAction.STOP_RECEIVE],
        )
        assertEquals(
            setOf(InputPath.GESTURE, InputPath.HUD),
            ActionPaths.table[KeyAction.FLIP_TAROT],
        )
        assertEquals(
            setOf(InputPath.GESTURE, InputPath.HUD, InputPath.WINDOW),
            ActionPaths.table[KeyAction.AIM_TARGET],
        )
        assertEquals(
            setOf(InputPath.HUD, InputPath.SYSTEM),
            ActionPaths.table[KeyAction.EXIT_IMMERSIVE],
        )
        assertEquals(
            setOf(InputPath.GESTURE, InputPath.HUD),
            ActionPaths.table[KeyAction.OPEN_WORKBENCH],
        )
    }

    @Test
    fun noActionViolatesRedundancy() {
        assertEquals(emptyList<KeyAction>(), ActionPaths.violations())
    }

    @Test
    fun pathsAndMissingForReportGaps() {
        assertEquals(
            setOf(InputPath.HUD, InputPath.SYSTEM),
            ActionPaths.paths(KeyAction.EXIT_IMMERSIVE),
        )
        assertEquals(
            setOf(InputPath.GESTURE, InputPath.HUD, InputPath.WINDOW),
            ActionPaths.paths(KeyAction.AIM_TARGET),
        )
        assertEquals(
            setOf(InputPath.GESTURE, InputPath.HUD),
            ActionPaths.paths(KeyAction.FLIP_TAROT),
        )
        // 六个动作都已达标，缺额为 0；口径是「2 - 入口数，负数按 0」，不返回负数
        KeyAction.values().forEach { action ->
            assertEquals(0, ActionPaths.missingFor(action))
            assertTrue(ActionPaths.missingFor(action) >= 0)
        }
    }

    @Test
    fun gestureActionsAreExactlyTheWiredOnes() {
        // 只登记已经接真实手部帧的三个动作；起停接收没有手势语义。
        assertEquals(
            setOf(
                KeyAction.FLIP_TAROT,
                KeyAction.AIM_TARGET,
                KeyAction.OPEN_WORKBENCH,
            ),
            ActionPaths.gestureActions(),
        )
        assertTrue(KeyAction.EXIT_IMMERSIVE !in ActionPaths.gestureActions())
        assertTrue(KeyAction.START_RECEIVE !in ActionPaths.gestureActions())
        assertTrue(KeyAction.STOP_RECEIVE !in ActionPaths.gestureActions())
    }

    @Test
    fun violationsOfRejectsSingleEntryTable() {
        // 反例：每条动作只登记 HUD 一条入口——全是「只有一个入口」，必须判红
        val singleEntry = KeyAction.values().associateWith { setOf(InputPath.HUD) }
        assertEquals(KeyAction.values().toList(), ActionPaths.violationsOf(singleEntry))

        // 反例：手势成了唯一出口，同样是违规
        val gestureOnly = KeyAction.values().associateWith { setOf(InputPath.GESTURE) }
        assertEquals(KeyAction.values().toList(), ActionPaths.violationsOf(gestureOnly))

        // 反例：漏登记（表里没有该动作）按零入口算，其余五个动作一并判红
        assertEquals(
            listOf(
                KeyAction.STOP_RECEIVE,
                KeyAction.FLIP_TAROT,
                KeyAction.AIM_TARGET,
                KeyAction.EXIT_IMMERSIVE,
                KeyAction.OPEN_WORKBENCH,
            ),
            ActionPaths.violationsOf(
                mapOf(KeyAction.START_RECEIVE to setOf(InputPath.HUD, InputPath.PHONE)),
            ),
        )
    }
}
