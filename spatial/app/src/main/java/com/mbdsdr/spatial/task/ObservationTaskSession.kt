package com.mbdsdr.spatial.task

/** 数据来源：实时硬件，或真实观测档案回放。界面必须显式标注后者。 */
enum class TaskDataMode { LIVE, REPLAY }

/**
 * 模型可用的展示原语：只改「注意哪里 / 解释什么」，不改任何步骤状态。
 *
 * 这里刻意没有 `Complete`/`Succeed`：模型不能通过展示通道宣布成功。
 * 要推进步骤，模型只能发 [TaskRunIntent]，由执行器真实运行后回报结果。
 */
sealed interface TaskDisplayCommand {
    data class Focus(val step: TaskStepId) : TaskDisplayCommand
    data class Explain(val step: TaskStepId, val text: String) : TaskDisplayCommand

    /**
     * 展示层「把下一步推进一下」的请求。它本身只产生 [TaskDisplayEffect.RunRequest]，
     * 真正执行仍要过状态机前置条件与执行器结果——展示通道不能直接写成功。
     */
    data class RequestRun(val step: TaskStepId) : TaskDisplayCommand
    data object Clear : TaskDisplayCommand
}

/** 展示原语的处理效果；只有 [RunRequest] 需要调用方再去执行，且不保证成功。 */
sealed interface TaskDisplayEffect {
    data object None : TaskDisplayEffect
    data class RunRequest(val step: TaskStepId) : TaskDisplayEffect
}

/** 「请执行这一步」的意图；是否受理由状态机前置条件决定。 */
data class TaskRunIntent(val step: TaskStepId)

/**
 * 一次观测任务的会话状态（纯 Kotlin，跨窗口共享）。
 *
 * - 步骤状态只在 [complete] 收到执行结果时改变；
 * - [applyDisplay] 只影响焦点与提示，任何展示原语都不改状态；
 * - [requestRun] 只受理「前置已成功」的步骤。
 */
class ObservationTaskSession(private val machine: TaskStepMachine = TaskStepMachine()) {

    var mode: TaskDataMode = TaskDataMode.REPLAY
        private set

    var sourceId: String = ""
        private set

    var sourceLabel: String = ""
        private set

    var targetText: String = ""
        private set

    var displayFocus: TaskStepId? = null
        private set

    var displayHint: String? = null
        private set

    /** 最近一次被拒绝的运行请求原因；受理后清空。 */
    var lastRejection: String? = null
        private set

    fun steps(): List<TaskStepSnapshot> = machine.snapshot()

    fun stateOf(step: TaskStepId): TaskStepState = machine.stateOf(step)

    fun canRun(step: TaskStepId): Boolean = machine.canBegin(step)

    /** 绑定数据源；sourceId 变化视为新任务，整体复位，不把上一份档案的成功带过来。 */
    fun bindSource(mode: TaskDataMode, sourceId: String, sourceLabel: String, targetText: String) {
        val changed = this.sourceId != sourceId || this.mode != mode
        this.mode = mode
        this.sourceId = sourceId
        this.sourceLabel = sourceLabel
        this.targetText = targetText
        if (changed) {
            machine.reset()
            displayFocus = null
            displayHint = null
            lastRejection = null
        }
    }

    /** 模型/用户都可以请求展示某一步；不改状态。RequestRun 只是把执行意图交回调用方。 */
    fun applyDisplay(command: TaskDisplayCommand): TaskDisplayEffect {
        return when (command) {
            is TaskDisplayCommand.Focus -> {
                displayFocus = command.step
                displayHint = null
                TaskDisplayEffect.None
            }
            is TaskDisplayCommand.Explain -> {
                displayFocus = command.step
                displayHint = command.text
                TaskDisplayEffect.None
            }
            is TaskDisplayCommand.RequestRun -> {
                displayFocus = command.step
                TaskDisplayEffect.RunRequest(command.step)
            }
            TaskDisplayCommand.Clear -> {
                displayFocus = null
                displayHint = null
                TaskDisplayEffect.None
            }
        }
    }

    /** 受理一次运行意图；前置未满足或本步不可开始时返回 null 并记录原因。 */
    fun requestRun(step: TaskStepId): TaskRunTicket? {
        val blocked = machine.firstBlockedReason(step)
        if (blocked != null) {
            lastRejection = blocked
            return null
        }
        val ticket = machine.begin(step)
        if (ticket == null) {
            lastRejection = when (machine.stateOf(step)) {
                TaskStepState.RUNNING -> "「${step.title}」正在执行"
                TaskStepState.SUCCESS -> "「${step.title}」已成功"
                TaskStepState.NEEDS_CONFIRM -> "「${step.title}」等待人工确认"
                else -> "「${step.title}」当前不能开始"
            }
            return null
        }
        lastRejection = null
        displayFocus = step
        return ticket
    }

    /** 人确认后重新受理同一一步；仍要执行器再跑一次。 */
    fun confirm(step: TaskStepId): TaskRunTicket? {
        val ticket = machine.confirm(step) ?: return null
        displayFocus = step
        displayHint = null
        return ticket
    }

    /** 执行结果唯一入口：成功/失败/需要确认都只能来自执行器。 */
    fun complete(ticket: TaskRunTicket, outcome: StepOutcome): Boolean {
        val accepted = when (outcome) {
            is StepOutcome.Success -> machine.succeed(ticket, outcome.detail, outcome.evidence)
            is StepOutcome.Failure -> machine.fail(ticket, outcome.reason, outcome.nextAction)
            is StepOutcome.NeedsConfirmation ->
                machine.requireConfirmation(ticket, outcome.reason, outcome.confirmAction)
        }
        if (accepted && outcome is StepOutcome.Success) {
            // 成功后把焦点交给下一步，保持「可见的下一步」。
            displayFocus = ticket.step.next
        }
        return accepted
    }

    fun reset() {
        machine.reset()
        displayFocus = null
        displayHint = null
        lastRejection = null
    }
}
