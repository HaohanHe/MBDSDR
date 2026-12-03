package com.mbdsdr.spatial.task

/**
 * 一次观测任务的七个可见步骤。顺序即真源：后一步只有在前一步成功后才会被允许开始。
 */
enum class TaskStepId(val title: String, val short: String) {
    SELECT_TARGET("选目标", "目标"),
    CHECK_PASSES("查过境", "过境"),
    POINT("指向", "指向"),
    TUNE("调谐", "调谐"),
    RECEIVE_RECORD("接收/录制", "接收"),
    DEMODULATE("解调", "解调"),
    ARCHIVE("存档", "存档");

    val next: TaskStepId? get() = entries.getOrNull(ordinal + 1)
}

/**
 * 步骤状态。`NEEDS_CONFIRM` 不是「完成」也不是「失败」：执行结果只到「需要人确认」，
 * 确认之后仍要由执行器重新给出结果才能变成 SUCCESS。
 */
enum class TaskStepState {
    NOT_STARTED,
    RUNNING,
    SUCCESS,
    FAILED,
    NEEDS_CONFIRM,
}

/** 证据从哪来：实时硬件 / 档案回放 / 用户确认 / 纯计算。界面据此决定如何标注。 */
enum class TaskEvidenceKind { LIVE_DEVICE, ARCHIVE_REPLAY, USER_CONFIRMED, COMPUTED }

data class TaskEvidence(val kind: TaskEvidenceKind, val text: String)

data class TaskStepSnapshot(
    val id: TaskStepId,
    val state: TaskStepState,
    val detail: String,
    val reason: String?,
    val nextAction: String?,
    val evidence: TaskEvidence?,
) {
    val finished: Boolean get() = state == TaskStepState.SUCCESS
}

/** 一次开始/完成操作的票据；旧票据的异步结果不能写回新状态。 */
data class TaskRunTicket(val step: TaskStepId, val token: Long)

/**
 * 步骤状态机（纯 Kotlin，JVM 可测）。
 *
 * 诚实边界：
 * - 状态只能由 [begin] + [succeed]/[fail]/[requireConfirmation] 推进；
 *   没有「模型宣布成功」的入口，展示原语也无法改状态（见 TaskSession.applyDisplay）。
 * - 每次 begin 生成新 token；过期 token 的结果被丢弃，避免停/启竞态写回。
 * - 前置步骤未成功时，后一步的 begin 被拒绝并给出原因。
 */
class TaskStepMachine(private val steps: List<TaskStepId> = TaskStepId.entries) {

    private data class Record(
        var state: TaskStepState = TaskStepState.NOT_STARTED,
        var detail: String = "",
        var reason: String? = null,
        var nextAction: String? = null,
        var evidence: TaskEvidence? = null,
        var token: Long = 0L,
    )

    private val records = LinkedHashMap<TaskStepId, Record>().apply {
        for (step in steps) put(step, Record())
    }

    private var generation = 0L

    fun snapshot(): List<TaskStepSnapshot> = records.map { (id, r) ->
        TaskStepSnapshot(id, r.state, r.detail, r.reason, r.nextAction, r.evidence)
    }

    fun snapshot(step: TaskStepId): TaskStepSnapshot? =
        records[step]?.let { TaskStepSnapshot(step, it.state, it.detail, it.reason, it.nextAction, it.evidence) }

    fun stateOf(step: TaskStepId): TaskStepState = records[step]?.state ?: TaskStepState.NOT_STARTED

    /** 前置步骤必须全部 SUCCESS；本步允许从 NOT_STARTED / FAILED 重试。 */
    fun canBegin(step: TaskStepId): Boolean {
        val record = records[step] ?: return false
        if (record.state == TaskStepState.RUNNING) return false
        if (record.state == TaskStepState.SUCCESS) return false
        if (record.state == TaskStepState.NEEDS_CONFIRM) return false
        return prerequisitesMet(step)
    }

    fun firstBlockedReason(step: TaskStepId): String? {
        val index = steps.indexOf(step)
        if (index < 0) return "未知步骤"
        for (previous in steps.take(index)) {
            if (stateOf(previous) != TaskStepState.SUCCESS) {
                return "「${previous.title}」尚未成功，不能先做「${step.title}」"
            }
        }
        return null
    }

    /**
     * 开始/重试一步。成功返回票据；前置未完成、正在运行、已成功或等待确认时返回 null。
     * 清掉上一次的失败原因，但不清 detail——detail 记录真实执行痕迹。
     */
    fun begin(step: TaskStepId): TaskRunTicket? {
        val record = records[step] ?: return null
        if (!canBegin(step)) return null
        generation += 1
        record.token = generation
        record.state = TaskStepState.RUNNING
        record.reason = null
        record.nextAction = null
        record.evidence = null
        return TaskRunTicket(step, record.token)
    }

    /** 只有当前 RUNNING 且 token 匹配才接受成功——不接受没有执行结果的宣布。 */
    fun succeed(ticket: TaskRunTicket, detail: String, evidence: TaskEvidence): Boolean {
        val record = records[ticket.step] ?: return false
        if (record.state != TaskStepState.RUNNING || record.token != ticket.token) return false
        record.state = TaskStepState.SUCCESS
        record.detail = detail
        record.reason = null
        record.nextAction = null
        record.evidence = evidence
        return true
    }

    /** 失败必须带原因和下一步动作；缺一不可，避免「失败了但不知道怎么办」。 */
    fun fail(ticket: TaskRunTicket, reason: String, nextAction: String): Boolean {
        val record = records[ticket.step] ?: return false
        if (record.state != TaskStepState.RUNNING || record.token != ticket.token) return false
        if (reason.isBlank() || nextAction.isBlank()) return false
        record.state = TaskStepState.FAILED
        record.detail = reason
        record.reason = reason
        record.nextAction = nextAction
        record.evidence = null
        return true
    }

    /** 执行结果只到「需要确认」；不是成功，也不是失败。 */
    fun requireConfirmation(ticket: TaskRunTicket, reason: String, confirmAction: String): Boolean {
        val record = records[ticket.step] ?: return false
        if (record.state != TaskStepState.RUNNING || record.token != ticket.token) return false
        if (reason.isBlank() || confirmAction.isBlank()) return false
        record.state = TaskStepState.NEEDS_CONFIRM
        record.detail = reason
        record.nextAction = confirmAction
        record.evidence = null
        return true
    }

    /**
     * 人确认后重新进入 RUNNING，返回新票据；执行器必须再跑一次并给出真实结果。
     * 确认本身不产生 SUCCESS。
     */
    fun confirm(step: TaskStepId): TaskRunTicket? {
        val record = records[step] ?: return null
        if (record.state != TaskStepState.NEEDS_CONFIRM) return null
        generation += 1
        record.token = generation
        record.state = TaskStepState.RUNNING
        record.reason = null
        record.nextAction = null
        return TaskRunTicket(step, record.token)
    }

    /** 换档案/换任务时整体复位；旧 token 全部失效。 */
    fun reset() {
        generation += 1
        for (record in records.values) {
            record.state = TaskStepState.NOT_STARTED
            record.detail = ""
            record.reason = null
            record.nextAction = null
            record.evidence = null
            record.token = generation
        }
    }

    private fun prerequisitesMet(step: TaskStepId): Boolean {
        val index = steps.indexOf(step)
        if (index < 0) return false
        return steps.take(index).all { stateOf(it) == TaskStepState.SUCCESS }
    }
}
