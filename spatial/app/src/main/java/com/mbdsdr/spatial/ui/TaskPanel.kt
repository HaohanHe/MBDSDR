package com.mbdsdr.spatial.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import com.mbdsdr.spatial.data.PassRow
import com.mbdsdr.spatial.task.ObservationArchive
import com.mbdsdr.spatial.task.TaskDataMode
import com.mbdsdr.spatial.task.TaskEvidenceKind
import com.mbdsdr.spatial.task.TaskStepId
import com.mbdsdr.spatial.task.TaskStepSnapshot
import com.mbdsdr.spatial.task.TaskStepState
import com.pico.spatial.ui.design.Button
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text

/**
 * 任务窗口：把一次观测拆成七个可见步骤。
 *
 * 只渲染状态机与执行器给出的真实结果；不在这里推导成功/失败，也不隐藏失败原因。
 * 回放模式下顶部常驻「当前为回放数据，非实时」，并标明档案来源。
 */
@Composable
fun TaskPanel(
    steps: List<TaskStepSnapshot>,
    mode: TaskDataMode,
    sourceLabel: String,
    targetText: String?,
    focus: TaskStepId?,
    hint: String?,
    rejection: String?,
    archiveNote: String?,
    runningStep: TaskStepId?,
    soakSummary: String?,
    liveAvailable: Boolean,
    passRows: List<PassRow>,
    selectedPassIndex: Int?,
    onSelectPass: (Int) -> Unit,
    archives: List<ObservationArchive>,
    archiveProblems: List<String>,
    archiveDetail: ObservationArchive?,
    archiveDetailError: String?,
    onRefreshArchives: () -> Unit,
    onOpenArchive: (String) -> Unit,
    onCloseArchive: () -> Unit,
    onSelectMode: (TaskDataMode) -> Unit,
    onRun: (TaskStepId) -> Unit,
    onConfirm: (TaskStepId) -> Unit,
    onFocus: (TaskStepId) -> Unit,
    onReset: () -> Unit,
    onSoak: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier.verticalScroll(rememberScrollState()).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(text = "观测任务", style = UiType.Title, color = UiTokens.TextPrimary)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = { onSelectMode(TaskDataMode.REPLAY) }, enabled = mode != TaskDataMode.REPLAY) {
                Text(text = "档案回放", style = UiType.Body)
            }
            Button(onClick = { onSelectMode(TaskDataMode.LIVE) }, enabled = liveAvailable && mode != TaskDataMode.LIVE) {
                Text(text = "实时链路", style = UiType.Body)
            }
        }
        if (!liveAvailable) {
            Text(
                text = "实时链路不可用：没有配对网关/手机/SDR；下面的流程走真实档案回放。",
                style = UiType.Body,
                color = UiTokens.TextTertiary,
            )
        }
        if (mode == TaskDataMode.REPLAY) {
            Text(
                text = "当前为回放数据，非实时",
                style = UiType.Body,
                color = UiTokens.Honest,
                modifier = Modifier
                    .clip(RoundedCornerShape(10.dp))
                    .background(UiTokens.HonestDim)
                    .padding(horizontal = 10.dp, vertical = 6.dp),
            )
            Text(
                text = sourceLabel.ifBlank { "未加载档案" },
                style = UiType.Body,
                color = UiTokens.TextSecondary,
            )
        } else {
            Text(text = "实时链路：$sourceLabel", style = UiType.Body, color = UiTokens.Status)
        }
        targetText?.let {
            Text(text = "目标：$it", style = UiType.Body, color = UiTokens.Selected)
        }
        archiveNote?.let {
            Text(text = it, style = UiType.Body, color = UiTokens.TextTertiary)
        }

        for ((index, step) in steps.withIndex()) {
            // 前置没成功时按钮直接置灰并写出「先完成哪一步」，
            // 不再让人先点到 6 个注定被拒的按钮、再去列表底部找红字原因。
            val blockedBy = steps.take(index)
                .firstOrNull { it.state != TaskStepState.SUCCESS }
                ?.id?.title
            // 「查过境」这一步把已实现但此前无人引用的过境面板接进来：
            // 点一条过境即选中并推进到下一步，不再只给一行文本摘要。
            val passesContent: (@Composable () -> Unit)? =
                if (step.id == TaskStepId.CHECK_PASSES) {
                    {
                        PassesPanel(
                            rows = passRows,
                            selectedIndex = selectedPassIndex,
                            onSelect = onSelectPass,
                        )
                    }
                } else {
                    null
                }
            StepCard(
                step = step,
                focused = focus == step.id,
                running = runningStep == step.id,
                blockedBy = blockedBy,
                passesContent = passesContent,
                onFocus = { onFocus(step.id) },
                onRun = { onRun(step.id) },
                onConfirm = { onConfirm(step.id) },
            )
        }

        Text(text = "观测档案（头显本地）", style = UiType.Value, color = UiTokens.TextPrimary)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = onRefreshArchives) {
                Text(text = "刷新档案列表", style = UiType.Body)
            }
        }
        if (archives.isEmpty()) {
            Text(
                text = "本地还没有已落盘的观测档案",
                style = UiType.Body,
                color = UiTokens.TextTertiary,
            )
        }
        for (archive in archives) {
            Text(
                text = "${archive.sortKey} · ${archive.target?.name ?: "无目标"} · " +
                    (archive.result?.summary ?: archive.archiveId),
                style = UiType.Body,
                color = UiTokens.TextSecondary,
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(8.dp))
                    .background(UiTokens.NeutralTrack)
                    .clickable { onOpenArchive(archive.archiveId) }
                    .padding(8.dp),
            )
        }
        for (problem in archiveProblems) {
            Text(
                text = "坏档案：$problem",
                style = UiType.Body,
                color = PicoTheme.colorScheme.error,
            )
        }
        archiveDetailError?.let {
            Text(text = "读取档案失败：$it", style = UiType.Body, color = PicoTheme.colorScheme.error)
        }
        archiveDetail?.let { detail ->
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .background(UiTokens.SelectedTrack)
                    .padding(10.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(text = "档案详情：${detail.archiveId}", style = UiType.Value, color = UiTokens.TextPrimary)
                for (line in archiveDetailLines(detail)) {
                    Text(text = line, style = UiType.Body, color = UiTokens.TextSecondary)
                }
                Button(onClick = onCloseArchive) {
                    Text(text = "收起详情", style = UiType.Body)
                }
            }
        }

        hint?.let {
            Text(text = it, style = UiType.Body, color = UiTokens.StatusSoft)
        }
        rejection?.let {
            Text(text = it, style = UiType.Body, color = PicoTheme.colorScheme.error)
        }

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = onReset) { Text(text = "重新开始任务", style = UiType.Body) }
            Button(onClick = onSoak) { Text(text = "运行稳定性自检", style = UiType.Body) }
        }
        soakSummary?.let {
            Text(text = it, style = UiType.Body, color = UiTokens.TextSecondary)
        }
        Text(
            text = "步骤状态只由执行结果改变；展示/模型只能提示焦点，不能宣布成功。",
            style = UiType.Body,
            color = UiTokens.TextTertiary,
        )
    }
}

