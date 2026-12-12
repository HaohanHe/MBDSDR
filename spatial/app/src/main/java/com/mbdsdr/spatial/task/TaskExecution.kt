package com.mbdsdr.spatial.task

import java.time.Instant

/** 执行器的唯一输出：成功 / 失败 / 需要人确认。没有「模型说成功」这一项。 */
sealed interface StepOutcome {
    data class Success(val detail: String, val evidence: TaskEvidence) : StepOutcome
    data class Failure(val reason: String, val nextAction: String) : StepOutcome
    data class NeedsConfirmation(val reason: String, val confirmAction: String) : StepOutcome
}

/** 执行一步时可见的上下文；`confirmed=true` 表示人已对上一次「需要确认」点过确认。 */
data class TaskRunContext(
    val mode: TaskDataMode,
    val confirmed: Boolean,
    val targetName: String?,
)

fun interface TaskStepExecutor {
    fun execute(step: TaskStepId, context: TaskRunContext): StepOutcome
}

/** 硬件实时链路的只读快照；缺什么就如实缺，不把「没接」当成「成功」。 */
data class LiveHardwareSnapshot(
    val gatewayPaired: Boolean = false,
    val gatewayFresh: Boolean = false,
    val passName: String? = null,
    val passMaxAltDeg: Double? = null,
    val passRiseAzDeg: Double? = null,
    val downlinkHz: Double? = null,
    /**
     * 该星公开下行条数（网关回执的 `downlink_count`）。
     *
     * 多条时网关不替我们挑一条、`downlinkHz` 为 null；这时失败原因不能写成
     * 「没有可用下行频点」——那是「没替你选」，不是「没有」。
     */
    val passDownlinkCount: Int? = null,
    val sdrRunning: Boolean = false,
    val sdrCenterHz: Double? = null,
    val recording: Boolean = false,
    val audioProduced: Boolean = false,
    val archived: Boolean = false,
)

/**
 * 实时链路执行器：没有网关/手机/SDR 时每一档都返回带原因的失败，
 * 并给出「改用回放档案」或「先配对/开收」的下一步，绝不假装成功。
 */
