package com.mbdsdr.spatial.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.mbdsdr.spatial.task.ObservationArchive
import com.mbdsdr.spatial.task.TaskDataMode
import com.mbdsdr.spatial.task.TaskEvidenceKind
import com.mbdsdr.spatial.task.TaskStepId
import com.mbdsdr.spatial.task.TaskStepSnapshot
import com.mbdsdr.spatial.task.TaskStepState
import com.pico.spatial.ui.design.Text

/**
 * 任务窗口：把一次观测拆成七个可见步骤。
 *
 * 只渲染状态机与执行器给出的真实结果；不在这里推导成功/失败，也不隐藏失败原因。
 * 回放模式下顶部常驻「当前为回放数据，非实时」，并标明档案来源。
 *
 * 视觉上按「当众演示」排版：第一屏先回答三件事——现在做第几步、共几步完成、
 * 下一步点哪里；细节与档案放在下方，字号不缩到看不清。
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
    val completed = steps.count { it.state == TaskStepState.SUCCESS }
    val total = steps.size.coerceAtLeast(1)
    val current = steps.firstOrNull {
        it.state == TaskStepState.RUNNING || it.state == TaskStepState.NEEDS_CONFIRM
    } ?: steps.firstOrNull { it.state != TaskStepState.SUCCESS }

    Box(modifier.fillMaxSize()) {
        NightGlassBackdrop()
        Column(
            modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            PanelHeader(
                title = "观测任务",
                kicker = "七步流程",
                subtitle = "七个步骤，状态只由真实执行结果改变",
            )

            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                ActionChip(
                    text = "档案回放",
                    on = mode == TaskDataMode.REPLAY,
                    onClick = { onSelectMode(TaskDataMode.REPLAY) },
                )
                ActionChip(
                    text = if (liveAvailable) "实时链路" else "实时链路 · 未配对",
                    on = mode == TaskDataMode.LIVE,
                    enabled = liveAvailable,
                    onClick = { onSelectMode(TaskDataMode.LIVE) },
                )
            }

            if (mode == TaskDataMode.REPLAY) {
                NoticeLine(
                    text = "当前为回放数据，非实时 · ${sourceLabel.ifBlank { "未加载档案" }}",
                    tone = UiTokens.Honest,
                )
            } else {
                NoticeLine(text = "实时链路：$sourceLabel", tone = UiTokens.Status)
            }
            if (!liveAvailable) {
                Text(
                    text = "实时链路不可用：没有配对网关/手机/SDR；下面的流程走真实档案回放。",
                    style = UiType.Caption,
                    color = UiTokens.TextTertiary,
                )
            }

            // 进度总览：一眼看到「走到哪、还剩几步」。
            GlassPanel(radius = 20, padding = 16) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(
                            text = "进行到第 ${current?.id?.ordinal?.plus(1) ?: total} 步 · ${current?.id?.title ?: "全部完成"}",
                            style = UiType.Headline,
                            color = UiTokens.TextPrimary,
                        )
                        Text(
                            text = "目标：${targetText ?: "未选择"}",
                            style = UiType.Caption,
                            color = UiTokens.Selected,
                        )
                    }
                    Text(
                        text = "$completed / ${steps.size}",
                        style = UiType.Numeric,
                        color = if (completed == steps.size && steps.isNotEmpty()) {
                            UiTokens.Success
                        } else {
                            UiTokens.Status
                        },
                    )
                }
                ProgressBar(
                    fraction = completed.toFloat() / total,
                    tone = if (completed == steps.size && steps.isNotEmpty()) {
                        UiTokens.Success
                    } else {
                        UiTokens.Status
                    },
                )
            }

            archiveNote?.let {
                Text(text = it, style = UiType.Caption, color = UiTokens.TextTertiary)
            }

            SectionTitle("七步流程")
            for ((index, step) in steps.withIndex()) {
                // 前置没成功时按钮直接置灰并写出「先完成哪一步」，
                // 不再让人先点到 6 个注定被拒的按钮、再去列表底部找红字原因。
                val blockedBy = steps.take(index)
                    .firstOrNull { it.state != TaskStepState.SUCCESS }
                    ?.id?.title
                StepCard(
                    step = step,
                    focused = focus == step.id,
                    running = runningStep == step.id,
                    blockedBy = blockedBy,
                    onFocus = { onFocus(step.id) },
                    onRun = { onRun(step.id) },
                    onConfirm = { onConfirm(step.id) },
                )
            }

            hint?.let { NoticeLine(text = it, tone = UiTokens.Status) }
            rejection?.let { NoticeLine(text = "被拒绝：$it", tone = UiTokens.Danger) }

            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                ActionChip(text = "重新开始任务", onClick = onReset)
                ActionChip(text = "运行稳定性自检", onClick = onSoak)
            }
            soakSummary?.let {
                Text(text = it, style = UiType.Caption, color = UiTokens.TextSecondary)
            }

            Hairline()
            SectionTitle("观测档案 · 头显本地")
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                ActionChip(text = "刷新档案列表", onClick = onRefreshArchives)
            }
            if (archives.isEmpty()) {
                EmptyHint("本地还没有已落盘的观测档案。完成一次任务后，结果会出现在这里。")
            }
            for (archive in archives) {
                ArchiveRow(
                    title = "${archive.sortKey} · ${archive.target?.name ?: "无目标"}",
                    summary = archive.result?.summary ?: archive.archiveId,
                    onClick = { onOpenArchive(archive.archiveId) },
                )
            }
            for (problem in archiveProblems) {
                NoticeLine(text = "坏档案：$problem", tone = UiTokens.Danger)
            }
            archiveDetailError?.let {
                NoticeLine(text = "读取档案失败：$it", tone = UiTokens.Danger)
            }
            archiveDetail?.let { detail ->
                GlassPanel(radius = 18, padding = 14) {
                    Text(
                        text = "档案详情 · ${detail.archiveId}",
                        style = UiType.Value,
                        color = UiTokens.TextPrimary,
                    )
                    Hairline()
                    for (line in archiveDetailLines(detail)) {
                        Text(text = line, style = UiType.Caption, color = UiTokens.TextSecondary)
                    }
                    ActionChip(text = "收起详情", onClick = onCloseArchive)
                }
            }

            Text(
                text = "步骤状态只由执行结果改变；展示/模型只能提示焦点，不能宣布成功。",
                style = UiType.Micro,
                color = UiTokens.TextMuted,
            )
        }
    }
}

@Composable
private fun ArchiveRow(title: String, summary: String, onClick: () -> Unit) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(Color(0x0FFFFFFF))
            .clickable(role = Role.Button, onClick = onClick)
            .padding(horizontal = 14.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Text(text = title, style = UiType.Body, color = UiTokens.TextPrimary)
        Text(text = summary, style = UiType.Caption, color = UiTokens.TextTertiary)
    }
}

@Composable
private fun StepCard(
    step: TaskStepSnapshot,
    focused: Boolean,
    running: Boolean,
    blockedBy: String?,
    onFocus: () -> Unit,
    onRun: () -> Unit,
    onConfirm: () -> Unit,
) {
    val (chip, color) = when (step.state) {
        TaskStepState.NOT_STARTED -> "未开始" to UiTokens.TextTertiary
        TaskStepState.RUNNING -> "进行中" to UiTokens.Selected
        TaskStepState.SUCCESS -> "成功" to UiTokens.Success
        TaskStepState.FAILED -> "失败" to UiTokens.Danger
        TaskStepState.NEEDS_CONFIRM -> "需要确认" to UiTokens.Honest
    }
    val isCurrent = focused || running || step.state == TaskStepState.NEEDS_CONFIRM
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(16.dp))
            .background(
                when {
                    running -> UiTokens.Selected.copy(alpha = 0.14f)
                    isCurrent -> Color(0x14FFFFFF)
                    else -> Color(0x0AFFFFFF)
                },
            )
            .clickable(role = Role.Button, onClick = onFocus)
            .padding(14.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        // 序号徽章：远近都能数到第几步。
        Box(
            modifier = Modifier
                .size(34.dp)
                .clip(RoundedCornerShape(11.dp))
                .background(if (isCurrent) UiTokens.Selected else Color(0x14FFFFFF)),
            contentAlignment = Alignment.Center,
        ) {
            Text(
                text = "${step.id.ordinal + 1}",
                style = UiType.Value,
                color = if (isCurrent) Color(0xFF1A0C18) else UiTokens.TextSecondary,
            )
        }
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(5.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = step.id.title,
                    style = UiType.Value,
                    color = UiTokens.TextPrimary,
                )
                StatusChip(text = chip, tone = color)
                step.evidence?.let {
                    Text(
                        text = evidenceTag(it.kind),
                        style = UiType.Micro,
                        color = UiTokens.TextMuted,
                    )
                }
            }
            if (step.detail.isNotBlank()) {
                Text(text = step.detail, style = UiType.Caption, color = UiTokens.TextSecondary)
            }
            step.reason?.let {
                NoticeLine(text = "原因：$it", tone = UiTokens.Danger)
            }
            step.nextAction?.let {
                Text(text = "下一步：$it", style = UiType.Caption, color = UiTokens.Honest)
            }
            val canAct = when (step.state) {
                TaskStepState.NOT_STARTED, TaskStepState.FAILED -> true
                TaskStepState.NEEDS_CONFIRM -> true
                TaskStepState.RUNNING, TaskStepState.SUCCESS -> false
            }
            if (canAct) {
                val label = when {
                    blockedBy != null -> "先完成「$blockedBy」"
                    step.state == TaskStepState.NEEDS_CONFIRM -> "确认后继续"
                    step.state == TaskStepState.FAILED -> "重试这一步"
                    else -> "执行这一步"
                }
                if (step.state == TaskStepState.NEEDS_CONFIRM && blockedBy == null && !running) {
                    PrimaryAction(text = label) { onConfirm() }
                } else {
                    ActionChip(
                        text = label,
                        enabled = !running && blockedBy == null,
                        onClick = { if (step.state == TaskStepState.NEEDS_CONFIRM) onConfirm() else onRun() },
                    )
                }
            } else if (running) {
                Text(text = "正在执行，结果回来才改状态。", style = UiType.Micro, color = UiTokens.Selected)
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

/** 步骤枚举名 → 界面中文（认不出的保留原文，不猜）。 */
private fun taskStepLabel(key: String): String =
    TaskStepId.entries.firstOrNull { it.name == key }?.title ?: key