@Composable
private fun StepCard(
    step: TaskStepSnapshot,
    focused: Boolean,
    running: Boolean,
    blockedBy: String?,
    passesContent: (@Composable () -> Unit)?,
    onFocus: () -> Unit,
    onRun: () -> Unit,
    onConfirm: () -> Unit,
) {
    val (chip, color) = when (step.state) {
        TaskStepState.NOT_STARTED -> "未开始" to UiTokens.TextTertiary
        TaskStepState.RUNNING -> "进行中" to UiTokens.Selected
        TaskStepState.SUCCESS -> "成功" to UiTokens.Status
        TaskStepState.FAILED -> "失败" to PicoTheme.colorScheme.error
        TaskStepState.NEEDS_CONFIRM -> "需要确认" to UiTokens.Honest
    }
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(if (focused) UiTokens.SelectedTrack else UiTokens.NeutralTrack)
            .clickable(onClick = onFocus)
            .padding(10.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = "${step.id.ordinal + 1}. ${step.id.title}",
                style = UiType.Value,
                color = UiTokens.TextPrimary,
            )
            Text(text = chip, style = UiType.Body, color = color)
            step.evidence?.let {
                Text(text = evidenceTag(it.kind), style = UiType.Body, color = UiTokens.TextTertiary)
            }
        }
        if (step.detail.isNotBlank()) {
            Text(text = step.detail, style = UiType.Body, color = UiTokens.TextSecondary)
        }
        passesContent?.invoke()
        step.reason?.let {
            Text(text = "原因：$it", style = UiType.Body, color = PicoTheme.colorScheme.error)
        }
        step.nextAction?.let {
            Text(text = "下一步：$it", style = UiType.Body, color = UiTokens.Honest)
        }
        val canAct = when (step.state) {
            TaskStepState.NOT_STARTED, TaskStepState.FAILED -> true
            TaskStepState.NEEDS_CONFIRM -> true
            TaskStepState.RUNNING, TaskStepState.SUCCESS -> false
        }
        if (canAct) {
            Button(
                onClick = { if (step.state == TaskStepState.NEEDS_CONFIRM) onConfirm() else onRun() },
                enabled = !running && blockedBy == null,
            ) {
                Text(
                    text = when {
                        blockedBy != null -> "先完成「$blockedBy」"
                        step.state == TaskStepState.NEEDS_CONFIRM -> "确认后继续"
                        step.state == TaskStepState.FAILED -> "重试这一步"
                        else -> "执行这一步"
                    },
                    style = UiType.Body,
                )
            }
        }
    }
}