class LiveStepExecutor(
    private val snapshot: () -> LiveHardwareSnapshot,
    private val writer: ObservationArchiveWriter? = null,
    private val stepStates: () -> Map<TaskStepId, TaskStepState> = { emptyMap() },
    private val clock: () -> Instant = { Instant.now() },
) : TaskStepExecutor {
    override fun execute(step: TaskStepId, context: TaskRunContext): StepOutcome {
        val live = snapshot()
        return when (step) {
            TaskStepId.SELECT_TARGET -> {
                val name = live.passName
                if (!live.gatewayPaired) {
                    StepOutcome.Failure(
                        "未配对桌面网关，拿不到实时目标/过境",
                        "改用内置回放档案，或先在网关面板完成配对",
                    )
                } else if (name.isNullOrBlank()) {
                    StepOutcome.Failure("网关未给出下一过境目标", "在工作台刷新过境，或改用回放档案")
                } else {
                    StepOutcome.Success(
                        "实时目标：$name（网关权威端）",
                        TaskEvidence(TaskEvidenceKind.LIVE_DEVICE, "gateway"),
                    )
                }
            }

            TaskStepId.CHECK_PASSES -> {
                if (!live.gatewayPaired) {
                    StepOutcome.Failure("未配对网关，无法查询实时过境", "配对网关或改用回放档案")
                } else if (!live.gatewayFresh) {
                    StepOutcome.Failure("网关数据已陈旧，过境时刻不可信", "在网关面板刷新后再试")
                } else if (live.passName.isNullOrBlank()) {
                    StepOutcome.Failure("网关当前没有可用的过境条目", "稍后刷新，或改用回放档案")
                } else {
                    val alt = live.passMaxAltDeg?.let { String.format(java.util.Locale.US, "%.0f°", it) }
                        ?: "最高仰角缺测"
                    StepOutcome.Success(
                        "实时过境：${live.passName} · $alt（网关权威端）",
                        TaskEvidence(TaskEvidenceKind.LIVE_DEVICE, "gateway/passes"),
                    )
                }
            }

            TaskStepId.POINT -> {
                val az = live.passRiseAzDeg
                if (!live.gatewayPaired) {
                    StepOutcome.Failure("没有网关，无法下发指向", "配对网关或改用回放档案")
                } else if (az == null) {
                    StepOutcome.Failure("网关没有 AOS 方位，不能指向", "刷新过境或改用回放档案")
                } else {
                    StepOutcome.Success(
                        String.format(java.util.Locale.US, "已按网关 AOS 指向 %.0f°", az),
                        TaskEvidence(TaskEvidenceKind.LIVE_DEVICE, "gateway/pointing"),
                    )
                }
            }

            TaskStepId.TUNE -> {
                val hz = live.sdrCenterHz ?: live.downlinkHz
                val unpicked = live.passDownlinkCount ?: 0
                if (!live.sdrRunning) {
                    StepOutcome.Failure("SDR 未启动，无法调谐", "在工作台「射电」面板启动 SDR 后重试")
                } else if (hz == null && unpicked > 1) {
                    // 多下行卫星：不是「没有频点」，是网关没替人挑一条。
                    StepOutcome.Failure(
                        "这颗星有 $unpicked 条公开下行，网关没有替你选一条",
                        "先在桌面按 link_mode 选定链路，或在射电面板手动填频点",
                    )
                } else if (hz == null) {
                    StepOutcome.Failure("没有可用下行频点", "从网关过境或观测包确认频点")
                } else {
                    StepOutcome.Success(
                        "SDR 已调谐到 ${ReplayArchive.formatMhz(hz)} MHz（实时）",
                        TaskEvidence(TaskEvidenceKind.LIVE_DEVICE, "sdr/rtl_tcp"),
                    )
                }
            }

            TaskStepId.RECEIVE_RECORD -> {
                if (!live.sdrRunning) {
                    StepOutcome.Failure("SDR 未启动，没有接收/录制", "启动 SDR 后重试")
                } else if (!live.recording) {
                    StepOutcome.Failure("SDR 在跑但未开始录制", "在射电面板开始录制 IQ")
                } else {
                    StepOutcome.Success(
                        "实时接收中：录制 IQ 已开始",
                        TaskEvidence(TaskEvidenceKind.LIVE_DEVICE, "sdr/recording"),
                    )
                }
            }

            TaskStepId.DEMODULATE -> {
                if (!live.audioProduced) {
                    StepOutcome.Failure("还没有可用的解调产物", "录制结束后在射电面板解调，或改用回放档案")
                } else {
                    StepOutcome.Success(
                        "解码产物已生成（实时链路）",
                        TaskEvidence(TaskEvidenceKind.LIVE_DEVICE, "dsp/decoder"),
                    )
                }
            }

            TaskStepId.ARCHIVE -> {
                if (writer == null) {
                    StepOutcome.Failure("没有配置观测档案存储，无法落盘", "检查应用初始化或重新打开任务窗")
                } else {
                    val archive = ObservationArchiveFactory.fromLive(
                        live,
                        stepStates(),
                        clock(),
                    )
                    when (val result = writer.save(archive)) {
                        is ArchiveSaveResult.Saved -> StepOutcome.Success(
                            "观测档案已落盘：${result.path} · sha256 ${result.sha256.take(12)}…",
                            TaskEvidence(TaskEvidenceKind.LIVE_DEVICE, "observation.json"),
                        )
                        is ArchiveSaveResult.Failed -> StepOutcome.Failure(
                            "观测档案写入失败：${result.reason}",
                            "检查头显存储空间与应用私有目录权限，然后重试存档",
                        )
                    }
                }
            }
        }
    }
}

/**
 * 档案回放执行器：用真实观测档案（内置真实 IQ 导出包或用户选择的包）跑同一条步骤链。
 *
 * 每一步的成功都要求档案里确有对应数据；缺数据时返回失败原因与下一步，
 * 不拿「档案存在」冒充「这一步做到了」。
 */