private fun taskStepStateLabel(value: String): String = when (value) {
    TaskStepState.NOT_STARTED.name -> "未开始"
    TaskStepState.RUNNING.name -> "进行中"
    TaskStepState.SUCCESS.name -> "成功"
    TaskStepState.FAILED.name -> "失败"
    TaskStepState.NEEDS_CONFIRM.name -> "需要确认"
    else -> value
}

/** 档案详情只逐字展示落盘字段；缺失显示「未记录」，不补默认值。 */
private fun archiveDetailLines(archive: ObservationArchive): List<String> = buildList {
    add("格式版本：${archive.schema}")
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
        "设备：驱动 ${device?.driver ?: "—"} · 名称 ${device?.name ?: "—"} · " +
            "序列号 ${device?.serial ?: "—"}"
    )
    val tuning = archive.tuning
    add(
        "参数：中心 ${tuning?.centerFreqHz ?: "—"} Hz · 采样率 ${tuning?.sampleRateHz ?: "—"} 样本/秒 · " +
            "时长 ${tuning?.durationS ?: "—"} s · 增益 ${tuning?.gainDb ?: "—"} dB"
    )
    val artifacts = archive.artifacts.orEmpty()
    if (artifacts.isEmpty()) {
        add("产物：无")
    } else {
        for (artifact in artifacts) {
            add(
                "产物：${artifact.kind} · ${artifact.path} · ${artifact.bytes ?: "—"} B · " +
                    "SHA-256 ${artifact.sha256 ?: "未计算"} · " +
                    "是否存在 ${if (artifact.present) "是" else "否"}"
            )
        }
    }
    add("结论：${archive.result?.summary ?: "未记录"}")
    add(
        "七步：" + (archive.result?.steps?.entries?.joinToString("、") {
            "${taskStepLabel(it.key)}：${taskStepStateLabel(it.value)}"
        } ?: "未记录")
    )
    archive.evidence?.let { add("证据：$it") }
    archive.source?.let { add("来源：${it.sourceId ?: "—"} · ${it.sourceLabel ?: "—"}") }
    archive.notes.orEmpty().forEach { add("备注：$it") }
}
