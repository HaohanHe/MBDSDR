package com.mbdsdr.spatial

import com.mbdsdr.spatial.task.LiveHardwareSnapshot
import com.mbdsdr.spatial.task.LiveStepExecutor
import com.mbdsdr.spatial.task.StepOutcome
import com.mbdsdr.spatial.task.TaskDataMode
import com.mbdsdr.spatial.task.TaskRunContext
import com.mbdsdr.spatial.task.TaskStepId
import org.junit.Assert.assertTrue
import org.junit.Test

/** 实时链路执行器：多下行卫星的调谐失败要说「没替你选」，不是「没有频点」。 */
class LiveStepExecutorTest {

    private val context = TaskRunContext(
        mode = TaskDataMode.LIVE,
        confirmed = false,
        targetName = "ISS",
    )

    private fun run(snapshot: LiveHardwareSnapshot, step: TaskStepId): StepOutcome =
        LiveStepExecutor(snapshot = { snapshot }).execute(step, context)

    @Test
    fun tuneWithMultipleDownlinksSaysNobodyPickedOne() {
        // 网关对 ISS 这类多链路星不给频点（不替用户选）：任务流不能回一句
        // 「没有可用下行频点」——那会把「没选」说成「没有」。
        val outcome = run(
            LiveHardwareSnapshot(
                gatewayPaired = true,
                gatewayFresh = true,
                passName = "ISS",
                downlinkHz = null,
                passDownlinkCount = 3,
                sdrRunning = true,
            ),
            TaskStepId.TUNE,
        )
        assertTrue(outcome is StepOutcome.Failure)
        val failure = outcome as StepOutcome.Failure
        assertTrue(failure.reason, failure.reason.contains("3 条公开下行"))
        assertTrue(failure.reason, failure.reason.contains("没有替你选"))
        assertTrue(failure.nextAction, failure.nextAction.contains("link_mode"))
    }

    @Test
    fun tuneWithoutAnyDownlinkKeepsTheMissingReason() {
        val outcome = run(
            LiveHardwareSnapshot(
                gatewayPaired = true,
                passName = "ISS",
                downlinkHz = null,
                passDownlinkCount = 0,
                sdrRunning = true,
            ),
            TaskStepId.TUNE,
        )
        val failure = outcome as StepOutcome.Failure
        assertTrue(failure.reason, failure.reason.contains("没有可用下行频点"))
    }

    @Test
    fun tuneSucceedsOnTheTunedCenterEvenWithoutGatewaysDownlink() {
        // 人已经手动调好：以 SDR 实测中心频率为准，不因为网关没给频点而报失败。
        val outcome = run(
            LiveHardwareSnapshot(
                gatewayPaired = true,
                sdrRunning = true,
                sdrCenterHz = 145_800_000.0,
                passDownlinkCount = 3,
            ),
            TaskStepId.TUNE,
        )
        assertTrue(outcome is StepOutcome.Success)
        assertTrue((outcome as StepOutcome.Success).detail.contains("145.800"))
    }

    @Test
    fun tuneWithoutSdrFailsBeforeTalkingAboutFrequency() {
        val outcome = run(
            LiveHardwareSnapshot(downlinkHz = 137_100_000.0, sdrRunning = false),
            TaskStepId.TUNE,
        )
        val failure = outcome as StepOutcome.Failure
        assertTrue(failure.reason, failure.reason.contains("SDR 未启动"))
    }
}