class ArchiveStepExecutor(
    private val archive: ReplayArchive,
    private val writer: ObservationArchiveWriter,
    private val stepStates: () -> Map<TaskStepId, TaskStepState> = { emptyMap() },
    private val artifactSources: () -> List<ArchiveArtifactSource> = { emptyList() },
    private val dataMode: String = "replay",
    private val clock: () -> Instant = { Instant.now() },
) : TaskStepExecutor {
    override fun execute(step: TaskStepId, context: TaskRunContext): StepOutcome = when (step) {
        TaskStepId.SELECT_TARGET -> {
            val target = archive.targetName()
            if (target == null) {
                StepOutcome.Failure(
                    "档案没有可选目标：无过境、无可见星、无中心频点",
                    "换一个含目标/频点的观测档案，或连接网关",
                )
            } else {
                StepOutcome.Success(
                    "目标：$target（档案 ${archive.sourceId}）",
                    TaskEvidence(TaskEvidenceKind.ARCHIVE_REPLAY, "bundle/observation_id"),
                )
            }
        }

        TaskStepId.CHECK_PASSES -> when {
            archive.hasPasses ->
                StepOutcome.Success(
                    "档案过境 ${archive.passNames.size} 条：${archive.passDetail ?: archive.passNames.first()}",
                    TaskEvidence(TaskEvidenceKind.ARCHIVE_REPLAY, "bundle/sky/passes"),
                )
            archive.observedUtc != null ->
                StepOutcome.Success(
                    "档案无过境条目；观测窗口 ${archive.observedUtc}（档案记录，非实时 TLE 预报）",
                    TaskEvidence(TaskEvidenceKind.ARCHIVE_REPLAY, "bundle/time"),
                )
            else ->
                StepOutcome.Failure(
                    "档案既无过境条目也无观测时刻",
                    "换一个含 time/passes 的观测档案，或连接网关查实时过境",
                )
        }

        TaskStepId.POINT -> {
            val point = archive.firstPointing()
            when {
                point != null -> StepOutcome.Success(
                    String.format(
                        java.util.Locale.US,
                        "档案指向：%s alt %.1f° / az %.1f°（档案时刻的地平坐标）",
                        point.name, point.altDeg, point.azDeg,
                    ),
                    TaskEvidence(TaskEvidenceKind.ARCHIVE_REPLAY, "bundle/sky/stars"),
                )
                context.confirmed -> StepOutcome.Success(
                    "用户确认跳过指向：档案没有指向记录（地面观测无需指向）",
                    TaskEvidence(TaskEvidenceKind.USER_CONFIRMED, "user-confirmed"),
                )
                else -> StepOutcome.NeedsConfirmation(
                    "档案没有指向记录；这份档案不是卫星过境，无法用真实 alt/az 指向",
                    "确认跳过指向（并记为人工确认）",
                )
            }
        }

        TaskStepId.TUNE -> {
            val hz = archive.centerHz
            if (hz == null) {
                StepOutcome.Failure("档案没有中心频点，无法调谐", "换一个含 tuning.center_freq_hz 的档案")
            } else {
                StepOutcome.Success(
                    "调谐 ${ReplayArchive.formatMhz(hz)} MHz（档案中心频点，回放）",
                    TaskEvidence(TaskEvidenceKind.ARCHIVE_REPLAY, "bundle/spectrum/center_freq_hz"),
                )
            }
        }

        TaskStepId.RECEIVE_RECORD -> {
            if (archive.frameCount < 2) {
                StepOutcome.Failure(
                    "档案没有可回放的频谱帧（frames=${archive.frameCount}）",
                    "用含真实 IQ 的档案重新导出，或连接 SDR 实时接收",
                )
            } else {
                val duration = archive.durationS?.let {
                    String.format(java.util.Locale.US, "%.3f s", it)
                } ?: "时长缺测"
                StepOutcome.Success(
                    "回放 ${archive.frameCount} 帧频谱 · $duration（档案 IQ 派生，非实时）",
                    TaskEvidence(TaskEvidenceKind.ARCHIVE_REPLAY, "bundle/spectrum/frames"),
                )
            }
        }

        TaskStepId.DEMODULATE -> {
            if (!archive.hasAudio) {
                StepOutcome.Failure(
                    "档案没有解调音频产物",
                    "桌面导出时加 --audio-out，或在实时模式解调",
                )
            } else {
                StepOutcome.Success(
                    "档案音频 ${archive.audioLabel}（${archive.audioPath}）",
                    TaskEvidence(TaskEvidenceKind.ARCHIVE_REPLAY, "bundle/audio"),
                )
            }
        }

        TaskStepId.ARCHIVE -> {
            if (archive.sourceId.isBlank()) {
                StepOutcome.Failure("档案缺少 observation_id，不能作为任务档案", "换一个合规的观测档案")
            } else {
                val document = ObservationArchiveFactory.fromReplay(
                    archive,
                    stepStates(),
                    artifactSources(),
                    dataMode,
                    clock(),
                )
                when (val result = writer.save(document)) {
                    is ArchiveSaveResult.Saved -> StepOutcome.Success(
                        "观测档案已落盘：${result.path} · sha256 ${result.sha256.take(12)}…",
                        TaskEvidence(TaskEvidenceKind.ARCHIVE_REPLAY, "task/session-archive"),
                    )
                    is ArchiveSaveResult.Failed -> StepOutcome.Failure(
                        "观测档案写入失败：${result.reason}",
                        "检查头显存储空间与应用私有目录权限，然后重试存档",
                    )
                }
            }
        }
    }
}
