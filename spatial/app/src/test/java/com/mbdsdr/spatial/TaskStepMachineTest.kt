package com.mbdsdr.spatial

import com.mbdsdr.spatial.task.TaskEvidence
import com.mbdsdr.spatial.task.TaskEvidenceKind
import com.mbdsdr.spatial.task.TaskStepId
import com.mbdsdr.spatial.task.TaskStepMachine
import com.mbdsdr.spatial.task.TaskStepState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class TaskStepMachineTest {

    private fun machine() = TaskStepMachine()

    @Test
    fun laterStepsAreBlockedUntilPreviousSucceeds() {
        val machine = machine()
        assertNull(machine.begin(TaskStepId.CHECK_PASSES))
        assertNotNull(machine.firstBlockedReason(TaskStepId.CHECK_PASSES))

        val ticket = machine.begin(TaskStepId.SELECT_TARGET)!!
        assertTrue(machine.succeed(ticket, "目标 A", TaskEvidence(TaskEvidenceKind.COMPUTED, "t")))
        assertNotNull(machine.begin(TaskStepId.CHECK_PASSES))
    }

    @Test
    fun successRequiresRunningStepAndMatchingTicket() {
        val machine = machine()
        val ticket = machine.begin(TaskStepId.SELECT_TARGET)!!
        // 同一个票据重复写成功只接受一次。
        assertTrue(machine.succeed(ticket, "第一次", TaskEvidence(TaskEvidenceKind.COMPUTED, "a")))
        assertFalse(machine.succeed(ticket, "第二次", TaskEvidence(TaskEvidenceKind.COMPUTED, "b")))
        assertEquals(TaskStepState.SUCCESS, machine.stateOf(TaskStepId.SELECT_TARGET))
    }

    @Test
    fun staleTicketCannotOverwriteNewerRun() {
        val machine = machine()
        val first = machine.begin(TaskStepId.SELECT_TARGET)!!
        machine.fail(first, "失败原因", "下一步动作")
        val second = machine.begin(TaskStepId.SELECT_TARGET)!!
        // 旧票据的迟到结果被丢弃。
        assertFalse(machine.succeed(first, "旧结果", TaskEvidence(TaskEvidenceKind.COMPUTED, "x")))
        assertEquals(TaskStepState.RUNNING, machine.stateOf(TaskStepId.SELECT_TARGET))
        assertTrue(machine.succeed(second, "新结果", TaskEvidence(TaskEvidenceKind.COMPUTED, "y")))
    }

    @Test
    fun failureMustCarryReasonAndNextAction() {
        val machine = machine()
        val ticket = machine.begin(TaskStepId.SELECT_TARGET)!!
        assertFalse(machine.fail(ticket, "", "下一步"))
        assertFalse(machine.fail(ticket, "原因", ""))
        assertTrue(machine.fail(ticket, "档案没有目标", "换一个档案"))
        assertEquals(TaskStepState.FAILED, machine.stateOf(TaskStepId.SELECT_TARGET))
        val snap = machine.snapshot(TaskStepId.SELECT_TARGET)!!
        assertEquals("档案没有目标", snap.reason)
        assertEquals("换一个档案", snap.nextAction)
    }

    @Test
    fun needsConfirmationIsNotSuccessAndConfirmationStillNeedsResult() {
        val machine = machine()
        val select = machine.begin(TaskStepId.SELECT_TARGET)!!
        machine.succeed(select, "目标", TaskEvidence(TaskEvidenceKind.COMPUTED, "t"))
        val passes = machine.begin(TaskStepId.CHECK_PASSES)!!
        machine.succeed(passes, "过境", TaskEvidence(TaskEvidenceKind.COMPUTED, "p"))
        val point = machine.begin(TaskStepId.POINT)!!
        assertTrue(
            machine.requireConfirmation(point, "档案没有指向记录", "确认跳过"),
        )
        assertEquals(TaskStepState.NEEDS_CONFIRM, machine.stateOf(TaskStepId.POINT))
        // 需要确认不是成功；也不能用旧票据直接写成功。
        assertFalse(machine.succeed(point, "假的", TaskEvidence(TaskEvidenceKind.COMPUTED, "x")))

        val confirmed = machine.confirm(TaskStepId.POINT)!!
        assertEquals(TaskStepState.RUNNING, machine.stateOf(TaskStepId.POINT))
        assertTrue(
            machine.succeed(
                confirmed,
                "用户确认跳过",
                TaskEvidence(TaskEvidenceKind.USER_CONFIRMED, "user"),
            ),
        )
    }

    @Test
    fun beginRejectsRunningAndSucceededSteps() {
        val machine = machine()
        val ticket = machine.begin(TaskStepId.SELECT_TARGET)!!
        assertNull(machine.begin(TaskStepId.SELECT_TARGET))
        machine.succeed(ticket, "ok", TaskEvidence(TaskEvidenceKind.COMPUTED, "t"))
        assertNull(machine.begin(TaskStepId.SELECT_TARGET))
    }

    @Test
    fun resetClearsAllSteps() {
        val machine = machine()
        val ticket = machine.begin(TaskStepId.SELECT_TARGET)!!
        machine.succeed(ticket, "ok", TaskEvidence(TaskEvidenceKind.COMPUTED, "t"))
        machine.reset()
        assertTrue(machine.snapshot().all { it.state == TaskStepState.NOT_STARTED })
    }
}
