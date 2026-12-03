package com.mbdsdr.spatial

import com.mbdsdr.spatial.task.AssetRefModel
import com.mbdsdr.spatial.task.JvmHeapProbe
import com.mbdsdr.spatial.task.PlaybackSoakModel
import com.mbdsdr.spatial.task.SoakHarness
import com.mbdsdr.spatial.task.SoakPlan
import com.mbdsdr.spatial.task.SoakVerdict
import com.mbdsdr.spatial.task.StabilitySoakRunner
import com.mbdsdr.spatial.task.WindowSoakModel
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class StabilitySoakTest {

    @Test
    fun thirtyMinutePlanMapsToOneThousandEightHundredEquivalentCycles() {
        assertEquals(1800, SoakPlan(30 * 60, 1_000).equivalentCycles)
        assertEquals(3600, SoakPlan(30 * 60, 500).equivalentCycles)
    }

    @Test
    fun equivalentThirtyMinuteSelfCheckPasses() {
        val report = StabilitySoakRunner.runEquivalent30Min(JvmHeapProbe())
        assertEquals(1800, report.cycles)
        assertEquals(SoakVerdict.PASS, report.verdict())
        assertTrue(report.failures.isEmpty())
        assertTrue(report.stateLeaks.isEmpty())
        // 堆只报告不判定；句柄在 JVM 上缺测也不能伪造成 0。
        assertEquals(null, report.fdStart)
        assertTrue(report.summary().contains("1800"))
        assertTrue(report.summary().contains("PASS"))
    }

    @Test
    fun windowModelReusesSameIdAndKeepsStateAcrossCloseReopen() {
        val windows = WindowSoakModel(listOf("sky", "task"))
        windows.open("task", "tag")
        windows.open("task", "tag")
        assertEquals(1, windows.realOpens)
        assertEquals(1, windows.reuseOpens)
        assertEquals(1, windows.openCount())

        windows.close("task")
        windows.open("task", "tag")
        windows.verifyState("task", "state-task")
        assertEquals(0, windows.stateLosses)
        assertEquals("state-task", windows.stateOf("task"))
    }

    @Test
    fun windowModelWithoutTagIsRejected() {
        val windows = WindowSoakModel(listOf("task"))
        assertFalse(runCatching { windows.open("task", "") }.isSuccess)
    }

    @Test
    fun assetReferencesReturnToZero() {
        val assets = AssetRefModel()
        assets.acquire("scope.glb")
        assets.acquire("scope.glb")
        assertEquals(2, assets.liveTotal())
        assets.release("scope.glb")
        assertEquals(1, assets.liveTotal())
        assets.release("scope.glb")
        assertEquals(0, assets.liveTotal())
        assertTrue(assets.liveKeys().isEmpty())
    }

    @Test
    fun playbackGateRejectsOverlapAndReturnsToIdle() {
        val playback = PlaybackSoakModel()
        assertTrue(playback.start())
        assertFalse(playback.start())
        assertTrue(playback.stop())
        assertFalse(playback.stop())
        playback.finishStop()
        assertEquals(PlaybackSoakModel.State.IDLE, playback.state)
        assertFalse(playback.leaked())
        assertEquals(2, playback.rejections)
    }

    @Test
    fun harnessRecordsCycleFailuresInsteadOfThrowing() {
        val report = SoakHarness(JvmHeapProbe()).run(cycles = 3, sampleEvery = 1) { cycle ->
            if (cycle == 1) error("模拟硬件异常")
        }
        assertEquals(1, report.failures.size)
        assertEquals(SoakVerdict.FAIL, report.verdict())
    }

    @Test
    fun harnessReportsLeaksFromLeakCheck() {
        val report = SoakHarness(JvmHeapProbe()).run(
            cycles = 2,
            leakCheck = { listOf("模拟句柄泄漏") },
        ) { }
        assertEquals(listOf("模拟句柄泄漏"), report.stateLeaks)
        assertEquals(SoakVerdict.FAIL, report.verdict())
    }
}