private fun evidenceTag(kind: TaskEvidenceKind): String = when (kind) {
    TaskEvidenceKind.LIVE_DEVICE -> "· 实时"
    TaskEvidenceKind.ARCHIVE_REPLAY -> "· 档案回放"
    TaskEvidenceKind.USER_CONFIRMED -> "· 人工确认"
    TaskEvidenceKind.COMPUTED -> "· 计算"
}

/** 档案详情只逐字展示落盘字段；缺失显示「未记录」，不补默认值。 */
private fun archiveDetailLines(archive: ObservationArchive): List<String> = buildList {
    add("schema：${archive.schema}")
    add("创建：${archive.createdUtc} · 观测：${archive.observedUtc ?: "未记录"}")
    add("数据来源：${archive.dataMode}")
    val time = archive.time
    add(
        "时间来源：${time?.source ?: "未记录"} · 精度 ${time?.precision ?: "未记录"}"
    )
    val site = archive.site
    add(
        "站点：${site?.source ?: "未记录"} · " +
            "${site?.latDeg ?: "—"}, ${site?.lonDeg ?: "—"} · 海拔 ${site?.altM ?: "—"}"
    )
    add(
        "目标：${archive.target?.name ?: "未记录"}" +
            (archive.target?.kind?.let { "（$it）" } ?: "")
    )
    val device = archive.device
    add(
        "设备：driver ${device?.driver ?: "—"} · name ${device?.name ?: "—"} · " +
            "serial ${device?.serial ?: "—"}"
    )
    val tuning = archive.tuning
    add(
        "参数：${tuning?.centerFreqHz ?: "—"} Hz · ${tuning?.sampleRateHz ?: "—"} Sa/s · " +
            "${tuning?.durationS ?: "—"} s · 增益 ${tuning?.gainDb ?: "—"} dB"
    )
    val artifacts = archive.artifacts.orEmpty()
    if (artifacts.isEmpty()) {
        add("产物：无")
    } else {
        for (artifact in artifacts) {
            add(
                "产物：${artifact.kind} · ${artifact.path} · ${artifact.bytes ?: "—"} B · " +
                    "sha256 ${artifact.sha256 ?: "未计算"} · present=${artifact.present}"
            )
        }
    }
    add("结论：${archive.result?.summary ?: "未记录"}")
    add(
        "七步：${archive.result?.steps?.entries?.joinToString("、") { "${it.key}=${it.value}" } ?: "未记录"}"
    )
    archive.evidence?.let { add("证据：$it") }
    archive.source?.let { add("来源：${it.sourceId ?: "—"} · ${it.sourceLabel ?: "—"}") }
    archive.notes.orEmpty().forEach { add("备注：$it") }
}
