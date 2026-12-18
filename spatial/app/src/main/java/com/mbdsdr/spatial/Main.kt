package com.mbdsdr.spatial

import android.annotation.SuppressLint
import android.app.Activity
import android.app.Application
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.LifecycleOwner
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import com.mbdsdr.spatial.sky.BaseSky
import com.mbdsdr.spatial.sky.CalibrationStatus
import com.mbdsdr.spatial.sky.ExampleSites
import com.mbdsdr.spatial.sky.PointingCalibration
import com.mbdsdr.spatial.sky.PointingCalibrationMath
import com.mbdsdr.spatial.sky.PointingCalibrationStore
import com.mbdsdr.spatial.sky.SharedPrefsPointingCalibrationStore
import com.mbdsdr.spatial.sky.SkyOrientation
import com.mbdsdr.spatial.sky.StageYaw
import com.mbdsdr.spatial.equipment.EquipmentLayout
import com.mbdsdr.spatial.equipment.EquipmentSceneHolder
import com.mbdsdr.spatial.gesture.Gesture
import com.mbdsdr.spatial.gesture.GestureRecognizer
import com.mbdsdr.spatial.gesture.HandGeometry
import com.mbdsdr.spatial.gesture.HandPoints
import com.mbdsdr.spatial.gesture.HandSample
import com.mbdsdr.spatial.gesture.Vec3
import com.pico.spatial.tracking.hand.HandJoint
import com.pico.spatial.tracking.hand.HandPose
import kotlinx.coroutines.channels.Channel
import com.mbdsdr.spatial.sky.SkySphereHolder
import com.mbdsdr.spatial.sky.SolarSystem
import com.mbdsdr.spatial.anchor.ObservationStation
import com.mbdsdr.spatial.anchor.PicoWorldAnchorBridge
import com.mbdsdr.spatial.anchor.PrefsAnchorUuidStore
import com.mbdsdr.spatial.anchor.WorldAnchorManager
import com.mbdsdr.spatial.net.HeadsetActionHandler
import com.mbdsdr.spatial.net.HeadsetCommandClient
import com.mbdsdr.spatial.net.HeadsetCommandProcessor
import com.mbdsdr.spatial.net.HeadsetCommandProtocol
import com.mbdsdr.spatial.net.HeadsetPointingClient
import com.mbdsdr.spatial.net.CommandOutcome
import com.mbdsdr.spatial.net.stringArgument
import com.mbdsdr.spatial.net.result
import com.mbdsdr.spatial.tracking.TrackingHub
import com.mbdsdr.spatial.usb.LocalDeviceCard
import com.mbdsdr.spatial.ui.FriendlyError
import com.mbdsdr.spatial.ui.SessionFlags
import com.mbdsdr.spatial.ui.WelcomeMemory
import com.mbdsdr.spatial.ui.WelcomePolicy
import com.mbdsdr.spatial.ui.LayoutMemory
import com.mbdsdr.spatial.gnss.LocalGnssHub
import com.pico.spatial.ui.foundation.dsl.Stage
import androidx.compose.foundation.layout.Box
import com.pico.spatial.ui.foundation.content.SpatialView
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.wrapContentHeight
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import com.mbdsdr.spatial.sky.angularDiameterToRadius
import com.mbdsdr.spatial.sky.quatPointing
import com.pico.spatial.core.ecs.TransformComponent
import com.pico.spatial.core.ecs.Entity
import com.pico.spatial.core.ecs.AnchorEntity
import com.pico.spatial.core.ecs.anchor.AnchorTarget
import com.pico.spatial.core.math.Vector3
import com.pico.spatial.core.math.Quat
import com.pico.spatial.ui.foundation.content.panelSize
import com.pico.spatial.tracking.DataProvider
import com.pico.spatial.tracking.hand.HandTrackingData
import com.pico.spatial.tracking.hand.HandTrackingProvider
import java.io.File
import java.time.Instant
import java.time.ZoneOffset
import java.util.concurrent.atomic.AtomicBoolean
import java.time.format.DateTimeFormatter
import androidx.compose.animation.core.tween
import androidx.compose.animation.core.Animatable
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mbdsdr.spatial.R
import com.mbdsdr.spatial.ui.UiTokens
import com.mbdsdr.spatial.ui.UiType
import com.mbdsdr.spatial.ui.ActionChip
import com.mbdsdr.spatial.ui.GlassPanel
import com.mbdsdr.spatial.ui.Hairline
import com.mbdsdr.spatial.ui.MetricBlock
import com.mbdsdr.spatial.ui.NoticeLine
import com.mbdsdr.spatial.ui.PrimaryAction
import com.mbdsdr.spatial.ui.SectionTitle
import com.mbdsdr.spatial.ui.StatusChip
import com.mbdsdr.spatial.ui.StatusColumn
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.offset
import com.mbdsdr.spatial.audio.AudioPlayback
import com.mbdsdr.spatial.audio.NightAmbience
import com.mbdsdr.spatial.audio.SpatialAudioAnchor
import com.mbdsdr.spatial.audio.SpatialBundlePlayback
import com.mbdsdr.spatial.sky.HorizonProjection
import com.mbdsdr.spatial.audio.MediaPlayerAudioPlayback
import com.mbdsdr.spatial.audio.StopResult
import com.mbdsdr.spatial.data.AudioFormat
import com.mbdsdr.spatial.data.BundleDocuments
import com.mbdsdr.spatial.data.BundleStore
import com.mbdsdr.spatial.data.EventRow
import com.mbdsdr.spatial.data.PassFormat
import com.mbdsdr.spatial.data.SkyFormat
import com.mbdsdr.spatial.data.SpatialBundle
import com.mbdsdr.spatial.data.SpectrumFormat
import com.mbdsdr.spatial.data.StationFormat
import com.mbdsdr.spatial.data.Star
import com.mbdsdr.spatial.data.TimelineFormat
import com.mbdsdr.spatial.data.visibleDsos
import com.mbdsdr.spatial.data.visibleStars
import com.mbdsdr.spatial.net.GatewayController
import com.mbdsdr.spatial.net.GatewayFormat
import com.mbdsdr.spatial.net.GatewayUiState
import com.mbdsdr.spatial.net.PassCommand
import com.mbdsdr.spatial.net.PassTarget
import com.mbdsdr.spatial.net.PassTrack
import com.mbdsdr.spatial.net.TrackPoint
import com.mbdsdr.spatial.net.SharedPrefsGatewayPairingStore
import com.mbdsdr.spatial.pointing.Hand as PointingHand
import com.mbdsdr.spatial.pointing.IdleReason
import com.mbdsdr.spatial.pointing.NameplateOrientation
import com.mbdsdr.spatial.pointing.PointingController
import com.mbdsdr.spatial.pointing.PointingOutcome
import com.mbdsdr.spatial.pointing.PointingState
import com.mbdsdr.spatial.pointing.PointingTarget
import com.mbdsdr.spatial.pointing.SharedMarkerCodec
import com.mbdsdr.spatial.pointing.SharedSkyMarker
import com.mbdsdr.spatial.pointing.TargetKind
import com.mbdsdr.spatial.pointing.TransportResult
import com.mbdsdr.spatial.poetics.Narrative
import com.mbdsdr.spatial.poetics.Folklore
import com.mbdsdr.spatial.poetics.SkyBody
import com.mbdsdr.spatial.poetics.SkyFingerprint
import com.mbdsdr.spatial.poetics.SkyStory
import com.mbdsdr.spatial.poetics.StoryBeats
import com.mbdsdr.spatial.poetics.IntroState
import com.mbdsdr.spatial.poetics.LinkLine
import com.mbdsdr.spatial.poetics.Tarot
import com.mbdsdr.spatial.poetics.TarotReading
import com.mbdsdr.spatial.sdr.LinkModeHint
import com.mbdsdr.spatial.sdr.SdrFormat
import com.mbdsdr.spatial.sdr.SdrRuntimeFormat
import com.mbdsdr.spatial.sdr.SdrRuntimeStatus
import com.mbdsdr.spatial.sky.Selection
import com.mbdsdr.spatial.sky.SkyCanvas
import com.mbdsdr.spatial.sky.SkyDisplayMode
import com.mbdsdr.spatial.sky.SkyModeStateMachine
import com.mbdsdr.spatial.sky.sameStar
import com.mbdsdr.spatial.sky.SkyTour
import com.mbdsdr.spatial.sky.SkyRender
import com.mbdsdr.spatial.sky.SpectrumCanvas
import com.mbdsdr.spatial.ui.ArchivePanel
import com.mbdsdr.spatial.ui.GatewayPanel
import com.mbdsdr.spatial.ui.EquipmentWorkbenchCatalog
import com.mbdsdr.spatial.ui.HardwareModelCatalog
import com.mbdsdr.spatial.ui.HardwareModelGallery
import com.mbdsdr.spatial.ui.TripoHardwareCatalog
import com.mbdsdr.spatial.ui.LayoutOpKind
import com.mbdsdr.spatial.ui.PassesPanel
import com.mbdsdr.spatial.ui.PassActions
import com.mbdsdr.spatial.ui.SdrPanel
import com.mbdsdr.spatial.ui.LiveSpectrumCanvas
import com.mbdsdr.spatial.ui.StationPanel
import com.mbdsdr.spatial.ui.TerrainPreview
import com.mbdsdr.spatial.ui.TaskPanel
import com.mbdsdr.spatial.ui.WindowLayout
import com.mbdsdr.spatial.task.ArchiveArtifactSource
import com.mbdsdr.spatial.task.ArchiveList
import com.mbdsdr.spatial.task.ArchiveStepExecutor
import com.mbdsdr.spatial.task.BuiltinReplayArchive
import com.mbdsdr.spatial.task.LiveHardwareSnapshot
import com.mbdsdr.spatial.task.LiveStepExecutor
import com.mbdsdr.spatial.task.ObservationArchive
import com.mbdsdr.spatial.task.ObservationArchiveStore
import com.mbdsdr.spatial.task.ObservationTaskSession
import com.mbdsdr.spatial.task.ReplayArchive
import com.mbdsdr.spatial.task.StabilitySoakRunner
import com.mbdsdr.spatial.task.StepOutcome
import com.mbdsdr.spatial.task.TaskDataMode
import com.mbdsdr.spatial.task.TaskDisplayCommand
import com.mbdsdr.spatial.task.TaskRunContext
import com.mbdsdr.spatial.task.TaskRunTicket
import com.mbdsdr.spatial.task.TaskStepExecutor
import com.mbdsdr.spatial.task.TaskStepId
import com.mbdsdr.spatial.task.TaskStepState
import com.mbdsdr.spatial.ui.rememberGatewayStatusClock
import com.pico.spatial.ui.design.Button
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text
import com.pico.spatial.ui.foundation.dsl.DefaultWindowContainer
import com.pico.spatial.ui.foundation.dsl.Immersion
import com.pico.spatial.ui.foundation.dsl.Form
import com.pico.spatial.ui.foundation.dsl.Placement
import com.pico.spatial.ui.foundation.dsl.SpatialAppScope
import com.pico.spatial.ui.foundation.dsl.WindowContainer
import com.pico.spatial.ui.foundation.dsl.WindowContainerSize
import com.pico.spatial.ui.foundation.dsl.launch
import com.pico.spatial.ui.platform.containers.LocalSpatialNavigator
import com.pico.spatial.ui.platform.containers.OpenStageResult
import com.pico.spatial.ui.platform.containers.StageStyle
import com.pico.spatial.ui.platform.containers.SpatialNavigator
import com.pico.spatial.ui.platform.resize.ContainerResizeType
import com.pico.spatial.ui.platform.stub.SpatialLaunchActivity
import java.util.Locale
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive

/** 子窗口的尺寸/锚点/方位只从 [WindowLayout] 取，不在注册处另写一份。 */
private val SPECTRUM_SPEC = WindowLayout.companion("spectrum")!!
private val ARCHIVE_SPEC = WindowLayout.companion("archive")!!
private val STATION_SPEC = WindowLayout.companion("station")!!
private val TASK_SPEC = WindowLayout.companion(WindowLayout.TASK_ID)!!

/**
 * 应用级共享状态：一个 WindowContainer 对应一个独立 Activity，
 * remember 的局部状态无法跨窗口，所以观测包放在进程级状态里。
 * 只有「头顶」窗口写入 bundle，其余三个窗口只读。
 */
private class ObservationState {
    val store = BundleStore()
    var bundle by mutableStateOf<SpatialBundle?>(null)
    var error by mutableStateOf<String?>(null)
    var playing by mutableStateOf(false)
    var audioError by mutableStateOf<String?>(null)
    /** 停止/释放结果未知：旧声音可能仍在，按钮只提供重试停止。 */
    var audioStopUnknown by mutableStateOf(false)
    /** 「回看」请求「听见」跳到的秒数；消费后置回 null，避免重复触发。 */
    var requestedAtS by mutableStateOf<Double?>(null)
    /** 「回看」的一条结果提示：跳转成功或不能跳的原因。 */
    var jumpNote by mutableStateOf<String?>(null)
    /** 头顶选中的星；回看只据此高亮 detail 里确有同名目标的事件。 */
    var selectedStar by mutableStateOf<Star?>(null)
    /**
     * 多设备网关（M4.1）：控制器与快照放进程级，跨窗口共享。
     * token 仍只在本进程内存；「此刻」只读转述全景与桌面硬件状态，
     * 不覆盖 bundle 的站址/时刻。
     */
    val gateway = GatewayController()
    var gatewaySnapshot by mutableStateOf(GatewayUiState())
    /** PICO Spatial 音频节点：实时收听与包内回放共用同一个世界方向锚点。 */
    val spatialAudio = SpatialAudioAnchor()
    /** 回放优先空间音频；没有 3D 场景/绑定失败时退回原生 MediaPlayer。 */
    val player: AudioPlayback = SpatialBundlePlayback(spatialAudio, MediaPlayerAudioPlayback())
    /** 最近一次回放/收听的「空间音频或降级原因」，直接显示给用户。 */
    var audioModeNote by mutableStateOf<String?>(null)
    /** SAF 目录授权与包内音频 URI 只随当前包保存；换包或失败时清空。 */
    var treeUri: Uri? = null
    var audioUri: Uri? = null
    /** 天球「开收」写入的下行频点（MHz）；SDR 面板消费后清空。 */
    var sdrPresetMhz by mutableStateOf<Double?>(null)
    /** 「开收」同时带过去的链路模式（sstv/apt/nfm…）；只做提示，不自动开始。 */
    var sdrPresetMode by mutableStateOf<String?>(null)
    /**
     * 用户在工作台候选 chip 里挑定的那条链路（频点 Hz + 它属于哪条过境）。
     *
     * 多链路星的 `/passes` 不给单一 `downlink_hz`，天球 HUD 的「多普勒 ±」
     * 因此一直是空的——可用户明明已经挑了、也在那条频点上收。记住「挑了哪条、
     * 属于哪条过境」，HUD 就能按同一条算；带过境名是为了换过境后不拿上一颗
     * 星的频点去算多普勒（那会算出一个数，但对象是错的）。
     */
    var pickedLinkHz by mutableStateOf<Double?>(null)
    var pickedLinkPassName by mutableStateOf<String?>(null)
    /**
     * 工作台「今晚」行交给天球的**待对准过境**；天球消费后清空。
     *
     * 传的是过境本身而不是算好的方位/高度：方位要用沉浸界面那台时钟
     * （含 QA 的模拟时间）算，墙钟算出来的方向在模拟时间里是错的。
     */
    var pendingAimPass by mutableStateOf<PassTarget?>(null)
    /** SDR 面板上报的运行摘要；天球 HUD 直接读，没有会话时为 null。 */
    /** 默认不显示望远镜/八木；它们是教学道具，不是夜空的常驻装饰。 */
    var showEquipment by mutableStateOf(false)
    var sdrRuntime by mutableStateOf<SdrRuntimeStatus?>(null)
    /** 工作台实时 SDR 的最新一帧，供沉浸小窗复用；没有会话时为空。 */
    var sdrSpectrum by mutableStateOf<FloatArray>(FloatArray(0))
    /** 跨 Stage / 窗口的只听模式；窗口里的「返回观测站」也要能恢复场景。 */
    var sdrOnly by mutableStateOf(false)
    /** 任务窗口与天球 HUD 共享的观测任务会话；窗口开关不重置它。 */
    val task = ObservationTaskSession()
    var taskArchive by mutableStateOf<ReplayArchive?>(null)
    /** 头显本地观测档案存储；由 Application 用 filesDir 初始化。 */
    var archiveStore: ObservationArchiveStore? = null
    var archiveList by mutableStateOf<ArchiveList?>(null)
    var archiveProblems by mutableStateOf<List<String>>(emptyList())
    var archiveDetail by mutableStateOf<ObservationArchive?>(null)
    var archiveReadError by mutableStateOf<String?>(null)
    /** 数据来源标注：内置回放档案 / 用户档案 / 实时链路。 */
    var taskSourceLabel by mutableStateOf("")
    /** 会话是普通 Kotlin 对象，用它把状态变化推给 Compose。 */
    var taskVersion by mutableStateOf(0)
    /** 内置回放档案只引导一次；用户换包后不再覆盖。 */
    var replayBootstrapped = false
    var taskWindowOpened = false
    var soakSummary by mutableStateOf<String?>(null)
    /** 指向校准：stage 相对真北的偏航残差；null = 未校准。 */
    var pointingCalibration by mutableStateOf<PointingCalibration?>(null)
    var pointingCalibrationStore: PointingCalibrationStore? = null
    /** QA only: populated by the launching Activity; never used by release UI. */
    var qaHideGround = false
    var qaGroundUv = false
}

private val appState = ObservationState()

/**
 * 显示模式的跨窗口落盘：工作台决定「以哪种样式进入」，沉浸 HUD 读取并切换。
 * 只存用户意图；真正生效的样式仍以 openStage 的 style 为准。
 */
private object SkyModeStore {
    private const val PREFS = "sky-display"
    private const val KEY = "mode"

    @Volatile
    private var cached: SkyDisplayMode? = null

    fun load(context: Context): SkyDisplayMode {
        cached?.let { return it }
        val raw = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getString(KEY, null)
        return SkyDisplayMode.fromPref(raw).also { cached = it }
    }

    fun save(context: Context, mode: SkyDisplayMode) {
        cached = mode
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().putString(KEY, mode.prefValue).apply()
    }
}

/**
 * 民俗层的持久化开关：默认关闭（spec §8.5 / 判据 24）。
 *
 * 只存用户显式选择；读取失败按关闭处理——多显示一层文化叫法比少显示
 * 更容易越界，宁可默认不显示。
 */
private object FolkloreStore {
    private const val PREFS = "sky-folklore"
    private const val KEY = "on"

    fun load(context: Context): Boolean =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(KEY, false)

    fun save(context: Context, on: Boolean) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().putBoolean(KEY, on).apply()
    }
}

/**
 * 模式切换要「关 Stage → 重开 Stage」，必须活在 Stage 的组合作用域之外；
 * 用进程级 scope，Stage 关闭不会把这个协程一起取消。
 */
private val modeSwitchScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

/** 停止结果直接驱动 UI；未知时保留错误与重试入口，绝不显示成已停止。 */
private fun stopAudio(state: ObservationState) {
    state.playing = false
    when (val result = state.player.stop()) {
        StopResult.Confirmed -> {
            state.audioStopUnknown = false
            state.audioError = null
            state.audioModeNote = null
        }
        is StopResult.Unknown -> {
            state.audioStopUnknown = true
            state.audioError = result.message
        }
    }
}

/** 播放器终止回调也按是否仍有未释放实例决定能否开始新曲。 */
private fun audioPlaybackEnded(state: ObservationState, error: String?) {
    state.playing = false
    state.audioStopUnknown = !state.player.canStart
    state.audioError = error ?: state.player.lastError
    state.audioModeNote = state.player.modeNote
}

/**
 * Spatial 应用入口：默认四窗——主窗口「头顶」，子窗口「听见」「回看」「此刻」。
 *
 * 多窗口依据（BOM 6.2.8）：
 * - 样本 SpatialAudio/Main.kt:49-61 用一份 WindowContainer(id, form, defaultSize, ...) 注册额外窗口；
 * - 样本 WelcomeSpace/Main.kt:36-59 同时使用 DefaultWindowContainer 与 WindowContainer；
 * - 关联网页样本 README.md:31 说明子窗口是独立可交互窗口。
 * WindowContainer 的 content 由独立 Activity 承载，打开需要一个 tag，
 * 见样本 SpatialAudio/ui/ImmersiveScene.kt:42-52 的 openWindowContainer(id, tag)。
 */
fun mainApp(scope: SpatialAppScope) =
    with(scope) {
        val state = appState

        // 直接进 Stage 时不要再叠一个平面工作台窗口：那会在沉浸天球正中央
        // 出现一块圆形 2D 星图（用户看到的「中间一个黑盘」）。
        // 工作台只在 LaunchActivity 里创建 DefaultWindowContainer。
        if (!AppHost.stageOnly) {
            DefaultWindowContainer {
                PicoTheme {
                    SkyWindow(
                        state = state,
                        modifier = Modifier.windowConstraints(
                            minWidth = WindowLayout.SKY_MIN_WIDTH_DP.dp,
                            minHeight = WindowLayout.SKY_MIN_HEIGHT_DP.dp,
                        ),
                    )
                }
            }
        }

        // 沉浸 Full Space：整个空间即天球。显式入口；模拟器渲染未目验，真机待验。
        // Stage 内容与普通窗口一样需要 PicoTheme，否则排版/字号回退到裸 Compose。
        // Progressive：皇冠键在 12–100 之间连续混合现实房间与观测站。
        // 最低值不能是 0，否则系统会把 HUD、望远镜和星空一起隐藏。
        // 默认 78 先让星空与右侧设备成为主角，往回拧仍能回到真实房间。
        Stage(id = "immersive-sky", immersion = Immersion(default = 78, min = 12, max = 100)) {
            PicoTheme { ImmersiveRoot(state) }
        }

        // 工作台：Stage 之上按需打开的一块平面窗口。
        // 不再依赖 LaunchActivity 的 Default 容器（MAIN 已是 Stage，SDK 不会注册它）。
        WindowContainer(
            id = WindowLayout.WORKBENCH_SPEC.id,
            form = Form.Planar,
            defaultSize = WindowContainerSize(
                WindowLayout.WORKBENCH_SPEC.widthDp.dp,
                WindowLayout.WORKBENCH_SPEC.heightDp.dp,
            ),
            resizeType = ContainerResizeType.ContentSize,
            enableMaterialBackground = false,
            placement = { WindowLayout.placementFor(WindowLayout.WORKBENCH_SPEC, containers, LayoutMemory.sideFor(WindowLayout.WORKBENCH_SPEC.id)) },
        ) {
            PicoTheme {
                val navigator = LocalSpatialNavigator.current
                WorkbenchWindow(
                    state = state,
                    onOpenSpectrum = {
                        navigator.openWindowContainer(SPECTRUM_SPEC.id, SPECTRUM_SPEC.tag, Bundle())
                    },
                    onOpenArchive = {
                        navigator.openWindowContainer(ARCHIVE_SPEC.id, ARCHIVE_SPEC.tag, Bundle())
                    },
                    onOpenStation = {
                        navigator.openWindowContainer(STATION_SPEC.id, STATION_SPEC.tag, Bundle())
                    },
                    onOpenTask = {
                        navigator.openWindowContainer(TASK_SPEC.id, TASK_SPEC.tag, Bundle())
                    },
                    onClose = {
                        navigator.closeWindowContainer(
                            WindowLayout.WORKBENCH_SPEC.id,
                            WindowLayout.WORKBENCH_SPEC.tag,
                        )
                    },
                    onResetLayout = { resetWindowLayout(navigator) },
                    modifier = Modifier.windowConstraints(
                        width = WindowLayout.WORKBENCH_SPEC.widthDp.dp,
                        height = WindowLayout.WORKBENCH_SPEC.heightDp.dp,
                    ),
                )
            }
        }

        WindowContainer(
            id = SPECTRUM_SPEC.id,
            form = Form.Planar,
            defaultSize = WindowContainerSize(SPECTRUM_SPEC.widthDp.dp, SPECTRUM_SPEC.heightDp.dp),
            resizeType = ContainerResizeType.ContentSize,
            enableMaterialBackground = false,
            placement = { WindowLayout.placementFor(SPECTRUM_SPEC, containers, LayoutMemory.sideFor(SPECTRUM_SPEC.id)) },
        ) {
            PicoTheme {
                SpectrumWindow(
                    state = state,
                    modifier = Modifier.windowConstraints(
                        width = if (state.sdrOnly) 860.dp else SPECTRUM_SPEC.widthDp.dp,
                        height = if (state.sdrOnly) 560.dp else SPECTRUM_SPEC.heightDp.dp,
                    ),
                )
            }
        }

        WindowContainer(
            id = ARCHIVE_SPEC.id,
            form = Form.Planar,
            defaultSize = WindowContainerSize(ARCHIVE_SPEC.widthDp.dp, ARCHIVE_SPEC.heightDp.dp),
            resizeType = ContainerResizeType.ContentSize,
            enableMaterialBackground = true,
            placement = { WindowLayout.placementFor(ARCHIVE_SPEC, containers, LayoutMemory.sideFor(ARCHIVE_SPEC.id)) },
        ) {
            PicoTheme {
                ArchiveWindow(
                    state = state,
                    modifier = Modifier.windowConstraints(
                        width = ARCHIVE_SPEC.widthDp.dp,
                        height = ARCHIVE_SPEC.heightDp.dp,
                    ),
                )
            }
        }

        WindowContainer(
            id = STATION_SPEC.id,
            form = Form.Planar,
            defaultSize = WindowContainerSize(STATION_SPEC.widthDp.dp, STATION_SPEC.heightDp.dp),
            resizeType = ContainerResizeType.ContentSize,
            enableMaterialBackground = true,
            placement = { WindowLayout.placementFor(STATION_SPEC, containers, LayoutMemory.sideFor(STATION_SPEC.id)) },
        ) {
            PicoTheme {
                StationWindow(
                    state = state,
                    modifier = Modifier.windowConstraints(
                        width = STATION_SPEC.widthDp.dp,
                        height = STATION_SPEC.heightDp.dp,
                    ),
                )
            }
        }

        // 任务窗口：一次观测的七步状态机。与工作台、Full Space 同时存在；
        // 固定 tag 打开＝复用（SDK 契约），不会重复新建。
        WindowContainer(
            id = TASK_SPEC.id,
            form = Form.Planar,
            defaultSize = WindowContainerSize(TASK_SPEC.widthDp.dp, TASK_SPEC.heightDp.dp),
            resizeType = ContainerResizeType.ContentSize,
            enableMaterialBackground = true,
            placement = { WindowLayout.placementFor(TASK_SPEC, containers, LayoutMemory.sideFor(TASK_SPEC.id)) },
        ) {
            PicoTheme {
                TaskWindow(
                    state = state,
                    modifier = Modifier.windowConstraints(
                        width = TASK_SPEC.widthDp.dp,
                        height = TASK_SPEC.heightDp.dp,
                    ),
                )
            }
        }
    }

/**
 * 收起全部伴随窗口（听见/回看/此刻/任务），只留主窗口「头顶」。
 * 不重新铺开四窗——需要时按「听见/回看/此刻」或工作台的入口再打开；
 * 不改 `ObservationState` 里的观测包与选中星。
 */
private fun resetWindowLayout(navigator: SpatialNavigator) {
    for (op in WindowLayout.resetPlan()) {
        when (op.kind) {
            LayoutOpKind.CLOSE -> navigator.closeWindowContainer(op.spec.id, op.spec.tag)
            LayoutOpKind.OPEN -> navigator.openWindowContainer(op.spec.id, op.spec.tag, Bundle())
        }
    }
}

/** 「现在」对齐到整分钟：天文量按分钟桶推进。 */
private fun nowMinuteEpoch(): Long {
    val seconds = System.currentTimeMillis() / 1000
    return seconds - seconds % 60
}

/** 过境弧点上限：12 个足够看出升落方向，实体/绘制量比 24 点减半。 */
private const val PASS_ARC_POINTS = 12

private fun List<Pair<Double, Double>>.downsampleArc(count: Int): List<Pair<Double, Double>> {
    if (size <= count || count < 2) return this
    val out = ArrayList<Pair<Double, Double>>(count)
    for (i in 0 until count) {
        val index = (i.toLong() * (size - 1) / (count - 1)).toInt()
        out.add(this[index])
    }
    return out
}

/**
 * 沉浸模拟时钟：秒级 [unix] 只给时钟/卫星标记这类叶子组件读，
 * 天球/HUD 主体只订阅 [minute] 派生值，避免 1 Hz 整棵重组。
 */
private class ImmersiveClock(startUnix: Long) {
    var unix by mutableStateOf(startUnix)
    val minute = derivedStateOf { unix / 60 }
}

/** 手部 AimPose 反解出的一个瞬时方向；高频写入，不直接参与整屏组合。 */
private data class HandAim(
    /** 已按当前校准换算到真北的方位，用于 HUD 显示与锁定。 */
    val az: Double,
    val alt: Double,
    /** 未补偿的 stage 方位；校准解算必须用这个观测值。 */
    val stageAz: Double,
    /** 这一帧来自哪只手；指向状态机的右手优先策略需要它。 */
    val hand: PointingHand,
    /** 传感器帧序号；值不变时 snapshot 不发射，指向取样靠它判活。 */
    val seq: Long,
)

/** LocalContext 可能被 ContextWrapper 套壳；生命周期事件需要真实的 Activity。 */
private tailrec fun Context.findActivity(): Activity? = when (this) {
    is Activity -> this
    is ContextWrapper -> baseContext.findActivity()
    else -> null
}

/** 主窗口「头顶」：加载与播放入口放在这里，星图画布占据剩余空间。 */
@Composable
private fun SkyWindow(
    state: ObservationState,
    modifier: Modifier = Modifier,
    /** 工作台窗口已经开在 Stage 之上时不再自动重开 Stage。 */
    autoEnterStage: Boolean = true,
    /** 首屏不自动叠任务窗；只有旧版 2D 主窗口或明确的演示步骤才请求打开。 */
    autoOpenTask: Boolean = false,
) {
    val context = LocalContext.current
    val navigator = LocalSpatialNavigator.current
    val closeScope = rememberCoroutineScope()
    // 下一次进入沉浸 Stage 的显示模式；落盘后 HUD 与工作台读到同一份意图。
    var immersiveMode by remember { mutableStateOf(SkyModeStore.load(context)) }
    val lifecycleOwner = remember(context) { context.findActivity() as? LifecycleOwner }
    // 官方要求：宿主 WindowContainer 销毁时，若 Stage 仍打开应一并关闭，
    // 否则窗口栈中会残留一个无人承载的 Full Space。
    DisposableEffect(lifecycleOwner) {
        val owner = lifecycleOwner
        val observer = owner?.let {
            LifecycleEventObserver { _, event ->
                if (event == Lifecycle.Event.ON_DESTROY) {
                    closeScope.launch {
                        runCatching { navigator.closeStage() }
                    }
                }
                // 从沉浸 HUD 切换模式回来后，工作台要显示同一份落盘意图。
                if (event == Lifecycle.Event.ON_START) {
                    immersiveMode = SkyModeStore.load(context)
                }
            }
        }
        if (owner != null && observer != null) {
            owner.lifecycle.addObserver(observer)
        }
        onDispose {
            if (owner != null && observer != null) {
                owner.lifecycle.removeObserver(observer)
            }
            // 伴随窗不再自动开：默认体验是沉浸天球；工作台由 HUD 显式打开。
            stopAudio(state)
            state.spatialAudio.unbindScene("工作台")
        }
    }

    // 启动即铺满 360°：主视图是沉浸天球，而不是先让人看一个矩形窗口。
    // Stage 打不开时仍留在工作台，并在坞里给出原因；不静默失败。
    // stageNote 声明必须早于这个 effect（自动进入与手动「进入沉浸」共用同一条提示）。
    var stageNote by remember { mutableStateOf<String?>(null) }
    var autoEnteredImmersive by remember { mutableStateOf(false) }
    LaunchedEffect(autoEnterStage) {
        if (!autoEnterStage) return@LaunchedEffect
        if (autoEnteredImmersive) return@LaunchedEffect
        autoEnteredImmersive = true
        val modeLabel = immersiveMode.labelZh
        val result = try {
            navigator.openStage(
                "immersive-sky",
                style = if (immersiveMode == SkyDisplayMode.PASSTHROUGH) {
                    StageStyle.Mixed
                } else {
                    StageStyle.Progressive
                },
            )
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (e: Exception) {
            stageNote = "没能自动进入沉浸：${e.message ?: e.javaClass.simpleName}。" +
                "现在可点「进入$modeLabel」重试；仍失败时先留在工作台。"
            return@LaunchedEffect
        }
        stageNote = when (result) {
            is OpenStageResult.Allowed -> null
            is OpenStageResult.NotAllowed ->
                "没能自动进入沉浸：系统当前不允许全屏空间。" +
                    "现在可点「进入$modeLabel」重试，或继续用工作台。"
            is OpenStageResult.Error ->
                "没能自动进入沉浸：${result.code} ${result.reason}。" +
                    "现在可点「进入$modeLabel」重试；仍失败时继续用工作台。"
            else -> "没能自动进入沉浸：系统没有给出原因。" +
                "现在可点「进入$modeLabel」重试。"
        }
    }

    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        if (uri != null) {
            stopAudio(state)
            state.treeUri = null
            state.audioUri = null
            state.bundle = null
            state.store.clear()
            // 旧包的跳转请求、提示与选中星不能留到新包上。
            state.requestedAtS = null
            state.jumpNote = null
            state.selectedStar = null
            val text = BundleDocuments.readText(context, uri, "bundle.json")
            if (text != null && state.store.load(text)) {
                val loaded = state.store.bundle
                val loadedAudio = AudioFormat.first(loaded?.audio ?: emptyList())
                state.audioUri = loadedAudio?.let {
                    BundleDocuments.resolve(context, uri, it.path)
                }
                state.treeUri = uri
                state.bundle = loaded
                state.taskSourceLabel =
                    "用户档案 ${loaded?.observationId ?: "未知"} · SAF 目录（非实时回放）"
                state.error = null
            } else {
                state.bundle = null
                state.error = if (text == null) {
                    "没加载成功：目录里找不到可读的 bundle.json。" +
                        "现在可重新选择观测包目录，确认根目录有 bundle.json 且可读。"
                } else {
                    "没加载成功：${state.store.lastError ?: "未知错误"}。" +
                        "现在可重新选择观测包目录，或换一个完整的观测包。"
                }
            }
        }
    }

    val bundle = state.bundle
    val audio = AudioFormat.first(bundle?.audio ?: emptyList())
    val audioUri = state.audioUri
    val skyContent = SkyFormat.renderableContent(bundle)
    val skyAllowed = SkyFormat.canRenderSky(bundle)
    var showTerrain by remember { mutableStateOf(false) }
    var showHardwareModels by remember { mutableStateOf(false) }

    var showGateway by remember { mutableStateOf(false) }
    var showSdr by remember { mutableStateOf(false) }
    var showLines by remember { mutableStateOf(true) }
    var showLabels by remember { mutableStateOf(true) }
    var showBase by remember { mutableStateOf(true) }
    // 天文量按分钟桶推进：1 Hz 只用来判断「分钟变了没有」，
    // 不再让整窗、星表列表和 Canvas 每秒重组一次。
    var nowUnix by remember { mutableStateOf(nowMinuteEpoch()) }
    LaunchedEffect(Unit) {
        while (true) {
            delay(1_000)
            val current = System.currentTimeMillis() / 1000
            if (current / 60 != nowUnix / 60) nowUnix = current
        }
    }
    // 星表 JSON 解析移出主线程；首帧先显示 ready 状态，不阻塞合成。
    var baseReady by remember { mutableStateOf(BaseSky.isLoaded) }
    LaunchedEffect(Unit) {
        if (!baseReady) {
            withContext(Dispatchers.IO) { BaseSky.load(context) }
            baseReady = BaseSky.isLoaded
        }
    }
    // 默认把任务窗口开出来：工作台 + 任务窗 + 可选 Full Space 同时存在。
    // 固定 tag 打开是复用模式；即使这里被重复触发也不会新建第二个窗口。
    LaunchedEffect(autoOpenTask) {
        if (!autoOpenTask) return@LaunchedEffect
        if (!state.taskWindowOpened) {
            state.taskWindowOpened = true
            navigator.openWindowContainer(TASK_SPEC.id, TASK_SPEC.tag, Bundle())
        }
    }
    val siteLat = bundle?.site?.latDeg ?: 0.0
    val siteLon = bundle?.site?.lonDeg ?: 0.0
    val baseStars = if (showBase && baseReady) BaseSky.starsFor(nowUnix, siteLat, siteLon) else emptyList()
    // 星表分钟桶返回同一实例；remember 避免每次重组都复制一遍 5k 颗列表。
    val stars = remember(baseStars, skyContent.stars) { baseStars + skyContent.stars }
    val dockScroll = rememberScrollState()
    val immersiveScope = rememberCoroutineScope()
    var viewAz by remember { mutableStateOf(180.0) }
    var viewAlt by remember { mutableStateOf(18.0) }
    var viewFov by remember { mutableStateOf(90.0) }
    var pointerModel by remember { mutableStateOf("astronomical-telescope") }
    var revealTrigger by remember { mutableStateOf(0) }
    val reveal = remember { Animatable(1f) }
    LaunchedEffect(revealTrigger) {
        if (revealTrigger > 0) {
            reveal.snapTo(0f)
            reveal.animateTo(1f, tween(1400))
        }
    }
    // 点空也要说话；2.5s 后自动收起，不挡天空。
    var pickNote by remember { mutableStateOf<String?>(null) }
    // 指向镜模型加载失败时如实显示，不把空场景当成「模型就在那」。
    var pointerError by remember { mutableStateOf<String?>(null) }
    // 打开 Stage 的结果必须回显：被系统策略拦截时不能表现为“点了没反应”。
    // （stageNote 的 remember 已上移到自动进入 effect 之前，这里只保留其它状态。）
    LaunchedEffect(pickNote) {
        if (pickNote != null) {
            delay(2_500)
            pickNote = null
        }
    }
    // 星表每分钟桶会重建 Star 实例；选中按名字/坐标重新解析，环与信息卡同源。
    val selectedNow = state.selectedStar?.let { sel -> stars.firstOrNull { sameStar(sel, it) } }
    val pickedInfo = selectedNow?.name?.let { BaseSky.namedInfo[it] }
    // 空间音频方向：有当前过境就按卫星此刻方位；否则用选中星；都没有就退回正前方。
    // 回放期间按秒刷新（只改非 Compose 的节点位置），不整窗重组。
    LaunchedEffect(
        selectedNow?.name,
        selectedNow?.altDeg,
        selectedNow?.azDeg,
        state.gatewaySnapshot.nextPassTrack,
        state.gatewaySnapshot.nextPassName,
        state.playing,
        nowUnix,
    ) {
        val track = state.gatewaySnapshot.nextPassTrack
        val passName = state.gatewaySnapshot.nextPassName
        while (true) {
            val sat = PassTrack.visiblePoint(track, System.currentTimeMillis() / 1000)
            when {
                sat != null -> state.spatialAudio.updateDirection(
                    sat.first,
                    sat.second,
                    passName.ifBlank { "过境卫星" } + "（此刻）",
                )
                selectedNow?.altDeg != null && selectedNow.azDeg != null -> state.spatialAudio.updateDirection(
                    selectedNow.azDeg,
                    selectedNow.altDeg,
                    "选中星 ${selectedNow.name ?: "未命名"}",
                )
                else -> state.spatialAudio.updateDirection(null, null, null)
            }
            if (!state.playing) break
            delay(1_000)
        }
    }

    BoxWithConstraints(modifier = modifier.fillMaxSize()) {
        var dockExpanded by remember { mutableStateOf(false) }
        fun degText(value: Double?): String =
            if (value == null || !value.isFinite()) "缺测" else "${value.toInt()}°"
        val density = LocalDensity.current
        val widthPx = constraints.maxWidth
        val heightPx = constraints.maxHeight
        // 拾取阈值按窗口短边约 3% 算，并夹在 18–40dp；不再用固定 32px。
        val pickRadiusPx = with(density) {
            (minOf(widthPx, heightPx) * 0.03f).coerceIn(18.dp.toPx(), 40.dp.toPx())
        }
        // 选中星在屏幕上的落点：视野内贴星，视野外贴边；不再把镜/卡钉在左右角。
        val starLocate = selectedNow?.let { star ->
            val alt = star.altDeg
            val az = star.azDeg
            if (alt == null || az == null || !alt.isFinite() || !az.isFinite()) {
                null
            } else {
                HorizonProjection.locate(alt, az, viewAz, viewAlt, viewFov)
            }
        }
        val starClampedPx = starLocate?.let { loc ->
            val nx = loc.x.coerceIn(-1.0, 1.0)
            val ny = loc.y.coerceIn(-1.0, 1.0)
            (((nx * 0.5 + 0.5) * widthPx).toFloat()) to
                (((0.5 - ny * 0.5) * heightPx).toFloat())
        }
        val scopeWidthDp = 200.dp
        val scopeHeightDp = 220.dp
        val cardWidthDp = 300.dp
        val cardHeightDp = 250.dp
        val edgeMarginDp = 12.dp
        val widthDp = with(density) { widthPx.toDp() }
        val heightDp = with(density) { heightPx.toDp() }
        val maxCardX = (widthDp - cardWidthDp - edgeMarginDp).coerceAtLeast(edgeMarginDp)
        // 给底部控制坞留出空间，避免信息卡压住「播放」。
        val maxCardY = (heightDp - cardHeightDp - 200.dp).coerceAtLeast(56.dp)
        val maxScopeX = (widthDp - scopeWidthDp - edgeMarginDp).coerceAtLeast(edgeMarginDp)
        val maxScopeY = (heightDp - scopeHeightDp - edgeMarginDp).coerceAtLeast(56.dp)
        val starDp = starClampedPx?.let { (x, y) ->
            with(density) { x.toDp() to y.toDp() }
        }
        val cardX = starDp?.let { (it.first + 18.dp).coerceIn(edgeMarginDp, maxCardX) }
            ?: edgeMarginDp
        val cardY = starDp?.let { (it.second + 18.dp).coerceIn(104.dp, maxCardY) }
            ?: 56.dp
        val scopeX = starDp?.let { (it.first - scopeWidthDp - 12.dp).coerceIn(edgeMarginDp, maxScopeX) }
            ?: maxScopeX
        val scopeY = starDp?.let { (it.second - scopeHeightDp - 12.dp).coerceIn(104.dp, maxScopeY) }
            ?: 56.dp
        val scopeVisible = starClampedPx != null
        val offscreenHint = when {
            selectedNow == null -> null
            starLocate == null -> "目标在当前朝向的身后：按「左环 / 右环」转向它"
            !starLocate.inView -> "目标在视野${starLocate.edgeHint}：望远镜/八木已贴边指向"
            else -> null
        }
        val cardGuardLeftPx = with(density) { cardX.toPx() }
        val cardGuardTopPx = with(density) { cardY.toPx() }
        val cardGuardRightPx = with(density) { (cardX + cardWidthDp).toPx() }
        val cardGuardBottomPx = with(density) { (cardY + cardHeightDp).toPx() }
        val scopeGuardLeftPx = with(density) { scopeX.toPx() }
        val scopeGuardTopPx = with(density) { scopeY.toPx() }
        val scopeGuardRightPx = with(density) { (scopeX + scopeWidthDp).toPx() }
        val scopeGuardBottomPx = with(density) { (scopeY + scopeHeightDp).toPx() }
        val dockGuardPx = with(density) { 256.dp.toPx() }
        SkyCanvas(
            stars = stars,
            totalStars = if (skyAllowed) bundle?.sky?.totalStars ?: 0 else 0,
            truncated = skyAllowed && bundle?.sky?.truncated == true,
            selected = selectedNow,
            modifier = Modifier.fillMaxSize(),
            // 点击与拖拽由 SkyCanvas 同一个手势识别器按 touch slop 区分，
            // 不再叠两个 pointerInput 全屏抢事件。
            onPan = { dx, dy ->
                viewAz = ((viewAz - dx * viewFov / widthPx) % 360 + 360) % 360
                viewAlt = (viewAlt + dy * viewFov / heightPx).coerceIn(-8.0, 89.0)
            },
            gestureAllowed = { x, y ->
                val inDock = y >= heightPx - dockGuardPx
                val inCard = selectedNow != null &&
                    x >= cardGuardLeftPx && x <= cardGuardRightPx &&
                    y >= cardGuardTopPx && y <= cardGuardBottomPx
                val inScope = scopeVisible &&
                    x >= scopeGuardLeftPx && x <= scopeGuardRightPx &&
                    y >= scopeGuardTopPx && y <= scopeGuardBottomPx
                !inDock && !inCard && !inScope
            },
            loaded = bundle != null,
            emptyHint = SkyFormat.emptyHint(bundle),
            dsos = skyContent.dsos,
            dsoSource = bundle?.sky?.dsoSource,
            dsoHonesty = bundle?.sky?.dsoHonesty,
            baseCount = if (baseReady) baseStars.size else 0,
            constellationLines = if (showBase) BaseSky.lines else emptyList(),
            starNames = BaseSky.namedZh,
            showLines = showLines,
            showLabels = showLabels,
            reveal = reveal.value,
            firstPerson = true,
            centerAz = viewAz,
            centerAlt = viewAlt,
            fov = viewFov,
            baseNote = if (showBase && !baseReady) {
                BaseSky.loadFailure?.let { "底图：星表加载失败（$it）；当前不显示底图星。" }
                    ?: "底图：星表解析中…（首帧不阻塞，稍后自动出现）"
            } else if (showBase) {
                "底图：HYG v4.1 真实星表 V≤6.5 · J2000 · 未含岁差/自行/折射 · " +
                    (if (bundle?.site?.latDeg != null) "包内站址" else "示例站址 0,0")
            } else {
                null
            },
            onTap = { x, y ->
                // 必须与 SkyCanvas 的同一套投影，否则会点 A 选 B。
                val dots = SkyRender.planFirstPerson(
                    stars = stars,
                    widthPx = widthPx,
                    heightPx = heightPx,
                    centerAzDeg = viewAz,
                    centerAltDeg = viewAlt,
                    fovDeg = viewFov,
                )
                val picked = Selection.pick(
                    dots = dots,
                    x = x,
                    y = y,
                    maxDistancePx = pickRadiusPx,
                )
                state.selectedStar = picked?.star
                pickNote = if (picked == null) {
                    "这里没有命名星：再对着星点试一次"
                } else {
                    null
                }
            },
        )

        // 常驻顶栏：投影时后排也能读到「用的是什么、连没连上」。
        Row(
            modifier = Modifier.align(Alignment.TopCenter)
                .fillMaxWidth()
                .background(Brush.verticalGradient(listOf(Color(0xD904070F), Color.Transparent)))
                .padding(start = 18.dp, end = 18.dp, top = 12.dp, bottom = 20.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(text = "天穹", style = UiType.Title, color = UiTokens.TextPrimary)
            Text(
                text = "星空工作台 · 离线也能看天",
                style = UiType.Caption,
                color = UiTokens.TextMuted,
            )
            Box(Modifier.weight(1f))
            StatusChip(
                text = if (state.gatewaySnapshot.paired) "实时链路已连接" else "离线 · 仅本地档案",
                tone = if (state.gatewaySnapshot.paired) UiTokens.Success else UiTokens.Honest,
            )
            StatusChip(
                text = if (state.sdrRuntime == null) "SDR 未启动" else "SDR 接收中",
                tone = if (state.sdrRuntime == null) UiTokens.TextSecondary else UiTokens.Status,
            )
        }

        /* 指星即答：镜与信息卡贴到选中星方向；视野外时贴边并给出转向提示。 */
        if (scopeVisible) {
            PointingScope(
                modelId = pointerModel,
                azDeg = selectedNow?.azDeg,
                altDeg = selectedNow?.altDeg,
                modifier = Modifier.align(Alignment.TopStart)
                    .offset(x = scopeX, y = scopeY)
                    .size(scopeWidthDp, scopeHeightDp),
                onError = { pointerError = it },
            )
        }
        if (selectedNow != null) {
            val sel = selectedNow
            val info = pickedInfo
            GlassPanel(
                modifier = Modifier.align(Alignment.TopStart)
                    .offset(x = cardX, y = cardY)
                    .width(cardWidthDp),
                radius = 22,
                padding = 16,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    StatusChip(text = "你指到的", tone = UiTokens.Selected)
                    Box(Modifier.weight(1f))
                    Text(
                        text = "方位 ${degText(sel.azDeg)} · 高度 ${degText(sel.altDeg)}",
                        style = UiType.Caption,
                        color = UiTokens.TextTertiary,
                    )
                }
                Text(
                    text = info?.zh ?: sel.name ?: "未命名星",
                    style = UiType.Title,
                    color = UiTokens.TextPrimary,
                )
                Text(
                    text = (sel.name ?: "") + " · " +
                        (BaseSky.starConstellation[sel.name]?.let { BaseSky.constellationZh[it] } ?: "星座未知"),
                    style = UiType.Caption,
                    color = UiTokens.Selected,
                )
                Hairline()
                Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                    MetricBlock(
                        value = String.format("%.2f", sel.mag ?: Double.NaN),
                        label = "视星等",
                        modifier = Modifier.weight(1f),
                    )
                    MetricBlock(
                        value = info?.ly?.let { String.format("%.1f", it) } ?: "缺测",
                        label = "光年",
                        modifier = Modifier.weight(1f),
                    )
                    MetricBlock(
                        value = info?.sp ?: "缺测",
                        label = "光谱",
                        modifier = Modifier.weight(1f),
                    )
                }
                Text(
                    text = info?.note ?: "该星在 HYG v4.1 中无专名注记；读数来自星表原值。",
                    style = UiType.Caption,
                    color = UiTokens.TextSecondary,
                )
                offscreenHint?.let { NoticeLine(text = it, tone = UiTokens.Honest) }
                pointerError?.let { NoticeLine(text = it, tone = UiTokens.Danger) }
                Text(
                    text = "选定即指向、接收、解调：桌面端把指向做成工具调用，望远镜与云台会自己转过去。",
                    style = UiType.Caption,
                    color = UiTokens.TextMuted,
                )
            }
        }

        // 1dp 的离屏 SpatialView：只用来给「听见」/包内回放挂一个真实的世界声源
        // 节点。没有这块场景时，音频会如实降级为 2D 并显示原因。
        SpatialView(modifier = Modifier.align(Alignment.TopStart).size(1.dp)) { content, _ ->
            state.spatialAudio.bind(content, "工作台")
        }

        pickNote?.let {
            Text(
                text = it,
                modifier = Modifier.align(Alignment.BottomCenter)
                    .padding(bottom = 264.dp)
                    .clip(RoundedCornerShape(12.dp))
                    .background(UiTokens.PanelSoft)
                    .padding(horizontal = 14.dp, vertical = 10.dp),
                style = UiType.Body,
                color = UiTokens.Honest,
            )
        }

        /* 控制坞：暗玻璃、可滚、常驻；天空才是主角。 */
        Column(
            modifier = Modifier.align(Alignment.BottomCenter)
                .padding(start = 16.dp, end = 16.dp, bottom = 16.dp)
                .widthIn(max = 900.dp).heightIn(max = 300.dp)
                .clip(RoundedCornerShape(24.dp))
                .background(Brush.verticalGradient(listOf(UiTokens.PanelTop, UiTokens.PanelBottom)))
                .verticalScroll(dockScroll)
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
            horizontalAlignment = Alignment.Start,
        ) {
            stageNote?.let {
                NoticeLine(text = it, tone = UiTokens.Danger)
            }
            // 演示时必须一眼读到的三件事：指向、连接、频谱。
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(20.dp),
                verticalAlignment = Alignment.Top,
            ) {
                StatusColumn(
                    label = "指向",
                    value = selectedNow?.let { pickedInfo?.zh ?: it.name } ?: "未选择",
                    detail = selectedNow?.let {
                        "方位 ${degText(it.azDeg)} · 高度 ${degText(it.altDeg)}"
                    } ?: "点一颗星，或进入沉浸抬头找",
                    tone = UiTokens.Selected,
                    modifier = Modifier.weight(1.15f),
                )
                StatusColumn(
                    label = "连接",
                    value = if (state.gatewaySnapshot.paired) "实时链路已连接" else "离线 · 仅本地档案",
                    detail = if (state.gatewaySnapshot.paired) {
                        "${state.gatewaySnapshot.host}:${state.gatewaySnapshot.portText}"
                    } else {
                        "本地缓存撑住演示，不依赖网络"
                    },
                    tone = if (state.gatewaySnapshot.paired) UiTokens.Success else UiTokens.Honest,
                    modifier = Modifier.weight(1f),
                )
                StatusColumn(
                    label = "频谱",
                    value = if (state.sdrRuntime == null) "SDR 未启动" else "SDR 接收中",
                    detail = SdrRuntimeFormat.line(state.sdrRuntime),
                    tone = if (state.sdrRuntime == null) UiTokens.TextSecondary else UiTokens.Status,
                    modifier = Modifier.weight(1.3f),
                )
            }
            Hairline()
            Text(
                text = buildString {
                    append(
                        if (bundle != null) {
                            "现在可用：回放档案（非实时）· 天球底图"
                        } else {
                            "现在可用：天球底图（观测包载入后才有任务/听见/回看）"
                        },
                    )
                    if (state.gatewaySnapshot.paired) {
                        append("；实时链路已连接，可去「射电」开始接收")
                    } else {
                        append("；实时链路与 SDR 未连接，暂不可用")
                    }
                    if (bundle != null && bundle.site.latDeg == null) {
                        append("；星空按示例站址 0,0 计算，不是你所在地")
                    }
                    append("。")
                },
                style = UiType.Caption,
                color = UiTokens.TextTertiary,
            )
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                // 固定 tag：已打开时只调回前台，不新建第二个任务窗口。
                Pill(text = "任务", onClick = {
                    navigator.openWindowContainer(TASK_SPEC.id, TASK_SPEC.tag, Bundle())
                })
                // 显式选择「透视叠加」或「纯 VR」，再按当前模式进入 Stage。
                Pill(
                    text = "模式：${immersiveMode.labelZh}",
                    on = immersiveMode == SkyDisplayMode.PASSTHROUGH,
                    onClick = {
                        immersiveMode = immersiveMode.toggled()
                        SkyModeStore.save(context, immersiveMode)
                    },
                )
                // 首屏可见的旗舰入口：不再折在坞的第 5 行。
                PrimaryAction(text = "进入${immersiveMode.labelZh}", onClick = {
                    immersiveScope.launch {
                        SkyModeStore.save(context, immersiveMode)
                        val style = if (immersiveMode == SkyDisplayMode.PASSTHROUGH) {
                            StageStyle.Mixed
                        } else {
                            StageStyle.Progressive
                        }
                        val result = try {
                            navigator.openStage("immersive-sky", style = style)
                        } catch (e: kotlinx.coroutines.CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            stageNote = FriendlyError.line(e.message ?: e.javaClass.simpleName, "没能进入沉浸") + "。" +
                                "现在可再点「进入${immersiveMode.labelZh}」重试；仍失败时先留在天球窗口。"
                            return@launch
                        }
                        stageNote = when (result) {
                            is OpenStageResult.Allowed -> null
                            is OpenStageResult.NotAllowed ->
                                "没能进入沉浸：系统当前不允许全屏空间。" +
                                    "现在可再点一次「进入${immersiveMode.labelZh}」，或继续用窗口里的天球。"
                            is OpenStageResult.Error ->
                                "没能进入沉浸：${result.code} ${result.reason}。" +
                                    "现在可再点一次重试；仍失败时继续用窗口里的天球。"
                            else -> "没能进入沉浸：系统没有给出原因。" +
                                "现在可再点一次「进入${immersiveMode.labelZh}」重试。"
                        }
                    }
                })
                Box(Modifier.weight(1f))
                ActionChip(
                    text = if (dockExpanded) "收起" else "更多",
                    on = dockExpanded,
                    onClick = { dockExpanded = !dockExpanded },
                )
            }
            // 三个伴随窗口的显式入口：不依赖「收起伴随窗」间接重开。
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(text = stringResource(R.string.btn_hear), onClick = {
                    navigator.openWindowContainer(SPECTRUM_SPEC.id, SPECTRUM_SPEC.tag, Bundle())
                })
                Pill(text = stringResource(R.string.btn_replay), onClick = {
                    navigator.openWindowContainer(ARCHIVE_SPEC.id, ARCHIVE_SPEC.tag, Bundle())
                })
                Pill(text = stringResource(R.string.btn_this_moment), onClick = {
                    navigator.openWindowContainer(STATION_SPEC.id, STATION_SPEC.tag, Bundle())
                })
            }
            if (dockExpanded) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                ActionChip(text = "选择观测包", onClick = { picker.launch(null) })
                ActionChip(text = "收起伴随窗", onClick = { resetWindowLayout(navigator) })
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(text = "连线", on = showLines, onClick = { showLines = !showLines })
                Pill(text = "星名", on = showLabels, onClick = { showLabels = !showLabels })
                Pill(text = "真实底图", on = showBase, onClick = { showBase = !showBase })
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(text = "网关", on = showGateway, onClick = { showGateway = !showGateway })
                Pill(text = "射电", on = showSdr, onClick = { showSdr = !showSdr })
                Pill(text = "地形", on = showTerrain, onClick = { showTerrain = !showTerrain })
                Pill(text = "模型", on = showHardwareModels, onClick = { showHardwareModels = !showHardwareModels })
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(text = "张开双臂", onClick = { revealTrigger++ })
                Pill(text = "抬头", onClick = { viewAlt = (viewAlt + 10).coerceIn(-8.0, 89.0) })
                Pill(text = "低头", onClick = { viewAlt = (viewAlt - 10).coerceIn(-8.0, 89.0) })
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(text = "左环", onClick = { viewAz = ((viewAz - 15) % 360 + 360) % 360 })
                Pill(text = "右环", onClick = { viewAz = (viewAz + 15) % 360 })
                Pill(text = "视野", onClick = {
                    viewFov = when { viewFov >= 110 -> 30.0; viewFov >= 60 -> 110.0; else -> 60.0 }
                })
                Pill(text = if (pointerModel == "astronomical-telescope") "镜·望远镜" else "镜·八木",
                    on = true, onClick = {
                    pointerModel = if (pointerModel == "astronomical-telescope") "yagi-antenna" else "astronomical-telescope"
                })
            }
            Text(
                text = bundle?.let {
                    "观测包 ${it.observationId} · 星表 ${it.sky.stars.size} 颗 · 事件 ${it.timeline.size} 条"
                } ?: "底图·真实星表（未载入观测包）",
                style = UiType.Body,
                color = UiTokens.TextTertiary,
            )
            // 数据来源必须显式：评审没有我们的硬件时，默认看到的是档案回放。
            if (state.taskSourceLabel.isNotBlank()) {
                Text(
                    text = "任务数据：${state.taskSourceLabel}",
                    style = UiType.Body,
                    color = UiTokens.Honest,
                )
            }
            state.error?.let {
                Text(text = it, style = UiType.Body, color = PicoTheme.colorScheme.error)
            }
            if (showGateway) {
                GatewayPanel(controller = state.gateway, onChanged = { state.gatewaySnapshot = it })
            }
            if (showSdr) {
                SdrPanel(
                    gateway = state.gateway,
                    presetMhz = state.sdrPresetMhz,
                    presetMode = state.sdrPresetMode,
                    onPresetConsumed = {
                        state.sdrPresetMhz = null
                        state.sdrPresetMode = null
                    },
                    passName = state.gatewaySnapshot.nextPassName,
                    passTrack = state.gatewaySnapshot.nextPassTrack,
                    passDownlinkHz = state.gatewaySnapshot.nextPassDownlinkHz,
                    onStatus = { state.sdrRuntime = it },
                    onSpectrum = { state.sdrSpectrum = it },
                    audioAnchor = state.spatialAudio,
                )
            }
            if (showTerrain) {
                Text(
                    text = "地形三维预览（示意地景，不参与天文计算）",
                    style = UiType.Body,
                    color = UiTokens.TextSecondary,
                )
                TerrainPreview()
            }
            if (showHardwareModels) {
                Text(
                    text = "硬件模型演示画廊（六件旧 + 首批工作台件 + Tripo 生成件）",
                    style = UiType.Body,
                    color = UiTokens.TextSecondary,
                )
                HardwareModelGallery(
                    models = HardwareModelCatalog.models +
                        EquipmentWorkbenchCatalog.models +
                        TripoHardwareCatalog.models,
                    title = "硬件模型演示画廊",
                )
            }
            // 按钮变灰也要说明「没做成什么」和「现在能做什么」。
            val audioDisabledReason = when {
                state.audioStopUnknown -> null
                audio != null && audioUri != null -> null
                bundle == null -> "播放不可用：还没有加载观测包。" +
                    "现在可点「更多」→「选择观测包」加载包含 bundle.json 的整个目录。"
                audio == null -> "播放不可用：这个观测包没有录音条目。" +
                    "现在可换一个带录音的包，或先用「听见」看频谱。"
                else -> "播放不可用：包内录音路径无效。" +
                    "现在可重新选择观测包，并确认 audio/ 下的文件存在。"
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Button(
                    onClick = {
                        if (state.audioStopUnknown) {
                            stopAudio(state)
                            return@Button
                        }
                        if (audio == null) return@Button
                        val uri = audioUri ?: return@Button
                        if (state.playing) {
                            stopAudio(state)
                        } else if (!state.player.canStart) {
                            state.audioStopUnknown = true
                            state.audioError = state.player.lastError
                                ?: "停止结果未知：请重试停止后再播放"
                        } else if (state.player.play(context, uri) { error ->
                            audioPlaybackEnded(state, error)
                        }) {
                            state.playing = true
                            state.audioStopUnknown = false
                            state.audioError = null
                            state.audioModeNote = state.player.modeNote
                        } else {
                            audioPlaybackEnded(state, state.player.lastError)
                        }
                    },
                    enabled = state.audioStopUnknown || (audio != null && audioUri != null),
                    modifier = Modifier.semantics {
                        stateDescription = when {
                            state.audioStopUnknown -> "停止结果未知，请重试停止"
                            state.playing -> "正在播放"
                            else -> "未播放"
                        }
                    },
                ) {
                    Text(
                        text = if (state.audioStopUnknown) {
                            "重试停止"
                        } else {
                            AudioFormat.buttonText(audio, state.playing)
                        },
                        style = UiType.Body,
                    )
                }
            }
            audioDisabledReason?.let {
                Text(
                    text = it,
                    style = UiType.Body,
                    color = UiTokens.Honest,
                )
            }
            state.audioModeNote?.let {
                Text(text = "声音来源：$it", style = UiType.Body, color = UiTokens.StatusSoft)
            }
            state.audioError?.let {
                Text(text = it, style = UiType.Body, color = PicoTheme.colorScheme.error)
                Text(
                    text = if (state.audioStopUnknown) {
                        "现在可点「重试停止」；若仍失败，重新选择观测包后再播放。"
                    } else {
                        "现在可点「播放」重试；若反复失败，重新选择观测包。"
                    },
                    style = UiType.Body,
                    color = UiTokens.Honest,
                )
            }
            Text(
                text = selectionText(selectedNow),
                style = UiType.Body,
                color = UiTokens.Selected,
            )
            }
        }
    }
}

private enum class WorkbenchTab(val label: String) {
    OBSERVE("观测"),
    TASK("任务"),
    RADIO("射电"),
    ARCHIVE("档案"),
    SYSTEM("系统"),
}

/**
 * Stage 旁边的轻量控制台：五个顶层目的地，不再把整张 2D 星图和所有
 * 调试开关同时铺开。SDR / 网关 / 档案仍复用原有面板与进程级会话。
 */
@Composable
private fun WorkbenchWindow(
    state: ObservationState,
    onOpenSpectrum: () -> Unit,
    onOpenArchive: () -> Unit,
    onOpenStation: () -> Unit,
    onOpenTask: () -> Unit,
    onClose: () -> Unit,
    onResetLayout: () -> Unit,
    modifier: Modifier = Modifier,
) {
    // QA：`am start --es tab radio|task|archive|system` 直接落到某一页。
    // 工作台的窗口内容点不进去（adb tap 到不了空间窗口），没有这个入口
    // 就等于四页里有三页从没被真眼看过。
    val initialTab = remember {
        when (AppHost.workbenchTabExtra) {
            "task" -> WorkbenchTab.TASK
            "radio" -> WorkbenchTab.RADIO
            "archive" -> WorkbenchTab.ARCHIVE
            "system" -> WorkbenchTab.SYSTEM
            else -> WorkbenchTab.OBSERVE
        }
    }
    var tab by remember { mutableStateOf(initialTab) }
    Column(
        modifier = modifier
            .fillMaxSize()
            .clip(RoundedCornerShape(20.dp))
            .background(UiTokens.Panel)
            .padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column {
                Text("天穹", style = UiType.Title, color = UiTokens.TextPrimary)
                Text(
                    "观测工作台",
                    style = UiType.Caption,
                    color = UiTokens.TextMuted,
                )
            }
            Spacer(Modifier.weight(1f))
            StatusChip(
                text = if (state.gatewaySnapshot.paired) "实时链路已连接" else "离线 · 仅本地档案",
                tone = if (state.gatewaySnapshot.paired) UiTokens.Success else UiTokens.TextTertiary,
            )
            ActionChip(text = "收起", onClick = onClose)
        }
        Hairline()
        Box(
            Modifier
                .weight(1f)
                .fillMaxWidth(),
        ) {
            when (tab) {
                WorkbenchTab.OBSERVE -> WorkbenchObservePage(
                    state = state,
                    onOpenSpectrum = onOpenSpectrum,
                    onOpenStation = onOpenStation,
                    onOpenTask = onOpenTask,
                    onStartPointing = onClose,
                    onOpenRadio = { tab = WorkbenchTab.RADIO },
                )
                WorkbenchTab.TASK -> TaskWindow(
                    state = state,
                    modifier = Modifier.fillMaxSize(),
                )
                WorkbenchTab.RADIO -> WorkbenchRadioPage(state, onOpenSpectrum)
                WorkbenchTab.ARCHIVE -> WorkbenchArchivePage(
                    state = state,
                    onOpenArchive = onOpenArchive,
                )
                WorkbenchTab.SYSTEM -> WorkbenchSystemPage(state, onResetLayout)
            }
        }
        WorkbenchTabBar(selected = tab, onSelect = { tab = it })
    }
}

/**
 * PICO Tab Bar 的紧凑文字版：只负责切换页面，不承担动作按钮。
 *
 * 几何按官方 Figma（71381_12893）：外框 32dp 圆角、8dp 内边距、项 24dp 圆角、
 * 最小宽 84dp、高 48dp、16sp 标签。官方是**居中一组紧凑药丸**，
 * 不是把五个项拉满整条窗口——之前 weight(1f) 把标签拉得很散。
 * 配色换成夜航语义：容器是深空玻璃，选中用黄铜色轨道，不再用纯灰块。
 */
@Composable
private fun WorkbenchTabBar(selected: WorkbenchTab, onSelect: (WorkbenchTab) -> Unit) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.Center,
    ) {
        Row(
            modifier = Modifier
                .clip(RoundedCornerShape(32.dp))
                // 官方 Tab Bar 的容器是一块有实体感的底，而不是和窗口同色的透明条；
                // 深色版把底抬到 Horizon，选中项用实心黄铜 + 深色标签，保证对比度。
                .background(Color(0xF2101822))
                .padding(8.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            for (item in WorkbenchTab.entries) {
                val active = item == selected
                Box(
                    modifier = Modifier
                        .widthIn(min = 84.dp)
                        .height(48.dp)
                        .clip(RoundedCornerShape(24.dp))
                        .background(if (active) UiTokens.Selected else Color.Transparent)
                        .clickable(
                            role = Role.Tab,
                            onClickLabel = item.label,
                            onClick = { onSelect(item) },
                        )
                        .semantics {
                            stateDescription = if (active) "已选中" else "未选中"
                            contentDescription = item.label
                        }
                        .padding(horizontal = 16.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        text = item.label,
                        fontSize = 16.sp,
                        lineHeight = 20.sp,
                        letterSpacing = 0.32.sp,
                        fontWeight = if (active) FontWeight.Bold else FontWeight.Medium,
                        // 实心底上用深色字，和官方组件的「填充药丸 + 反白标签」一致。
                        color = if (active) UiTokens.Void else UiTokens.TextSecondary,
                        maxLines = 1,
                    )
                }
            }
        }
    }
}

/**
 * 首启欢迎卡：三件事实 + 两个动作 + 可关闭；只读一次，读完落 WelcomeMemory。
 */
@Composable
private fun WelcomeCard(
    onStartPointing: () -> Unit,
    onPairDesktop: () -> Unit,
) {
    GlassPanel(modifier = Modifier.fillMaxWidth(), padding = 16) {
        Text(
            text = stringResource(R.string.welcome_title),
            style = UiType.Value,
            color = UiTokens.TextPrimary,
        )
        Text(
            text = stringResource(R.string.welcome_fact_sky),
            style = UiType.Caption,
            color = UiTokens.TextSecondary,
        )
        Text(
            text = stringResource(R.string.welcome_fact_radio),
            style = UiType.Caption,
            color = UiTokens.TextSecondary,
        )
        Text(
            text = stringResource(R.string.welcome_fact_gesture),
            style = UiType.Caption,
            color = UiTokens.TextSecondary,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            PrimaryAction(text = stringResource(R.string.welcome_start_pointing), onClick = {
                WelcomeMemory.markWelcomeSeen()
                onStartPointing()
            })
            ActionChip(text = stringResource(R.string.welcome_pair_desktop), onClick = {
                WelcomeMemory.markWelcomeSeen()
                onPairDesktop()
            })
            ActionChip(text = stringResource(R.string.welcome_dismiss), onClick = {
                WelcomeMemory.markWelcomeSeen()
            })
        }
    }
}

@Composable
private fun WorkbenchObservePage(
    state: ObservationState,
    onOpenSpectrum: () -> Unit,
    onOpenStation: () -> Unit,
    onOpenTask: () -> Unit,
    onStartPointing: () -> Unit,
    onOpenRadio: () -> Unit,
) {
    val selected = state.selectedStar
    val info = selected?.name?.let { BaseSky.namedInfo[it] }
    val upcoming = state.gatewaySnapshot.passChoices.take(3)
    // 首启欢迎：未读过 && 非演示中 && 用户主动打开工作台，三者同时成立才显示（X3）。
    val showWelcome = WelcomePolicy.shouldShowWelcome(
        seen = WelcomeMemory.welcomeSeen,
        demoRunning = SessionFlags.demoRunning,
        workbenchOpenedByUser = true,
    )
    // 行状态（进行中/已结束）按本机墙钟判：列表里显示的就是本机时刻。
    // 单独起 30 s 心跳，过 AOS/LOS 后不必等别的状态变化才改字。
    var wallNowUnix by remember { mutableStateOf(System.currentTimeMillis() / 1000) }
    LaunchedEffect(Unit) {
        while (true) {
            wallNowUnix = System.currentTimeMillis() / 1000
            delay(30_000L)
        }
    }
    // 点「对准」后就在原地给回执：天球在另一个窗口，背后的 passNote 看不到。
    var aimNote by remember { mutableStateOf<String?>(null) }
    // 过境列表变了（刷新/换下一条）就把上一条的回执收掉，避免张冠李戴。
    LaunchedEffect(
        upcoming.size,
        upcoming.firstOrNull()?.name,
        upcoming.firstOrNull()?.riseUnix,
    ) { aimNote = null }
    // 窗口是 960×560：单列内容只占左边四成，右边整块空着，看起来像没做完。
    // 改成左「当前目标」右「今晚」两栏，窗口宽度才被用起来；两栏各自可滚，
    // 第三条过境也不会被静默裁掉。
    Row(
        modifier = Modifier.fillMaxSize(),
        horizontalArrangement = Arrangement.spacedBy(20.dp),
    ) {
        Column(
            modifier = Modifier
                .weight(1.15f)
                .fillMaxHeight()
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            if (showWelcome) {
                WelcomeCard(onStartPointing = onStartPointing, onPairDesktop = onOpenRadio)
            }
            Text(
                text = info?.zh ?: selected?.name ?: "尚未选择目标",
                style = UiType.Display,
                color = UiTokens.TextPrimary,
            )
            Text(
                text = if (selected == null) {
                    "回到星空，用视线或手指点一颗星。"
                } else {
                    selectionText(selected)
                },
                style = UiType.Body,
                color = UiTokens.TextSecondary,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                StatusChip(
                    text = if (state.sdrRuntime == null) {
                        "SDR 未连接"
                    } else {
                        SdrRuntimeFormat.line(state.sdrRuntime)
                    },
                    tone = if (state.sdrRuntime == null) {
                        UiTokens.TextTertiary
                    } else {
                        UiTokens.Status
                    },
                )
                StatusChip(
                    text = if (state.playing) "档案声音播放中" else "档案声音未播放",
                    tone = if (state.playing) UiTokens.Status else UiTokens.TextMuted,
                )
            }
            Hairline()
            Text("接下来", style = UiType.Value, color = UiTokens.TextPrimary)
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                PrimaryAction(text = "频谱与接收", onClick = onOpenSpectrum)
                ActionChip(text = "观测任务", onClick = onOpenTask)
                ActionChip(text = "站址与链路", onClick = onOpenStation)
            }
            state.error?.let { NoticeLine(it, UiTokens.Danger) }
        }
        Box(
            Modifier
                .width(1.dp)
                .fillMaxHeight()
                .background(UiTokens.Hairline),
        )
        Column(
            modifier = Modifier
                .weight(0.85f)
                .fillMaxHeight()
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text("今晚", style = UiType.Value, color = UiTokens.TextPrimary)
            if (upcoming.isEmpty()) {
                // 空列表有三种真相：没取过 / 窗口内 0 条 / 取到但都不可追。
                // 统一写成「还没数据」等于把后两种说成没配对——旧列表里点过
                // 「刷新过境」的人会以为网关坏了。
                val gw = state.gatewaySnapshot
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = PassActions.emptyListNote(
                            gw.passesStale,
                            gw.passesReturned,
                            gw.passesCount,
                            gw.tleAgeHours,
                            gw.passesHours,
                        ),
                        style = UiType.Caption,
                        color = UiTokens.TextTertiary,
                        modifier = Modifier.weight(1f),
                    )
                    if (gw.passesStale) {
                        ActionChip(
                            text = "重试刷新",
                            onClick = { state.gateway.refreshPasses() },
                        )
                    }
                }
            } else {
                // 刷新失败仍留着旧列表时，这一行必须改口：旧过境不是「最新 TLE」。
                // 陈旧不能是死胡同：就地给「重试刷新」，不把用户赶回网关页找按钮。
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        text = PassActions.listCaption(
                            state.gatewaySnapshot.passesStale,
                            state.gatewaySnapshot.tleAgeHours,
                            state.gatewaySnapshot.passesHours,
                            state.gatewaySnapshot.passesMinAltDeg,
                            shown = upcoming.size,
                            total = state.gatewaySnapshot.passChoices.size,
                        ),
                        style = UiType.Caption,
                        color = UiTokens.TextSecondary,
                        modifier = Modifier.weight(1f),
                    )
                    if (state.gatewaySnapshot.passesStale) {
                        ActionChip(
                            text = "重试刷新",
                            onClick = { state.gateway.refreshPasses() },
                        )
                    }
                }
                val clockFmt = DateTimeFormatter.ofPattern("HH:mm")
                    .withZone(java.time.ZoneId.systemDefault())
                for ((row, pass) in upcoming.withIndex()) {
                    // 「当前」= 面板多普勒/HUD「下一条过境」此刻读的那一条；
                    // 点别的行「收听」或 HUD「换过境」都会把这枚标记挪过去。
                    val selected = row == state.gatewaySnapshot.passChoiceIndex
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        Text(
                            text = clockFmt.format(Instant.ofEpochSecond(pass.riseUnix)),
                            style = UiType.Caption,
                            color = UiTokens.TextSecondary,
                            modifier = Modifier.width(46.dp),
                        )
                        if (selected) {
                            Text(
                                text = "当前",
                                style = UiType.Caption,
                                color = UiTokens.Selected,
                                modifier = Modifier.semantics {
                                    contentDescription = "当前选中的过境"
                                },
                            )
                        }
                        Text(
                            text = pass.name,
                            style = UiType.Body.copy(lineHeight = 20.sp),
                            color = if (selected) UiTokens.Selected else UiTokens.TextPrimary,
                            maxLines = 1,
                            modifier = Modifier.weight(1f),
                        )
                        Text(
                            text = "最高 ${Math.round(pass.maxAltDeg)}°",
                            style = UiType.Caption,
                            color = UiTokens.TextMuted,
                        )
                        // 这一行此刻的真实状态：正在过境/已结束就写在行上，
                        // 已结束的行不再给「对准/收听」——那扇门已经关上了，
                        // 留着一个点了也没用的按钮就是假入口。
                        val nowWallUnix = wallNowUnix
                        val rowState = PassActions.rowState(pass, nowWallUnix)
                        if (rowState == PassActions.RowState.AFTER) {
                            Text(
                                text = "已结束",
                                style = UiType.Caption,
                                color = UiTokens.TextMuted,
                            )
                        } else {
                            PassActions.rowNote(pass, nowWallUnix)?.let {
                                Text(
                                    text = it,
                                    style = UiType.Caption,
                                    color = UiTokens.TextMuted,
                                )
                            }
                            // 「看得到就要做得到」：三条过境各给对准/收听两个入口。
                            // 对准只落一次瞄准（是否跟住由沉浸界面「跟随过境」决定）；
                            // 收听只预填频点与链路，开收仍要人在射电页确认。
                            ActionChip(text = "对准", onClick = {
                                // 只把过境递过去：方位要由沉浸界面用同一台（可能被
                                // 模拟的）时钟算，见 ObservationState.pendingAimPass。
                                state.pendingAimPass = pass
                                aimNote = "已请求对准 ${pass.name}；回到星空看环标。" +
                                    "已过境的不会改瞄准。"
                            })
                            val mhz = PassActions.presetMhz(pass)
                            if (mhz != null) {
                                ActionChip(text = "收听", onClick = {
                                    // 只预填频点不够：面板里的「下一条过境」轨迹/
                                    // 多普勒还停在上一条选中项，会变成「用第 2 条的
                                    // 频率跟第 1 条的轨迹」。先把选中过境切到这一条。
                                    val switched = state.gateway.selectPass(pass)
                                    state.sdrPresetMhz = mhz
                                    state.sdrPresetMode = PassActions.presetMode(pass)
                                    val contextNote = if (switched) {
                                        "面板的过境上下文也切到这条（多普勒跟这条轨迹）；"
                                    } else {
                                        "但列表刚刷新、这条已不在列表里，" +
                                            "多普勒仍按当前选中过境；"
                                    }
                                    aimNote = "已把 ${pass.name} 的下行 " +
                                        String.format(java.util.Locale.US, "%.4f", mhz) +
                                        " MHz 预填到射电页；" + contextNote +
                                        "开收仍要你点一下。"
                                    onOpenRadio()
                                })
                            } else {
                                // 多条公开下行时网关不替我们挑一条：入口不出现，
                                // 但要在同一行说明原因并把候选列出来，不让人读成
                                // 「这颗星收不了」。
                                PassActions.downlinkUnpickedDetail(pass)?.let { note ->
                                    Text(
                                        text = note,
                                        style = UiType.Caption,
                                        color = UiTokens.TextMuted,
                                    )
                                }
                                // 「未替你选」≠「没得选」：把能调的那几条摆出来。
                                // 头显独立使用时没有桌面可选，不给入口就是死路。
                                val choices = PassActions.downlinkChoices(pass)
                                if (choices.isNotEmpty()) {
                                    Column(
                                        verticalArrangement = Arrangement.spacedBy(6.dp),
                                    ) {
                                        choices.forEach { option ->
                                            val label = PassActions.downlinkChoiceLabel(option)
                                            val optionMhz = PassActions.downlinkMhz(option)
                                            ActionChip(text = "收听 $label", onClick = {
                                                // 候选已按「频点可换算」筛过，这里再判一次
                                                // 只是让空值无处可去。
                                                if (optionMhz != null) {
                                                    val switched = state.gateway.selectPass(pass)
                                                    state.sdrPresetMhz = optionMhz
                                                    state.sdrPresetMode = option.mode.trim()
                                                        .takeIf { it.isNotEmpty() }
                                                    // 记下「这条链路属于哪条过境」：HUD 的
                                                    // 「多普勒 ±」要按同一个基准算，否则用户
                                                    // 挑了链路、HUD 仍一片空白。
                                                    state.pickedLinkHz = optionMhz * 1e6
                                                    state.pickedLinkPassName = pass.name
                                                    val contextNote = if (switched) {
                                                        "面板的过境上下文也切到这条（多普勒跟这条轨迹）；"
                                                    } else {
                                                        "但列表刚刷新、这条已不在列表里，" +
                                                            "多普勒仍按当前选中过境；"
                                                    }
                                                    aimNote = "已按你选的链路把 ${pass.name} " +
                                                        "下行 $label MHz 预填到射电页；" +
                                                        contextNote + "开收仍要你点一下。"
                                                    onOpenRadio()
                                                }
                                            })
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
                aimNote?.let { NoticeLine(it, UiTokens.TextSecondary) }
            }
        }
    }
}

@Composable
private fun WorkbenchRadioPage(state: ObservationState, onOpenSpectrum: () -> Unit) {
    Column(
        modifier = Modifier.fillMaxSize(),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("射电接收", style = UiType.Value, color = UiTokens.TextPrimary)
            Spacer(Modifier.weight(1f))
            ActionChip(text = "打开沉浸频谱", onClick = onOpenSpectrum)
        }
        Column(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .verticalScroll(rememberScrollState()),
        ) {
            SdrPanel(
                gateway = state.gateway,
                presetMhz = state.sdrPresetMhz,
                // 链路模式也要带过来：只预填频点会让面板按上一次/默认解调开听。
                presetMode = state.sdrPresetMode,
                onPresetConsumed = {
                    state.sdrPresetMhz = null
                    state.sdrPresetMode = null
                },
                passName = state.gatewaySnapshot.nextPassName,
                passTrack = state.gatewaySnapshot.nextPassTrack,
                passDownlinkHz = state.gatewaySnapshot.nextPassDownlinkHz,
                onStatus = { state.sdrRuntime = it },
                onSpectrum = { state.sdrSpectrum = it },
                audioAnchor = state.spatialAudio,
            )
        }
    }
}

@Composable
private fun WorkbenchArchivePage(state: ObservationState, onOpenArchive: () -> Unit) {
    val context = LocalContext.current
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        stopAudio(state)
        state.treeUri = null
        state.audioUri = null
        state.bundle = null
        state.store.clear()
        state.requestedAtS = null
        state.jumpNote = null
        state.selectedStar = null
        val text = BundleDocuments.readText(context, uri, "bundle.json")
        if (text != null && state.store.load(text)) {
            val loaded = state.store.bundle
            val loadedAudio = AudioFormat.first(loaded?.audio ?: emptyList())
            state.audioUri = loadedAudio?.let {
                BundleDocuments.resolve(context, uri, it.path)
            }
            state.treeUri = uri
            state.bundle = loaded
            state.taskSourceLabel = "用户档案 ${loaded?.observationId ?: "未知"} · SAF 目录（非实时回放）"
            state.error = null
        } else {
            state.bundle = null
            state.error = if (text == null) {
                "目录里找不到可读的 bundle.json。请选择包含该文件的完整观测包目录。"
            } else {
                "观测包读取失败：${state.store.lastError ?: "未知错误"}"
            }
        }
    }
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            PrimaryAction(text = "选择观测包", onClick = { picker.launch(null) })
            ActionChip(text = "打开事件回看", onClick = onOpenArchive)
        }
        Text(
            text = state.taskSourceLabel.ifBlank {
                if (state.bundle == null) "尚未载入观测包；真实星表仍可使用。"
                else "当前为本地档案回放，不是实时 SDR。"
            },
            style = UiType.Body,
            color = UiTokens.TextSecondary,
        )
        state.error?.let { NoticeLine(it, UiTokens.Danger) }
        Text(
            text = "实时链路与档案数据分开标注；没有硬件时不会把合成频谱写成实时接收。",
            style = UiType.Caption,
            color = UiTokens.TextMuted,
        )
        Hairline()
        Text("观测包里有什么", style = UiType.Value, color = UiTokens.TextPrimary)
        for (line in listOf(
            "bundle.json：站址、时间轴、音频与事件索引",
            "频谱帧：按时间回放，不写成实时接收",
            "录音：可选片段，与频谱分开标注",
            "事件：档案回看的起跳点",
        )) {
            Text(
                text = "· $line",
                style = UiType.Caption,
                color = UiTokens.TextMuted,
            )
        }
    }
}

@Composable
private fun WorkbenchSystemPage(state: ObservationState, onResetLayout: () -> Unit) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            ActionChip(
                text = if (state.showEquipment) "隐藏教学设备" else "显示教学设备",
                on = state.showEquipment,
                onClick = { state.showEquipment = !state.showEquipment },
            )
            ActionChip(text = "收起伴随窗", onClick = onResetLayout)
        }
        Hairline()
        LocalDeviceCard()
        Hairline()
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            for (id in listOf("spectrum", "archive", "station", "task")) {
                val name = when (id) {
                    "spectrum" -> "频谱"
                    "archive" -> "档案"
                    "station" -> "站址"
                    else -> "任务"
                }
                ActionChip(
                    text = "$name：${LayoutMemory.sideLabel(id)}",
                    on = LayoutMemory.sideFor(id) != null,
                    onClick = { LayoutMemory.cycleSide(id) },
                )
            }
            ActionChip(text = "恢复默认方位", onClick = { LayoutMemory.resetToDefaults() })
        }
        GatewayPanel(
            controller = state.gateway,
            onChanged = { state.gatewaySnapshot = it },
        )
    }
}

/**
 * 暗玻璃坞里的胶囊按钮：选中借玫瑰，平时是白 7% 的暗玻璃。
 * 命中高度 52dp；按下有可见底色；语义角色是 Button。
 */
@Composable
private fun Pill(text: String, on: Boolean = false, onClick: () -> Unit) {
    val interaction = remember { MutableInteractionSource() }
    val pressed by interaction.collectIsPressedAsState()
    val background = when {
        pressed -> UiTokens.SelectedPressed
        on -> UiTokens.SelectedTrack
        else -> Color(0x12FFFFFF)
    }
    Box(
        modifier = Modifier
            .defaultMinSize(minWidth = 56.dp, minHeight = 52.dp)
            .clip(RoundedCornerShape(999.dp))
            .background(background)
            .clickable(
                interactionSource = interaction,
                indication = null,
                role = Role.Button,
                onClick = onClick,
            )
            .padding(horizontal = 16.dp, vertical = 10.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = text,
            style = UiType.Body,
            color = if (on) UiTokens.Selected else UiTokens.TextPrimary,
        )
    }
}

/** 子窗口「听见」：只读回放共享 bundle 的频谱帧，进度与录制时刻分两处显示。 */
@Composable
private fun SpectrumWindow(state: ObservationState, modifier: Modifier = Modifier) {
    if (state.sdrOnly) {
        val navigator = LocalSpatialNavigator.current
        Column(
            modifier = modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .clip(RoundedCornerShape(20.dp))
                .background(UiTokens.Panel)
                .padding(24.dp),
        ) {
            SdrPanel(
                gateway = state.gateway,
                presetMhz = state.sdrPresetMhz,
                // 链路模式也要带过来：只预填频点会让面板按上一次/默认解调开听。
                presetMode = state.sdrPresetMode,
                onPresetConsumed = {
                    state.sdrPresetMhz = null
                    state.sdrPresetMode = null
                },
                passName = state.gatewaySnapshot.nextPassName,
                passTrack = state.gatewaySnapshot.nextPassTrack,
                passDownlinkHz = state.gatewaySnapshot.nextPassDownlinkHz,
                onStatus = { state.sdrRuntime = it },
                onSpectrum = { state.sdrSpectrum = it },
                audioAnchor = state.spatialAudio,
                compact = true,
                onExitCompact = {
                    state.sdrOnly = false
                    navigator.closeWindowContainer(SPECTRUM_SPEC.id, SPECTRUM_SPEC.tag)
                },
                onOpenFullControls = {
                    state.sdrOnly = false
                    navigator.openWindowContainer(
                        WindowLayout.WORKBENCH_SPEC.id,
                        WindowLayout.WORKBENCH_SPEC.tag,
                        Bundle().apply { putString("tab", "radio") },
                    )
                    navigator.closeWindowContainer(SPECTRUM_SPEC.id, SPECTRUM_SPEC.tag)
                },
            )
        }
        return
    }
    val bundle = state.bundle
    // 加载新包会得到新实例：借此把进度复位到 0 并暂停。
    val loadKey = System.identityHashCode(bundle)
    var elapsed by remember(loadKey) { mutableStateOf(0.0) }
    var playing by remember(loadKey) { mutableStateOf(false) }

    val spectrum = bundle?.spectrum
    val duration = spectrum?.let { SpectrumFormat.durationS(it) }
    val info = bundle?.let { SpectrumFormat.info(it, elapsed) }
    val playable = duration != null && duration > 0.0 && (spectrum?.frames?.size ?: 0) >= 2
    // 工作台有实时会话时，小窗优先显示实时频谱；停止后自动回到录制回放。
    val liveStatus = state.sdrRuntime
    val hasLive = liveStatus != null || state.sdrSpectrum.isNotEmpty()

    LaunchedEffect(playing, loadKey) {
        if (!playing) return@LaunchedEffect
        val total = duration ?: return@LaunchedEffect
        while (elapsed < total) {
            delay(100)
            elapsed = SpectrumFormat.advance(elapsed, 0.1, total)
        }
        playing = false
    }
    // 「回看」请求跳转：暂停播放、钳到可回放范围；消费后清空请求。
    LaunchedEffect(state.requestedAtS) {
        val requested = state.requestedAtS ?: return@LaunchedEffect
        val total = duration
        if (total == null) {
            state.requestedAtS = null
            return@LaunchedEffect
        }
        playing = false
        elapsed = SpectrumFormat.seek(requested, total)
        state.requestedAtS = null
    }
    DisposableEffect(Unit) {
        onDispose { playing = false }
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .clip(RoundedCornerShape(20.dp))
            .background(UiTokens.Panel)
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            text = "听见",
            style = UiType.Value,
            color = UiTokens.TextPrimary,
        )
        if (hasLive) {
            Text(
                text = liveStatus?.let { SdrRuntimeFormat.line(it) } ?: "实时频谱已连接",
                style = UiType.Body,
                color = UiTokens.TextSecondary,
            )
            LiveSpectrumCanvas(
                spectrum = state.sdrSpectrum,
                modifier = Modifier.fillMaxWidth().weight(1f),
            )
            Text(
                text = "来自工作台正在运行的 SDR 会话；停止接收后回到录制回放。",
                style = UiType.Caption,
                color = UiTokens.TextMuted,
            )
        } else {
        if (info != null) {
            Text(
                text = "${info.recordedAt} · 中心 ${info.centerFreq} · 采样 ${info.sampleRate} · ${info.source}",
                style = UiType.Body,
                color = UiTokens.TextTertiary,
            )
            Text(
                text = info.event,
                style = UiType.Body,
                color = UiTokens.TextMuted,
            )
        }
        SpectrumCanvas(
            frames = spectrum?.frames ?: emptyList(),
            elapsedS = elapsed,
            progress = info?.progress,
            tooShort = info?.tooShort ?: false,
            loaded = bundle != null,
            emptyHint = SpectrumFormat.emptyHint(bundle),
            modifier = Modifier.fillMaxWidth().weight(1f),
        )
        Button(
            onClick = {
                if (!playable) return@Button
                if (playing) {
                    playing = false
                } else {
                    if (elapsed >= (duration ?: 0.0)) elapsed = 0.0
                    playing = true
                }
            },
            enabled = playable,
        ) {
            Text(
                text = if (playing) "暂停" else "播放回放",
                style = UiType.Body,
            )
        }
        if (!playable) {
            Text(
                text = when {
                    bundle == null -> "回放不可用：还没有加载观测包。" +
                        "现在可点「更多」→「选择观测包」加载含 bundle.json 的目录。"
                    (spectrum?.frames?.size ?: 0) < 2 -> "回放不可用：包内频谱帧不足 2 帧。" +
                        "现在可加载其它观测包，或先看静态首帧。"
                    else -> "回放不可用：谱段时长为 0。" +
                        "现在可加载其它观测包，或先用「回看」查看事件。"
                },
                style = UiType.Body,
                color = UiTokens.Honest,
            )
        }
        }
    }
}

/** 子窗口「回看」：事件列表；点一行请求「听见」跳到该时刻。 */
@Composable
private fun ArchiveWindow(state: ObservationState, modifier: Modifier = Modifier) {
    val navigator = LocalSpatialNavigator.current
    val bundle = state.bundle
    val events = bundle?.timeline ?: emptyList()
    val sampleRateHz = bundle?.spectrum?.sampleRateHz
    // 换包后旧包的行下标不能继续高亮（行对象来自旧 timeline）。
    val loadKey = System.identityHashCode(bundle)
    var selectedEvent by remember(loadKey) { mutableStateOf<EventRow?>(null) }
    ArchivePanel(
        rows = TimelineFormat.rows(
            events = events,
            totalSamples = bundle?.spectrum?.totalSamples,
            sampleRateHz = sampleRateHz,
        ),
        selectedIndex = selectedEvent?.index,
        jumpNote = state.jumpNote,
        loaded = bundle != null,
        relatedIndices = TimelineFormat.relatedIndices(events, state.selectedStar?.name),
        onSelect = { row ->
            val event = events[row.index]
            val decision = TimelineFormat.jumpDecision(
                event = event,
                totalSamples = bundle?.spectrum?.totalSamples,
                sampleRateHz = sampleRateHz,
                durationS = bundle?.spectrum?.let { SpectrumFormat.durationS(it) },
            )
            if (decision.canJump && decision.atS != null) {
                selectedEvent = row
                if (state.sdrOnly) {
                    // 只听 SDR 时「听见」窗显示实时会话，档案回放被收起：如实说跳不了。
                    state.requestedAtS = null
                    state.jumpNote = "当前是「只听 SDR」：先退出只听，回看才能跳到档案时刻。"
                } else {
                    state.requestedAtS = decision.atS
                    // 跳转要有可见落点：听见窗没开时顺手把它打开（固定 tag 复用），
                    // 否则「已跳到 x s」提示后面什么都看不到。
                    val opened = runCatching {
                        navigator.openWindowContainer(SPECTRUM_SPEC.id, SPECTRUM_SPEC.tag, Bundle())
                    }.isSuccess
                    state.jumpNote = if (opened) decision.note
                    else "跳转已记录，但「听见」窗没能自动打开；可在工作台里点「听见」后再点一次事件。"
                }
            } else {
                state.jumpNote = decision.note
            }
        },
        modifier = modifier.fillMaxSize().padding(24.dp),
    )
}

/** 子窗口「此刻」：站址 / 时间 / 证据 / 阻塞；网关全景与硬件状态各一行转述。 */
@Composable
private fun StationWindow(state: ObservationState, modifier: Modifier = Modifier) {
    val gatewaySnapshot = state.gatewaySnapshot
    val statusNow = rememberGatewayStatusClock(gatewaySnapshot)
    StationPanel(
        lines = StationFormat.lines(state.bundle),
        gatewayLine = GatewayFormat.stationLine(gatewaySnapshot),
        skyLine = GatewayFormat.skyLine(gatewaySnapshot),
        hardwareLine = GatewayFormat.hardwareLine(
            gatewaySnapshot,
            statusNow.first,
            statusNow.second,
        ),
        modifier = modifier.fillMaxSize().padding(24.dp),
    )
}

/**
 * 任务窗口：七步状态机 + 回放/实时两条数据源。
 *
 * 任务会话放在进程级 [ObservationState.task]，关窗再开不丢状态；执行结果只经
 * [ObservationTaskSession.complete] 写回，展示原语只能改焦点。
 */
@Composable
private fun TaskWindow(state: ObservationState, modifier: Modifier = Modifier) {
    val scope = rememberCoroutineScope()
    val bundle = state.bundle
    val sourceLabel = state.taskSourceLabel
    var runningStep by remember { mutableStateOf<TaskStepId?>(null) }

    // 档案换绑：sourceId 变化会复位任务，不把上一份档案的成功带过来。
    LaunchedEffect(bundle, sourceLabel) {
        val b = bundle ?: return@LaunchedEffect
        if (state.task.mode != TaskDataMode.REPLAY) return@LaunchedEffect
        val label = sourceLabel.ifBlank { "档案 ${b.observationId}（非实时）" }
        val archive = ReplayArchive.fromBundle(b, label)
        state.taskArchive = archive
        state.task.bindSource(
            TaskDataMode.REPLAY,
            archive.sourceId,
            label,
            archive.targetName() ?: "",
        )
        state.taskVersion++
    }

    val version = state.taskVersion
    val steps = remember(version) { state.task.steps() }

    fun refreshArchives() {
        val store = state.archiveStore ?: return
        scope.launch {
            val list = withContext(Dispatchers.IO) { store.list() }
            state.archiveList = list
            state.archiveProblems = list.problems
        }
    }

    // 任务窗每次打开都从磁盘重读，不拿进程内缓存冒充「重启后还在」。
    LaunchedEffect(Unit) { refreshArchives() }

    val gw = state.gatewaySnapshot
    val sdr = state.sdrRuntime
    val liveAvailable = gw.paired
    val liveSnapshot = LiveHardwareSnapshot(
        gatewayPaired = gw.paired,
        gatewayFresh = gw.paired && !gw.passesStale,
        passName = gw.nextPassName.takeIf { it.isNotBlank() },
        passMaxAltDeg = gw.nextPassMaxAltDeg,
        passRiseAzDeg = gw.nextPassRiseAzDeg,
        downlinkHz = gw.nextPassDownlinkHz,
        passDownlinkCount = gw.nextPassDownlinkCount,
        sdrRunning = sdr != null,
        sdrCenterHz = sdr?.centerHz?.toDouble(),
        recording = sdr?.recording == true,
        audioProduced = sdr?.listening == true,
        archived = false,
    )

    fun stepStates(): Map<TaskStepId, TaskStepState> =
        state.task.steps().associate { it.id to it.state }

    fun artifactSources(): List<ArchiveArtifactSource> {
        // SAF content:// 读不到 File 哈希；只有 file:// 缓存产物参与校验。
        val path = state.audioUri?.takeIf { it.scheme == "file" }?.path ?: return emptyList()
        return listOf(ArchiveArtifactSource(path, "audio"))
    }

    fun dataMode(): String = when {
        state.task.mode == TaskDataMode.LIVE -> "live"
        state.task.sourceLabel == BuiltinReplayArchive.SOURCE_LABEL -> "replay"
        else -> "file"
    }

    fun executorFor(
        mode: TaskDataMode,
        states: Map<TaskStepId, TaskStepState>,
        artifacts: List<ArchiveArtifactSource>,
        modeName: String,
    ): TaskStepExecutor? = when (mode) {
        TaskDataMode.REPLAY -> state.taskArchive?.let { archive ->
            state.archiveStore?.let { store ->
                ArchiveStepExecutor(archive, store, { states }, { artifacts }, modeName)
            }
        }
        TaskDataMode.LIVE -> LiveStepExecutor(
            { liveSnapshot },
            state.archiveStore,
            { states },
        )
    }

    fun runTicket(ticket: TaskRunTicket, confirmed: Boolean) {
        val mode = state.task.mode
        val states = stepStates()
        val artifacts = artifactSources()
        val modeName = dataMode()
        val executor = executorFor(mode, states, artifacts, modeName)
        if (executor == null) {
            state.task.complete(
                ticket,
                StepOutcome.Failure(
                    "没有可用数据源：既没有回放档案，也没有实时链路",
                    "载入观测包，或配对网关后切换到实时链路",
                ),
            )
            state.taskVersion++
            return
        }
        runningStep = ticket.step
        scope.launch {
            val outcome = withContext(Dispatchers.Default) {
                executor.execute(
                    ticket.step,
                    TaskRunContext(mode, confirmed, state.task.targetText),
                )
            }
            val accepted = state.task.complete(ticket, outcome)
            // 存档成功后立刻从磁盘重读列表，列表项来自真实文件。
            if (accepted && ticket.step == TaskStepId.ARCHIVE && outcome is StepOutcome.Success) {
                refreshArchives()
            }
            runningStep = null
            state.taskVersion++
        }
    }

    val archiveNote = state.taskArchive?.let { archive ->
        buildList {
            archive.evidence?.let { add("证据 $it") }
            if (archive.blockers.isNotEmpty()) {
                add("档案阻塞项：${archive.blockers.joinToString("；")}")
            }
            if (archive.timelineKinds.isNotEmpty()) {
                // 档案里存的是 kind 枚举（decode_hit 等），展示前换成与「回看」同一套中文名。
                add("档案事件：" + archive.timelineKinds.joinToString("、") { TimelineFormat.label(it) })
            }
        }.joinToString(" · ")
    }

    TaskPanel(
        steps = steps,
        mode = state.task.mode,
        sourceLabel = state.task.sourceLabel,
        targetText = state.task.targetText.ifBlank { null },
        focus = state.task.displayFocus,
        hint = state.task.displayHint,
        rejection = state.task.lastRejection,
        archiveNote = archiveNote,
        runningStep = runningStep,
        soakSummary = state.soakSummary,
        liveAvailable = liveAvailable,
        archives = state.archiveList?.archives ?: emptyList(),
        archiveProblems = state.archiveProblems,
        archiveDetail = state.archiveDetail,
        archiveDetailError = state.archiveReadError,
        onRefreshArchives = { refreshArchives() },
        onOpenArchive = { archiveId ->
            val store = state.archiveStore
            if (store != null) {
                scope.launch {
                    val read = withContext(Dispatchers.IO) { store.read(archiveId) }
                    state.archiveDetail = read.archive
                    state.archiveReadError = read.error
                }
            }
        },
        onCloseArchive = {
            state.archiveDetail = null
            state.archiveReadError = null
        },
        onSelectMode = { mode ->
            if (mode == TaskDataMode.REPLAY) {
                val b = state.bundle
                if (b != null) {
                    val label = state.taskSourceLabel.ifBlank { "档案 ${b.observationId}（非实时）" }
                    val archive = ReplayArchive.fromBundle(b, label)
                    state.taskArchive = archive
                    state.task.bindSource(
                        TaskDataMode.REPLAY,
                        archive.sourceId,
                        label,
                        archive.targetName() ?: "",
                    )
                }
            } else {
                state.task.bindSource(
                    TaskDataMode.LIVE,
                    "live-${gw.deviceId}",
                    "网关 ${gw.host}:${gw.portText}",
                    gw.nextPassName,
                )
            }
            state.taskVersion++
        },
        onRun = { step ->
            state.task.requestRun(step)?.let { runTicket(it, confirmed = false) }
            state.taskVersion++
        },
        onConfirm = { step ->
            state.task.confirm(step)?.let { runTicket(it, confirmed = true) }
            state.taskVersion++
        },
        onFocus = { step ->
            state.task.applyDisplay(TaskDisplayCommand.Focus(step))
            state.taskVersion++
        },
        onReset = {
            state.task.reset()
            state.taskVersion++
        },
        onSoak = {
            scope.launch {
                val report = withContext(Dispatchers.Default) {
                    StabilitySoakRunner.runEquivalent30Min()
                }
                state.soakSummary = report.summary() +
                    " · 真机专属项：真实 GL/生命周期/30 分钟墙钟（见设计文档）"
                state.taskVersion++
            }
        },
        modifier = modifier,
    )
}

/** 选中星的一行说明；未选中时是一句提示，不补默认星。 */
private fun selectionText(star: Star?): String {
    if (star == null) return "点一颗星看它是什么"
    val name = star.name ?: "未命名"
    val mag = star.mag?.let { String.format(Locale.US, "%.1f 等", it) } ?: "星等 —"
    val alt = star.altDeg?.let { String.format(Locale.US, "%.1f°", it) } ?: "—"
    val az = star.azDeg?.let { String.format(Locale.US, "%.1f°", it) } ?: "—"
    return "$name · $mag · 高度 $alt / 方位 $az"
}

class SpatialApplication : Application() {
    private val appScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    override fun onCreate() {
        super.onCreate()
        // U4：窗口方位偏好落盘恢复（缺省仍是 WindowLayout 冻结默认，演示路径不变）。
        LayoutMemory.init(this)
        // X3：首启欢迎与手势提示的记忆（一次性，落私有 prefs；不挡星空、不自动开窗）。
        WelcomeMemory.init(this)
        // host/port/deviceId 落盘；配对码与 token 仍只在进程内。
        appState.gateway.bindPairingStore(SharedPrefsGatewayPairingStore(this))
        // 观测档案落到应用私有目录；重启后仍在，任务窗直接读磁盘。
        appState.archiveStore = ObservationArchiveStore(File(filesDir, "observation-archives"))
        // 指向校准落盘；是否生效由站址/时间在沉浸界面里判定，不在这里盲用。
        appState.pointingCalibrationStore = SharedPrefsPointingCalibrationStore(this)
        appState.pointingCalibration = appState.pointingCalibrationStore?.load()
        // 数所有 Activity（含 SDK 托管的多窗口/Stage），而不是只数两个自定义入口类。
        registerActivityLifecycleCallbacks(object : Application.ActivityLifecycleCallbacks {
            override fun onActivityStarted(activity: Activity) {
                appLifecycle.onActivityStarted()
            }

            override fun onActivityStopped(activity: Activity) {
                appLifecycle.onActivityStopped()
            }

            override fun onActivityCreated(activity: Activity, savedInstanceState: Bundle?) = Unit
            override fun onActivityResumed(activity: Activity) = Unit
            override fun onActivityPaused(activity: Activity) = Unit
            override fun onActivitySaveInstanceState(activity: Activity, outState: Bundle) = Unit
            override fun onActivityDestroyed(activity: Activity) = Unit
        })
        // 轮询与音频随后台可见性启停：首个 Activity onStart 开始，全部 onStop 后停止。
        appLifecycle.addForegroundAction { appState.gateway.startPolling() }
        appLifecycle.addBackgroundAction {
            appState.gateway.stopPolling()
            // 包内音频是进程级资源；退到后台立即释放，回到前台不自动续播。
            stopAudio(appState)
        }
        // 把控制器状态同步到跨窗口共享快照，HUD 才能读到「下一过境 / 按手机指」。
        appScope.launch {
            appState.gateway.stateFlow.collect { appState.gatewaySnapshot = it }
        }
        // 无硬件默认路径：载入内置真实 OTA 回放档案（只引导一次，不覆盖用户换包）。
        appScope.launch {
            if (appState.replayBootstrapped) return@launch
            appState.replayBootstrapped = true
            val outcome = withContext(Dispatchers.IO) {
                BuiltinReplayArchive.load(this@SpatialApplication)
            }
            // 用户已经有自己的包了：内置演示读不到不算问题，也不该盖掉他的包。
            if (appState.bundle != null) return@launch
            if (outcome is BuiltinReplayArchive.Outcome.Failed) {
                // 静默当成「没有观测包」会让人以为只是缺数据；把真因写出来。
                appState.error = "内置回放档案不可用（${outcome.reason}）；" +
                    "可在工作台手动选择观测包目录"
                return@launch
            }
            val loaded = outcome as BuiltinReplayArchive.Outcome.Loaded
            stopAudio(appState)
            appState.treeUri = null
            appState.audioUri = loaded.audioUri
            // 先清旧包再载入；解析失败时保留 store 的原始错误，不显示假星空。
            appState.bundle = null
            appState.store.clear()
            if (appState.store.load(loaded.json)) {
                appState.bundle = appState.store.bundle
                appState.taskSourceLabel = BuiltinReplayArchive.SOURCE_LABEL
                // 音频没准备好时档案仍可用（频谱/时间轴都在），但要说出来：
                // 半截 wav 被当可用文件时播放器只会静默无声，用户无从判断。
                appState.error = loaded.audioFailure?.let {
                    "内置回放音频不可用（$it）；频谱与时间轴仍可查看"
                }
            } else {
                appState.error = appState.store.lastError
            }
        }
        launch(::mainApp)
    }
}

@SuppressLint("CustomSplashScreen") class LaunchActivity : SpatialLaunchActivity() {
    override fun onCreate(savedInstanceState: android.os.Bundle?) {
        // 与 ImmersiveActivity 一致：只开 Stage。工作台是 DSL 里的 WindowContainer。
        AppHost.stageOnly = true
        super.onCreate(savedInstanceState)
    }
}

/** 沉浸 Full Space 的承载 Activity（manifest 挂 pico.spatial.stage.id）。 */
/**
 * 宿主标记：ImmersiveActivity 在创建内容前置 true，mainApp 就不再注册
 * DefaultWindowContainer（否则沉浸天球中央会多出一块平面工作台星图）。
 * 普通 LaunchActivity 保持 false，工作台照旧。
 */
object AppHost {
    @Volatile
    var stageOnly: Boolean = false
    /** 重开 Stage 时先黑场再淡入，替代硬切。 */
    @Volatile
    var curtainOnLaunch: Boolean = false
    /** QA：启动参数 `--es tab radio` 指定工作台初始页；窗口内容不一定拿得到 Activity，故放进程级。 */
    @Volatile
    var workbenchTabExtra: String? = null
}

@SuppressLint("CustomSplashScreen") class ImmersiveActivity : SpatialLaunchActivity() {
    override fun onCreate(savedInstanceState: android.os.Bundle?) {
        AppHost.stageOnly = true
        AppHost.workbenchTabExtra = intent?.getStringExtra("tab")
        appState.qaHideGround = intent?.getBooleanExtra("hideGround", false) ?: false
        appState.qaGroundUv = intent?.getBooleanExtra("qaGroundUv", false) ?: false
        super.onCreate(savedInstanceState)
    }
}
private fun trackingLine(snapshot: com.mbdsdr.spatial.tracking.TrackingHubSnapshot): String =
    "HMD ${snapshot.hmdStatus.support}/${snapshot.hmdStatus.lifecycle}" +
        " · Controller ${snapshot.controllerStatus.support}/${snapshot.controllerStatus.lifecycle}" +
        if (snapshot.hasFreshPose) " · pose 新鲜" else " · 无新鲜 pose"

/**
 * 沉浸主体验：Full Space 里整个空间即真实天球。
 * 头部转动由 SDK 相机天然承担；瞄准支持手部/手机指 + HUD 步进，
 * 指到 4° 内保持 1.2 秒即锁定（也可点「锁定指向」），并给出环标与取消入口。
 * 核心读数放在相机锚定面板，抬头看星时仍留在视野下方。
 * 所有读数来自 BaseSky 真实星表；没有锁定目标时标题写「自由巡天」，
 * 不硬凑一个名字，也不把调试口吻的括号说明顶在标题上。
 */
/**
 * 演示脚本里每一站的讲解。
 *
 * 诗一样的句子按星名查表；查不到就只报种类与高度，绝不把别的星的诗句借过来。
 * 固定星历下宁可少一句好听的，也不能让观众发现「说的是 A、指的是 B」。
 */
private val DEMO_TOUR_POETRY = mapOf(
    "Rigel" to "猎户座脚踝上的蓝超巨星。",
    "Betelgeuse" to "一颗正在老去的红超巨星。",
    "Sirius" to "夜空中最亮的恒星，8.6 光年。",
    "Procyon" to "冬夜大三角的另一角。",
    "Capella" to "北天的金色灯塔。",
    "Aldebaran" to "金牛座的眼睛，一颗橙色巨星。",
    "Pollux" to "双子座里更亮的那颗橙色巨星。",
    "Castor" to "双子座北边的那颗白色双星。",
    "Bellatrix" to "猎户肩上的一颗蓝巨星。",
    "Alnilam" to "猎户腰带正中的蓝超巨星。",
)

/** 第 [index] 站的讲解；站名永远取实际指向的那颗星。 */
internal fun demoTourLine(star: SkyTour.Stop, index: Int): String {
    val note = DEMO_TOUR_POETRY[star.name]
        ?: "${star.kind}，演示高度 ${Math.round(star.altDeg)}°。"
    return "演示 · 第 ${index + 1} 站：${star.zh}。$note"
}

@Composable
private fun ImmersiveRoot(state: ObservationState) {
    val context = LocalContext.current
    val navigator = LocalSpatialNavigator.current
    val scope = rememberCoroutineScope()
    // —— 共用读数：命令轮询、瞄准、HUD 都从这里取，先声明再被引用 ——
    val gateway = state.gatewaySnapshot
    val bundleSite = state.bundle?.site
    val clock = remember { ImmersiveClock(System.currentTimeMillis() / 1000) }
    val minuteBucket by clock.minute
    val nowUnix = minuteBucket * 60
    // 站址一律用中性示例（0,0 / 示例 A/B/C），不内置任何真实城市坐标：
    // 公开仓库的默认站址必须是示例值；真实站址只来自观测包或已配对网关。
    val sites = ExampleSites.all
    var siteIdx by remember { mutableStateOf(0) }
    var aimAz by remember { mutableStateOf(180.0) }
    var aimAlt by remember { mutableStateOf(30.0) }
    var followHand by remember { mutableStateOf(true) }
    var tour by remember { mutableStateOf<List<SkyTour.Stop>>(emptyList()) }
    var tourIndex by remember { mutableStateOf(0) }
    var tourNote by remember { mutableStateOf<String?>(null) }
    var demoRunning by remember { mutableStateOf(false) }
    // 演示是否在跑同步到进程级：工作台窗口据此在演示期间不弹欢迎卡（冻结面）。
    LaunchedEffect(demoRunning) { SessionFlags.demoRunning = demoRunning }
    DisposableEffect(Unit) { onDispose { SessionFlags.demoRunning = false } }
    var tourFollowing by remember { mutableStateOf(false) }
    // 开场信息放在 HUD 字幕里；不再用会停留的 3D 标题卡挡星空。
    val gwLat = gateway.authorityLatDeg
    val gwLon = gateway.authorityLonDeg
    val gwSite = if (gwLat != null && gwLon != null) gwLat to gwLon else null
    // 本地 GNSS 直插（U1）：只有用户在「本地设备」卡里显式启用且 fix 有效时才参与站址；
    // fix 只活在进程内存里，不落盘。未启用时站址解析与既有路径完全一致。
    val localGnssFix = LocalGnssHub.fix
    val localSite = if (LocalGnssHub.useLocalFix && localGnssFix.hasFix) {
        localGnssFix.latitudeDeg!! to localGnssFix.longitudeDeg!!
    } else {
        null
    }
    val lat = localSite?.first ?: bundleSite?.latDeg ?: gwSite?.first ?: sites[siteIdx].first
    val lon = localSite?.second ?: bundleSite?.lonDeg ?: gwSite?.second ?: sites[siteIdx].second
    var baseReady by remember { mutableStateOf(BaseSky.isLoaded) }
    LaunchedEffect(Unit) {
        if (!baseReady) {
            withContext(Dispatchers.IO) { BaseSky.load(context) }
            baseReady = BaseSky.isLoaded
        }
    }
    val holder = remember { SkySphereHolder(context.applicationContext) }
    // 皇冠键：StageImmersionManager 在 6.2.8 就存在，给出 0..100 的连续沉浸度。
    // 宿主没提供时静默跳过（预览/非 Stage 容器），不让组合直接崩。
    val stageImmersionManager = runCatching {
        com.pico.spatial.ui.platform.LocalStageImmersionManager.current
    }.getOrNull()
    val crownLevel = stageImmersionManager?.currentImmersionLevel?.value ?: -1
    LaunchedEffect(crownLevel) {
        if (crownLevel >= 0) {
            android.util.Log.i("MBDSDR", "皇冠沉浸度=$crownLevel")
            holder.setStageImmersion(crownLevel / 100f)
        }
    }
    val equipment = remember { EquipmentSceneHolder() }
    val worldAnchors = remember {
        WorldAnchorManager(PrefsAnchorUuidStore(context.getSharedPreferences("world-anchors", Context.MODE_PRIVATE)), PicoWorldAnchorBridge)
    }
    val trackingHub = remember {
        runCatching { TrackingHub(toEcs = holder::convertPose) }.getOrNull()
    }
    var trackingStatus by remember { mutableStateOf("追踪未启动") }
    var stationStatus by remember { mutableStateOf("观测站：尚未创建") }
    lateinit var stationWithUi: ObservationStation
    stationWithUi = remember {
        ObservationStation(worldAnchors, holder::convertPose, { stationStatus = it }) { update ->
            scope.launch { stationWithUi.onAnchorUpdate(update) }
        }
    }
    remember { stationWithUi.request() }
    DisposableEffect(trackingHub, stationWithUi) {
        trackingHub?.start()
        if (trackingHub == null) trackingStatus = "HMD/Controller provider 不可用"
        val foreground = { trackingHub?.start(); trackingHub?.let { trackingStatus = trackingLine(it.snapshot()) }; Unit }
        val background = { trackingHub?.stop(); trackingStatus = "已退到后台，HMD/Controller 追踪暂停"; Unit }
        appLifecycle.addForegroundAction(foreground)
        appLifecycle.addBackgroundAction(background)
        if (appLifecycle.isForeground()) foreground()
        onDispose {
            appLifecycle.removeForegroundAction(foreground)
            appLifecycle.removeBackgroundAction(background)
            trackingHub?.stop()
            stationWithUi.detach()
            worldAnchors.dispose()
        }
    }
    LaunchedEffect(trackingHub, stationWithUi) {
        while (true) {
            delay(1_000)
            trackingHub?.let { trackingStatus = trackingLine(it.snapshot()) }
            if (trackingHub != null) stationWithUi.ensure(trackingHub.snapshot())
        }
    }
    var commandStatus by remember { mutableStateOf("命令：未轮询") }
    val commandLat by rememberUpdatedState(lat)
    val commandLon by rememberUpdatedState(lon)
    val commandNow by rememberUpdatedState(nowUnix)
    val commandSites by rememberUpdatedState(sites)
    val commandProcessor = remember {
        HeadsetCommandProcessor(HeadsetActionHandler { command ->
            when (command.action) {
                HeadsetCommandProtocol.ACTION_POINT_TARGET -> {
                    val name = command.stringArgument("target_id")
                    val altAz = BaseSky.namedAltAz(name, commandLat, commandLon, commandNow)
                        ?: return@HeadsetActionHandler CommandOutcome.rejected("target_not_found", "星表中没有 $name")
                    followHand = false; tourFollowing = false
                    aimAz = altAz.second; aimAlt = altAz.first
                    state.selectedStar = Star(name, null, null, null, altAz.first, altAz.second, true)
                    CommandOutcome.success(
                        command.result(
                            "target" to name,
                            "az_deg" to altAz.second,
                            "alt_deg" to altAz.first,
                        ),
                    )
                }
                HeadsetCommandProtocol.ACTION_SELECT_SITE -> {
                    val requested = command.stringArgument("site_id")
                    val index = requested.toIntOrNull() ?: commandSites.indexOfFirst { it.third == requested }
                    if (index !in commandSites.indices) {
                        return@HeadsetActionHandler CommandOutcome.rejected("unknown_site", "未知站点 $requested")
                    }
                    siteIdx = index
                    state.bundle = null
                    state.selectedStar = null
                    tour = emptyList(); tourIndex = 0; tourNote = null; tourFollowing = false
                    CommandOutcome.success(command.result("site" to commandSites[index].third))
                }
                HeadsetCommandProtocol.ACTION_START_PASS -> {
                    val requested = command.stringArgument("pass_id")
                        ?: return@HeadsetActionHandler CommandOutcome.rejected(
                            "missing_pass_id",
                            "start_pass 需要 pass_id（规范写法 name@rise_unix）",
                        )
                    val snapshot = state.gatewaySnapshot
                    val passesAge = commandNow - snapshot.passesUpdatedUnix
                    val passesFresh = snapshot.passesUpdatedUnix > 0L &&
                        !snapshot.passesStale &&
                        passesAge in 0L..GatewayController.PASSES_TTL_SEC
                    when (val resolved = PassCommand.resolve(
                        requested,
                        snapshot.passChoices,
                        commandNow,
                        passesFresh,
                    )) {
                        is PassCommand.Result.Fail -> CommandOutcome.rejected(
                            resolved.rejection.code,
                            resolved.rejection.message,
                        )
                        is PassCommand.Result.Ok -> {
                            val action = resolved.action
                            followHand = false
                            tourFollowing = false
                            aimAz = action.azDeg
                            aimAlt = action.altDeg.coerceIn(0.0, 89.0)
                            state.sdrPresetMhz = action.presetMhz
                            state.sdrPresetMode =
                                action.downlinkMode.takeIf { it.isNotBlank() }
                            // 只把工作台打开给人确认；不自动开始接收、不自动解调。
                            val opened = try {
                                navigator.openWindowContainer(
                                    WindowLayout.WORKBENCH_SPEC.id,
                                    WindowLayout.WORKBENCH_SPEC.tag,
                                    Bundle(),
                                )
                                true
                            } catch (_: Exception) {
                                false
                            }
                            CommandOutcome.success(
                                command.result(
                                    "pass_id" to action.passId,
                                    "name" to action.name,
                                    "az_deg" to action.azDeg,
                                    "alt_deg" to action.altDeg,
                                    "downlink_hz" to action.downlinkHz,
                                    "downlink_mode" to action.downlinkMode,
                                    "preset_only" to true,
                                    "started" to false,
                                    "confirmation_required" to true,
                                    "workbench_opened" to opened,
                                ),
                            )
                        }
                    }
                }
                HeadsetCommandProtocol.ACTION_OPEN_WORKBENCH -> {
                    try {
                        navigator.openWindowContainer(
                            WindowLayout.WORKBENCH_SPEC.id,
                            WindowLayout.WORKBENCH_SPEC.tag,
                            Bundle(),
                        )
                        CommandOutcome.success(command.result("opened" to true))
                    } catch (e: Exception) {
                        CommandOutcome.failed("open_failed", e.message ?: e.javaClass.simpleName)
                    }
                }
                else -> CommandOutcome.rejected("unsupported_action", "未实现动作 ${command.action}")
            }
        })
    }
    LaunchedEffect(gateway.paired, gateway.host, gateway.portText, gateway.token, gateway.deviceId) {
        if (!gateway.paired) { commandStatus = "命令：未配对"; return@LaunchedEffect }
        val session = gateway.deviceId
        if (session.isBlank()) { commandStatus = "命令：缺少 session_id"; return@LaunchedEffect }
        commandStatus = "命令：轮询中（session $session）"
        while (true) {
            try {
                val port = gateway.portText.toInt()
                val client = HeadsetCommandClient(gateway.host, port, gateway.token, "headset")
                val command = client.nextIo(session)
                if (command != null) {
                    val outcome = commandProcessor.process(command)
                    commandStatus = "命令 ${command.commandId}：${outcome.status.wire}"
                    try { client.ackIo(session, command.commandId, outcome) }
                    catch (e: Exception) { commandStatus += "；ACK 失败（${e.message}）" }
                }
            } catch (e: kotlinx.coroutines.CancellationException) { throw e }
            catch (e: Exception) { commandStatus = "命令轮询失败：${e.message}" }
            delay(2_000)
        }
    }
    var skyBuilt by remember { mutableStateOf(false) }
    // 当前显示模式：从工作台落盘的意图读取；切换必须重进 Stage（样式不能热改）。
    var displayMode by remember { mutableStateOf(SkyModeStore.load(context)) }
    val modeMachine = remember { SkyModeStateMachine(displayMode) }
    // 环境切换遮罩：0 透明，1 全黑。重开 Stage 时从黑场淡入。
    var curtain by remember {
        mutableStateOf(if (AppHost.curtainOnLaunch) 1f else 0f)
    }
    LaunchedEffect(Unit) {
        AppHost.curtainOnLaunch = false
        if (curtain > 0f) {
            repeat(10) { i ->
                curtain = 1f - (i + 1) / 10f
                kotlinx.coroutines.delay(32)
            }
        }
    }
    var modeNote by remember { mutableStateOf<String?>(null) }
    var rate by remember { mutableStateOf(1) }
    var running by remember { mutableStateOf(true) }
    // 演示默认只留干净星空；星座线与标签是可选层，不把夜空做成仪表盘。
    var lines by remember { mutableStateOf(false) }
    var labels by remember { mutableStateOf(false) }
    LaunchedEffect(running, rate) {
        while (true) {
            delay(1_000)
            if (running) clock.unix += rate
        }
    }
    val siteName = when {
        localSite != null -> "本地 GNSS（直插）"
        bundleSite?.latDeg != null -> "包内站址"
        // 权威端站址必须写明来源与定位状态：GNSS 丢 fix 时坐标是上一次定位留下的，
        // 只能写「GNSS（未定位）」，不能继续读成此刻的位置；fix 还在但要带上年龄，
        // 否则串口停出 NMEA 后「已定位」会把一小时前的解读成此刻。
        gwSite != null -> StationFormat.authorityLabel(
            gateway.authoritySiteSource, gateway.gnssFix, gateway.panoramaStale,
            gateway.gnssFixAgeS)
        else -> sites[siteIdx].third
    }
    // 没有可信站址时不能判定校准是否仍适用；此时按「站址已变」处理并提示，
    // 不用 0,0 站址悄悄沿用旧残差。
    val siteKnown = localSite != null || bundleSite?.latDeg != null || gwSite != null
    // 校准有效期按真实墙钟算，不跟着模拟时钟暂停：停表 25 小时也要能判过期。
    var wallNowUnix by remember { mutableStateOf(System.currentTimeMillis() / 1000) }
    LaunchedEffect(Unit) {
        while (true) {
            delay(60_000)
            wallNowUnix = System.currentTimeMillis() / 1000
        }
    }
    val calibrationStatus = PointingCalibrationMath.status(
        state.pointingCalibration,
        if (siteKnown) lat else Double.NaN,
        if (siteKnown) lon else Double.NaN,
        wallNowUnix,
    )
    var yawOffsetDeg by remember { mutableStateOf(0.0) }
    var calNote by remember { mutableStateOf<String?>(null) }
    // 校准值失效（换站址/超龄/未校准）一律回到 0 补偿，并在 HUD 明说；
    // 绝不带着一条过期残差继续指天。
    LaunchedEffect(calibrationStatus, state.pointingCalibration) {
        val cal = state.pointingCalibration
        val offset = if (calibrationStatus == CalibrationStatus.VALID) {
            cal?.yawOffsetDeg ?: 0.0
        } else {
            0.0
        }
        StageYaw.offsetDeg = offset
        yawOffsetDeg = offset
    }
    // 手部瞄准：抬起手/食指指向天空，用 AimPose 射线反解方位高度。
    // 传感器帧只写入 latest（不参与组合）；Compose 最多 10 Hz 取一次快照，
    // 场景环标由下面的 snapshotFlow 按传感器帧直驱，避免整屏按手部帧重组。
    // 不支持/未授权时如实报状态，HUD 步进仍可用（绝不假装手部已就绪）。
    val handAimLatest = remember { mutableStateOf<HandAim?>(null) }
    var handAimUi by remember { mutableStateOf<HandAim?>(null) }
    var handStatus by remember { mutableStateOf("未启动") }
    // 6.2.8 起，手部数据除 Manifest 声明外还必须取得运行时授权。
    val handPermission = "com.picovr.permission.HAND_TRACKING"
    var handGranted by remember {
        mutableStateOf(
            ContextCompat.checkSelfPermission(context, handPermission) ==
                PackageManager.PERMISSION_GRANTED,
        )
    }
    val handPermissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted -> handGranted = granted }
    LaunchedEffect(Unit) {
        if (!handGranted) handPermissionLauncher.launch(handPermission)
    }
    val handProvider = remember { HandTrackingProvider() }
    // 手势识别（M7.3b）：几何判定在 HandGeometry，抗抖动在 GestureRecognizer；
    // 采样在传感器回调里做，事件送进单飞队列，由 Compose 侧统一派发动作。
    val gestureRecognizer = remember { GestureRecognizer() }
    val gestureEvents = remember { Channel<Gesture>(Channel.UNLIMITED) }
    var gestureStatus by remember { mutableStateOf("手势：等待手部") }
    // 授权状态变化时重建监听：未授权只报状态，不启动 provider。
    DisposableEffect(handProvider, handGranted) {
        var handRunning = false
        val handEnabled = AtomicBoolean(false)
        var frameSeq = 0L
        val listener = DataProvider.DataListener<HandTrackingData> { data ->
            if (handEnabled.get()) {
                val rightAim = data.rightAim?.takeIf { it.isReady }
                val leftAim = data.leftAim?.takeIf { it.isReady }
                val aim = rightAim ?: leftAim
                val pointingHand = if (rightAim != null) PointingHand.RIGHT else PointingHand.LEFT
                // 同一帧的真实关节位置同时喂给手势识别；缺失就喂一帧「手不在视野」，
                // 让丢失宽限按时间推进，而不是被回调频率决定。
                val rightPoints = data.right?.let { handPointsOf(it) }
                val leftPoints = data.left?.let { handPointsOf(it) }
                val active = rightPoints ?: leftPoints
                val sampleMs = android.os.SystemClock.elapsedRealtime()
                if (active == null) {
                    gestureRecognizer.onSample(
                        HandSample(sampleMs, null, null, null, false, false, false, false),
                    )?.let { gestureEvents.trySend(it.gesture) }
                } else {
                    val sample = HandSample(
                        tMs = sampleMs,
                        indexTip = active.indexTip,
                        thumbTip = active.thumbTip,
                        palm = active.palm,
                        pointing = HandGeometry.pointing(active),
                        pinchingRaw = HandGeometry.pinching(active),
                        palmFacingCamera = HandGeometry.palmFacingCamera(
                            active, GESTURE_CAMERA_STAGE, isLeftHand = rightPoints == null,
                        ),
                        bothPalmsClose = HandGeometry.palmsClose(
                            leftPoints?.palm, rightPoints?.palm,
                        ),
                    )
                    gestureRecognizer.onSample(sample)?.let { gestureEvents.trySend(it.gesture) }
                }
                // DataProvider 的位姿在 Stage 坐标系；必须转到天球所在的 SpatialView 坐标后再反解。
                // 根实体未就绪时 aimDirection 返回 null，视为「暂不可用」，不沿用上一帧方向。
                val dir = aim?.let { holder.aimDirection(it.aimPose.rotation) }
                handAimLatest.value = dir?.let {
                    // stage 方位是「观测值」，真方位是「显示值」；两者都留着，
                    // 否则重新校准会把上一版残差又算进新观测里。
                    val (alt, stageAz) = SkyOrientation.stageAzAltFromWorld(it)
                    val trueAz = PointingCalibrationMath.trueAzForStageAz(
                        stageAz, StageYaw.offsetDeg,
                    )
                    HandAim(trueAz, alt, stageAz, pointingHand, ++frameSeq)
                }
            }
        }

        fun startHand() {
            if (!handGranted) {
                handStatus = "手部追踪未授权（请在系统设置中允许后重新进入沉浸）"
                return
            }
            if (handRunning) return
            handEnabled.set(true)
            val started = runCatching { handProvider.start() }.getOrNull()
            handRunning = started == DataProvider.StartResult.SUCCESS ||
                started == DataProvider.StartResult.PENDING
            handStatus = when {
                handProvider.supportState == DataProvider.SupportState.WITHOUT_PERMISSION ->
                    "手部追踪未授权"
                handProvider.supportState == DataProvider.SupportState.DEVICE_NOT_SUPPORTED ->
                    "设备不支持手部追踪"
                handProvider.supportState == DataProvider.SupportState.NOT_IN_FULL_SPACE ->
                    "手部追踪需 Full Space"
                started == DataProvider.StartResult.SUCCESS -> "手部追踪已就绪"
                started == DataProvider.StartResult.PENDING -> "手部追踪启动中"
                else -> "手部追踪不可用（HUD 步进仍可用）"
            }
            if (!handRunning) handEnabled.set(false)
        }

        fun stopHand(note: String?) {
            handEnabled.set(false)
            if (handRunning) runCatching { handProvider.stop() }
            handRunning = false
            handAimLatest.value = null
            handAimUi = null
            if (note != null) handStatus = note
        }

        var listenerAdded = false
        if (handGranted) {
            handProvider.addListener(listener)
            listenerAdded = true
        } else {
            handStatus = "手部追踪未授权（请在系统设置中允许后重新进入沉浸）"
        }
        // 关键启停走前后台回调：Activity STOP 后 Compose 帧时钟会暂停，
        // 只靠 LaunchedEffect 可能等不到执行；回调在 onStop 里同步跑。
        val onForeground = { startHand() }
        val onBackground = { stopHand("已退到后台，手部追踪暂停") }
        appLifecycle.addForegroundAction(onForeground)
        appLifecycle.addBackgroundAction(onBackground)
        if (appLifecycle.isForeground()) startHand()
        onDispose {
            appLifecycle.removeForegroundAction(onForeground)
            appLifecycle.removeBackgroundAction(onBackground)
            if (listenerAdded) handProvider.removeListener(listener)
            stopHand(null)
            state.spatialAudio.unbindScene("沉浸天球")
        }
    }
    /**
     * 用「此刻手部指向的 stage 方位」对已知真方位解偏航残差。
     * 观测值取 [HandAim.stageAz]（未补偿），保证重做校准不会把旧残差卷进来。
     */
    fun applyPointingCalibration(referenceTrueAzDeg: Double, referenceLabel: String) {
        if (!referenceTrueAzDeg.isFinite()) {
            calNote = "没校准：参考方向的真方位算不出来。现在可改用「校准·正北」。"
            return
        }
        if (!siteKnown) {
            calNote = "没校准：还没有可信站址（包内或权威端）。" +
                "现在可先加载观测包/连上网关，再对准参考方向重试。"
            return
        }
        val aim = handAimLatest.value
        if (aim == null) {
            calNote = "没校准：没有手部指向数据。" +
                "现在可抬起右手、用食指指向参考方向后保持一下，再点校准按钮。"
            return
        }
        val offset = PointingCalibrationMath.solveYawOffset(referenceTrueAzDeg, aim.stageAz)
        if (!offset.isFinite()) {
            calNote = "没校准：手部方位不是有效数值。现在可换个方向重新指向后重试。"
            return
        }
        val calibration = PointingCalibration(
            yawOffsetDeg = offset,
            stationLatDeg = lat,
            stationLonDeg = lon,
            calibratedAtUnix = System.currentTimeMillis() / 1000,
            referenceLabel = referenceLabel,
        )
        state.pointingCalibrationStore?.save(calibration)
        state.pointingCalibration = calibration
        // 立即生效，不等下一次状态轮询；也让 3D 环标/星图按同一残差重排。
        StageYaw.offsetDeg = offset
        yawOffsetDeg = offset
        val signed = PointingCalibrationMath.normalizeSigned(offset)
        calNote = "校准完成：stage 北相对真北 %+.1f°，已从所有指向中扣除。" +
            if (kotlin.math.abs(signed) > 45.0) {
                "偏差超过 45°，请确认刚才确实指向了 $referenceLabel；" +
                    "若指错，点同一按钮重做即可覆盖。"
            } else {
                "残差已记录在 $siteName；换站址或超过 24 小时会自动失效并提示。"
            }
    }

    fun calibrateToPolaris() {
        val polaris = BaseSky.namedAltAz("Polaris", lat, lon, nowUnix)
        if (polaris == null) {
            calNote = "没校准：星表里没有北极星。现在可改用「校准·正北」。"
            return
        }
        if (polaris.first < 5.0) {
            calNote = "没校准：北极星此刻在地平线下（高度 " +
                String.format(java.util.Locale.US, "%.1f", polaris.first) +
                "°）。现在可改用「校准·正北」，或换个能看到北极星的站址/时间。"
            return
        }
        applyPointingCalibration(
            polaris.second,
            "北极星（此刻真方位 " +
                String.format(java.util.Locale.US, "%.1f", polaris.second) + "°）",
        )
    }

    fun calibrateToNorth() {
        applyPointingCalibration(0.0, "正北")
    }

    fun clearPointingCalibration() {
        state.pointingCalibrationStore?.clear()
        state.pointingCalibration = null
        StageYaw.offsetDeg = 0.0
        yawOffsetDeg = 0.0
        calNote = "已清除指向校准：stage 的 -Z 重新被当作真北。" +
            "现在可对准北极星/正北后点「校准」重建。"
    }

    val calibrationText = when (calibrationStatus) {
        CalibrationStatus.NONE ->
            "指向校准：未校准（stage 的 -Z 被当作真北，误差 = stage 偏航）。" +
                "对准北极星或正北后点「校准」。"
        CalibrationStatus.VALID -> {
            val cal = state.pointingCalibration
            val signed = cal?.yawOffsetDeg ?: 0.0
            val at = cal?.calibratedAtUnix?.let {
                DateTimeFormatter.ofPattern("MM-dd HH:mm").withZone(ZoneOffset.UTC)
                    .format(Instant.ofEpochSecond(it)) + "Z"
            } ?: "—"
            "指向校准：残差 " + String.format(java.util.Locale.US, "%+.1f", signed) +
                "° 已补偿（" + (cal?.referenceLabel ?: "—") + " · " + at + "）。" +
                "重做请再指向参考方向；「清除」可退回未校准。"
        }
        CalibrationStatus.STATION_CHANGED ->
            "指向校准失效：站址已变（保存于 " +
                String.format(java.util.Locale.US, "%.2f, %.2f", state.pointingCalibration?.stationLatDeg ?: Double.NaN, state.pointingCalibration?.stationLonDeg ?: Double.NaN) +
                "）。已停止补偿，请重新校准。"
        CalibrationStatus.EXPIRED ->
            "指向校准失效：已超过 " + (PointingCalibrationMath.MAX_AGE_SECONDS / 3600) +
                " 小时。已停止补偿，请重新校准。"
    }

    // UI 侧降频：手不动不改，动了最多每 100 ms 更新一次，且变化 <0.5° 不重组。
    // 手部关闭时不再把手部帧写进组合，整屏连 10 Hz 的重组都不发生。
    val followHandNow by rememberUpdatedState(followHand)
    LaunchedEffect(Unit) {
        while (true) {
            delay(100)
            val latest = handAimLatest.value
            val shown = handAimUi
            if (!followHandNow) {
                if (shown != null) handAimUi = null
                continue
            }
            if (latest == null) {
                if (shown != null) handAimUi = null
            } else if (shown == null ||
                kotlin.math.abs(latest.az - shown.az) >= 0.5 ||
                kotlin.math.abs(latest.alt - shown.alt) >= 0.5
            ) {
                handAimUi = latest
            }
        }
    }
    val effectiveAz = if (followHand) handAimUi?.az ?: aimAz else aimAz
    val effectiveAlt = if (followHand) handAimUi?.alt ?: aimAlt else aimAlt

    // 连续过境跟踪：权威端给角步长自适应的整秒 SGP4 轨迹，头显只做时间与球面插值，不外推。
    var followPass by remember { mutableStateOf(false) }
    // 过境相关的一次性提示（例如「已结束，不能继续跟随」）。
    var passNote by remember { mutableStateOf<String?>(null) }
    // 手机融合位姿一键指向的一次性提示；8 秒后自动消失，不长期占屏。
    var aimNote by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(aimNote) {
        if (aimNote != null) {
            kotlinx.coroutines.delay(8_000)
            aimNote = null
        }
    }
    // 只有「跟着导览走」时才在时间推进时重算方位；人一动手/换瞄准来源就交还控制权。
    // 打开工作台/退出沉浸失败时如实显示，不能像以前那样把异常吞掉。
    var workbenchNote by remember { mutableStateOf<String?>(null) }
    // 「指向即选」的锁定目标：只存名字，方位/高度每次按当前分钟重算。
    var lock by remember { mutableStateOf<ImmersiveLock?>(null) }
    // 手动取消后短暂压制自动锁定，避免手还指着同一颗星时立刻又被锁上。
    var autoLockSuppressed by remember { mutableStateOf<String?>(null) }
    // 相机锚定的紧凑读数：默认开，用户可关掉以换取纯星空视野。
    var headReadoutOn by remember { mutableStateOf(true) }
    // 沉浸模式默认只留「星空 + 视线读数 + 准星」；控制台按需展开，避免一圈边框把视野框死。
    var hudExpanded by remember { mutableStateOf(false) }
    // 首戴 3 分钟脚本的进度（秒）：只用来择句，不驱动任何自动操作。
    var introElapsed by remember { mutableStateOf(0) }
    // 民俗层默认关闭；开启后 HUD 常驻标注，见 spec §8.5。
    var folkloreOn by remember { mutableStateOf(FolkloreStore.load(context)) }
    // 浪漫模式（双手捧合）：只收起控制台与开场文案，不隐藏读数——隐藏了就没有退出入口。
    var romanticMode by remember { mutableStateOf(false) }
    // 「只听」的唯一事实源在进程级：独立频谱窗口也能退出，避免两个窗口各记一份。
    val sdrOnly = state.sdrOnly
    var headAnchorEntity by remember { mutableStateOf<Entity?>(null) }
    var curtainPanelEntity by remember { mutableStateOf<Entity?>(null) }
    var headPanelEntity by remember { mutableStateOf<Entity?>(null) }
    val readoutModel = remember { ImmersiveReadoutModel() }
    // 上一次平台上报的沉浸度：首次读到的是平台初始值，不等于用户拧了皇冠，
    // 不能一进来就弹一条「皇冠 100%」。
    var lastCrownLevel by remember { mutableStateOf<Int?>(null) }
    LaunchedEffect(crownLevel) {
        if (crownLevel >= 0) {
            readoutModel.crownPercent = crownLevel
            val previous = lastCrownLevel
            lastCrownLevel = crownLevel
            if (previous == null || previous == crownLevel) return@LaunchedEffect
            // 研究结论（visionOS / PICO 动效规范）：不要常驻一个「沉浸度 HUD」
            // 抢系统皇冠键的戏。只在用户真的拧动后短暂显示当前值，
            // 停手 2.4 秒后自动让位给星空。
            readoutModel.crownHint = true
            delay(2400)
            readoutModel.crownHint = false
        }
    }
    // 指向镜/星信息卡都按选中星做世界锚定；模型加载失败要如实说。
    // 沉浸场景默认不摆“浮动指向镜模型”：真实望远镜已在右侧，模型只会挡住星空。
    var pointerModel by remember { mutableStateOf<String?>(null) }
    var pointerError by remember { mutableStateOf<String?>(null) }
    val starCardModel = remember { ImmersiveStarCardModel() }
    var starCardEntity by remember { mutableStateOf<Entity?>(null) }
    // 星象牌：内容由真实天象指纹决定（同一分钟同一站址必得同一张），不随机、不联网。
    // 关掉即整块面板停用，不在场景里留一张过期的牌。
    var tarotReading by remember { mutableStateOf<TarotReading?>(null) }
    var tarotNote by remember { mutableStateOf<String?>(null) }
    var tarotPanelEntity by remember { mutableStateOf<Entity?>(null) }

    fun clearTour() {
        tour = emptyList()
        tourIndex = 0
        tourNote = null
        tourFollowing = false
    }

    /** 人一动手就交还控制权：保留路线，但不再自动改瞄准，也不留「正对着目标」的假象。 */
    fun releaseTour() {
        tourFollowing = false
        tourNote = null
    }

    fun applyTourStop(stops: List<SkyTour.Stop>, index: Int) {
        if (index !in stops.indices) return
        val stop = stops[index]
        followHand = false
        followPass = false
        aimAz = stop.azDeg
        aimAlt = stop.altDeg.coerceIn(0.0, 89.0)
        tourFollowing = true
        tourNote = "导览 ${index + 1}/${stops.size}：${stop.zh}（${stop.kind}）" +
            String.format(java.util.Locale.US, " %.0f°", stop.altDeg)
    }

    /** 打开平面工作台；失败时把原因留在 HUD 上，用户才知道「点了没反应」是为什么。 */
    fun openWorkbench() {
        try {
            navigator.openWindowContainer(
                WindowLayout.WORKBENCH_SPEC.id,
                WindowLayout.WORKBENCH_SPEC.tag,
                Bundle(),
            )
            workbenchNote = null
        } catch (e: Exception) {
            workbenchNote = FriendlyError.line(e.message ?: e.javaClass.simpleName, "打开工作台失败") + "。" +
                "现在可再点「工作台」重试；若仍失败，可点「退出沉浸」回主窗口。"
        }
    }

    /** 退出 Full Space 天球，回到进入沉浸前的工作台。 */
    fun exitImmersive() {
        scope.launch {
            try {
                navigator.closeStage()
                workbenchNote = null
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                workbenchNote = FriendlyError.line(e.message ?: e.javaClass.simpleName, "退出沉浸失败") + "。" +
                    "现在可再点「退出沉浸」重试；若仍失败，可先点「工作台」从平面窗口返回。"
            }
        }
    }

    /**
     * HUD 模式切换：样式不能在 Stage 打开后热改，所以必须先 closeStage 再按新样式重开。
     * 先把「用户意图」落盘并立即改虚拟层，重进失败时回滚，避免显示成新模式却仍是旧样式。
     */
    fun switchDisplayMode() {
        val target = displayMode.toggled()
        if (!modeMachine.request(target)) return
        SkyModeStore.save(context, target)
        displayMode = target
        holder.applyMode(target)
        modeNote = "已请求切换到「${target.labelZh}」：Stage 样式不能热改，正在退出并重进。"
        modeSwitchScope.launch {
            val result = try {
                curtain = 1f
                delay(220)
                AppHost.curtainOnLaunch = true
                navigator.closeStage()
                delay(350)
                navigator.openStage(
                    "immersive-sky",
                    style = if (target == SkyDisplayMode.PASSTHROUGH) StageStyle.Mixed else StageStyle.Progressive,
                )
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                null
            }
            if (result is OpenStageResult.Allowed) {
                modeMachine.commit()
            } else {
                modeMachine.cancel()
                SkyModeStore.save(context, modeMachine.current)
                displayMode = modeMachine.current
                modeNote = "没能切到「${target.labelZh}」：重进 Stage 失败，已保持原模式。"
                runCatching {
                    Toast.makeText(
                        context.applicationContext,
                        "没能切到「${target.labelZh}」：重进 Stage 失败。请回工作台按当前模式重新进入。",
                        Toast.LENGTH_LONG,
                    ).show()
                }
            }
        }
    }

    // 评委从桌面直接点开也要能看：默认自动进入约 100 秒演示（实测全剧本含停顿约 99 秒）；
    // 需要普通模式时用 `--ez demo false` 显式关闭。
    val autoDemo = remember {
        val intent = (context.findActivity() as? android.app.Activity)?.intent
        if (intent?.hasExtra("demo") == true) {
            intent.getBooleanExtra("demo", false)
        } else {
            true
        }
    }
    LaunchedEffect(autoDemo) { if (autoDemo) demoRunning = true }
    // 教学道具：默认不显示望远镜/八木。需要讲设备时加 `--ez equipment true`。
    val equipmentExtra = remember {
        (context.findActivity() as? android.app.Activity)
            ?.intent?.getBooleanExtra("equipment", false) ?: false
    }
    LaunchedEffect(equipmentExtra) {
        if (equipmentExtra) state.showEquipment = true
    }
    LaunchedEffect(state.showEquipment) {
        equipment.setVisible(state.showEquipment)
    }
    // QA：am start --ez summer true，把星历拨到夏夜，专门验真实银河是否在视野里。
    val summerTest = remember {
        (context.findActivity() as? android.app.Activity)
            ?.intent?.getBooleanExtra("summer", false) ?: false
    }
    LaunchedEffect(summerTest) {
        if (!summerTest) return@LaunchedEffect
        clock.unix = 1784124000L // 2026-07-15 22:00 +08
        rate = 1
        running = true
    }
    // QA：am start --ez toggleEnv true，3 秒后触发一次「星空 → 现实」切换。
    val autoToggleEnv = remember {
        (context.findActivity() as? android.app.Activity)
            ?.intent?.getBooleanExtra("toggleEnv", false) ?: false
    }
    LaunchedEffect(autoToggleEnv) {
        if (!autoToggleEnv) return@LaunchedEffect
        kotlinx.coroutines.delay(3000)
        switchDisplayMode()
    }
    // QA：am start --ez meteorTest true，把流星钉在视线上，专门验模型/材质是否出得来。
    val meteorTest = remember {
        (context.findActivity() as? android.app.Activity)
            ?.intent?.getBooleanExtra("meteorTest", false) ?: false
    }
    // QA：am start --ez noSdr true，演示不弹 SDR 窗，方便核对星点与望远镜指向。
    val autoDemoNoSdr = remember {
        (context.findActivity() as? android.app.Activity)
            ?.intent?.getBooleanExtra("noSdr", false) ?: false
    }
    // QA：am start --ez demoFast true，把脚本等待压到 1/10，用于快速复验完整流程。
    val autoDemoFast = remember {
        (context.findActivity() as? android.app.Activity)
            ?.intent?.getBooleanExtra("demoFast", false) ?: false
    }
    // QA：am start --ez sdrOnly true，直接验「只听 SDR」。
    val autoSdrOnly = remember {
        (context.findActivity() as? android.app.Activity)
            ?.intent?.getBooleanExtra("sdrOnly", false) ?: false
    }
    // 注意：不要在 setSdrOnly(true) 之前预先写 state.sdrOnly=true。
    // 否则「目标状态相同」保护会直接 return，连频谱窗口也不会打开。
    // QA：am start --ez workbench true，进星空后立刻把工作台窗口开到右手边，
    // 验证 Stage + Window 混合与 SDR 会话入口。
    val autoWorkbench = remember {
        (context.findActivity() as? android.app.Activity)
            ?.intent?.getBooleanExtra("workbench", false) ?: false
    }
    LaunchedEffect(autoWorkbench, skyBuilt) {
        if (!autoWorkbench || !skyBuilt) return@LaunchedEffect
        runCatching {
            navigator.openWindowContainer(
                WindowLayout.WORKBENCH_SPEC.id,
                WindowLayout.WORKBENCH_SPEC.tag,
                Bundle(),
            )
        }
    }
    // QA：am start --ez fakeLive true，往沉浸小窗灌一帧合成谱，验证实时分支 UI。
    // 只在显式传参时生效，不参与正常演示，避免把假数据当实时。
    val fakeLive = remember {
        (context.findActivity() as? android.app.Activity)
            ?.intent?.getBooleanExtra("fakeLive", false) ?: false
    }
    LaunchedEffect(fakeLive, skyBuilt) {
        if (!fakeLive || !skyBuilt) return@LaunchedEffect
        state.sdrRuntime = SdrRuntimeStatus(
            centerHz = 145_800_000L,
            recording = false,
            listening = false,
            demodMode = "NFM",
            dopplerFollow = false,
            peakToNoiseDb = 14.0,
        )
        state.sdrSpectrum = FloatArray(256) { i ->
            val center = 128.0
            val carrier = 0.65 * kotlin.math.exp(-(((i - center) / 16.0) * ((i - center) / 16.0)))
            (0.04 + carrier + 0.03 * kotlin.random.Random.nextDouble()).toFloat()
        }
        runCatching {
            navigator.openWindowContainer(SPECTRUM_SPEC.id, SPECTRUM_SPEC.tag, Bundle())
        }
    }
    LaunchedEffect(demoRunning) {
        if (!demoRunning) return@LaunchedEffect
        // 演示用固定冬夜星历：猎户座/天狼正在东南方，观感稳定可复现。
        clock.unix = 1796304600L // 2026-12-03 21:30 +08
        running = false
        rate = 1
        fun say(text: String) {
            tourNote = text
            readoutModel.modeNote = text
        }
        // 正常演示按真实秒数走；QA 快速复验时整体压到 1/10。
        suspend fun wait(ms: Long) {
            kotlinx.coroutines.delay(if (autoDemoFast) ms / 10 else ms)
        }
        // 星表在后台解析（见上面的 LaunchedEffect(Unit)）；等它完成再取站，
        // 否则 BaseSky.namedInfo 还是空的，五颗名星查不到，导览会退化成只有月亮/行星。
        while (!baseReady) kotlinx.coroutines.delay(50)
        val stops = SkyTour.tonight(clock.unix, lat, lon)
        if (stops.isEmpty()) {
            say("演示：这一刻没有地平线以上的亮目标。")
            demoRunning = false
            return@LaunchedEffect
        }
        // 冬夜剧本优先选这五颗名星；找不到再用导览顺序补齐，不编造目标。
        val preferred = listOf("Rigel", "Betelgeuse", "Sirius", "Procyon", "Capella")
        val byName = stops.associateBy { it.name }
        val picks = preferred.mapNotNull { byName[it] }
        val ordered = (picks + stops.filter { it.kind == "恒星" } + stops)
            .distinctBy { it.name }
        // 演示视角：把第一站转到正前方，不然评委要自己转头才看得到猎户座。
        // 只影响本次演示的空间朝向，不改任何天文坐标。
        val demoYaw = PointingCalibrationMath.normalizeSigned(-ordered[0].azDeg)
        StageYaw.offsetDeg = demoYaw
        yawOffsetDeg = demoYaw
        tour = ordered
        tourIndex = 0
        applyTourStop(ordered, 0)

        // 开场先给一句“这场演示在哪里”，再进入第一站；不是一上来就报参数。
        // 时间来自固定演示星历，必须明确写“演示剧本”，不能冒充此刻真实天象。
        say("MBDSDR · 演示剧本 · 冬夜 21:30，示例站点。猎户座正从东南方升起。")
        wait(5_000)

        // 讲解必须跟着「实际指到的那颗星」走：固定星历下有些名星可能在地平线下
        // （例如南河三），ordered 会用别的恒星补齐。硬编码站名会把南河三的诗句
        // 安到毕宿五头上，观众一抬头就发现标题和讲解不是同一颗星。
        say(demoTourLine(ordered[0], 0))
        NightAmbience.chime(context)
        wait(10_000)

        for ((index, waitMs) in listOf(
            1 to 16_000L,
            2 to 16_000L,
            3 to 14_000L,
            4 to 14_000L,
        )) {
            if (index >= ordered.size) continue
            tourIndex = index
            applyTourStop(ordered, index)
            say(demoTourLine(ordered[index], index))
            NightAmbience.chime(context)
            wait(waitMs)
        }

        // 前面约 75 秒只留星空；最后再把 SDR 小窗请出来，别让窗口挡住猎户座。
        say("演示 · 指星与讲解是自动的；接收与归档单独演示。")
        wait(4_000)
        if (autoDemoNoSdr) {
            // 没有 SDR 硬件时绝不能宣称“正在接收”。这轮只展示星空。
            say("演示 · 本轮只留星空，未启用 SDR。")
        } else {
            try {
                val res = kotlinx.coroutines.withTimeoutOrNull(2500) {
                    navigator.openWindowContainer(SPECTRUM_SPEC.id, SPECTRUM_SPEC.tag, Bundle())
                }
                android.util.Log.i("MBDSDR-DEMO", "SDR window result=$res")
                if (res == null) {
                    // 超时没开出来就如实说，不能把没开的窗口说成已打开。
                    say("演示 · 频谱窗口没能自动打开，可在工作台里点「听见」。")
                } else {
                    // 没有实时 IQ 源时，频谱窗口展示的是档案回放/示意，必须说明来源；
                    // 连观测包都没加载时窗内写的是「回放不可用」，台词不能抢在窗口前面说「是档案回放」。
                    if (state.bundle != null) {
                        say("演示 · 频谱窗口已打开：当前是档案回放，不是实时接收。")
                    } else {
                        say("演示 · 频谱窗口已打开：还没有加载观测包，窗内回放不可用。")
                    }
                    NightAmbience.chime(context)
                }
            } catch (e: Exception) {
                android.util.Log.e("MBDSDR-DEMO", "SDR window open failed", e)
                say("演示 · 频谱窗口没能自动打开，可在工作台里点「听见」。")
            }
        }
        wait(12_000)

        // 两个「会场里没人会自己发现」的开关，必须在演示里点名：
        // 皇冠是平台级沉浸度控制（应用不能替用户拧），只听 SDR 藏在 HUD 小 chip 里。
        say("演示 · 拧皇冠键：星空退回房间；点「只听 SDR」只留频谱。")
        wait(8_000)
        // 收尾把控制权交还给人：applyTourStop 在每一站都把 followHand 关了，
        // 不恢复的话「轮到你指一颗星」就是一句空话——手随关着，1.2 秒自动锁定不会触发。
        releaseTour()
        followHand = true
        say("演示结束：现在，轮到你指一颗星。")
        android.util.Log.i("MBDSDR-DEMO", "script finished (fast=$autoDemoFast)")
        demoRunning = false
    }

    // 模式变化只改材质与可见性，不重建天球/贴图。
    LaunchedEffect(displayMode, skyBuilt) {
        holder.applyMode(displayMode)
        readoutModel.displayMode = displayMode
    }
    LaunchedEffect(modeNote) {
        readoutModel.modeNote = modeNote
    }

    // 站址一变，旧导览的方位/高度就不再成立；清空而不是继续指旧目标。
    LaunchedEffect(lat, lon) { clearTour() }
    // 导览跟随时目标会随地球自转移动：按分钟重算方位/高度，别把旧位置当此刻。
    // 落到地平线下就停止跟随并明说原因，不继续指向看不见的方位。
    LaunchedEffect(nowUnix / 60, lat, lon, tour, tourIndex, tourFollowing) {
        if (!tourFollowing) return@LaunchedEffect
        val current = tour.getOrNull(tourIndex) ?: return@LaunchedEffect
        val moved = SkyTour.reposition(current, nowUnix, lat, lon)
        if (moved == null) {
            tourFollowing = false
            tourNote = "导览 ${tourIndex + 1}/${tour.size}：${current.zh} 位置暂不可算，已停止跟随。" +
                "现在可换站址/时间，或直接手动指向。"
            return@LaunchedEffect
        }
        if (moved.altDeg >= 0.0) {
            aimAz = moved.azDeg
            aimAlt = moved.altDeg.coerceIn(0.0, 89.0)
            tourNote = "导览 ${tourIndex + 1}/${tour.size}：${moved.zh}（${moved.kind}）" +
                String.format(java.util.Locale.US, " %.0f°", moved.altDeg)
        } else {
            tourFollowing = false
            tourNote = "导览 ${tourIndex + 1}/${tour.size}：${current.zh} 已落到地平线下。" +
                "现在可按「下一站」换目标，或手动指向别处。"
        }
    }
    val passTrack = state.gatewaySnapshot.nextPassTrack
    val passPhase = PassTrack.phase(passTrack, nowUnix)
    // 新的一条过境（或刷新出空表）就别再显示上一条的「已结束」提示。
    LaunchedEffect(passTrack) { passNote = null }
    // 工作台「今晚」行点「对准」：只把过境递过来，方位在这里用同一台时钟算
    // （QA 会把 clock 拨到模拟时间，墙钟算出来的方向在模拟时间里是错的）。
    LaunchedEffect(state.pendingAimPass) {
        val pass = state.pendingAimPass ?: return@LaunchedEffect
        state.pendingAimPass = null
        val request = PassActions.aimRequest(pass, clock.unix)
        if (request == null) {
            passNote = "${pass.name} 已经结束，没有改瞄准；等下一次过境。"
        } else {
            aimAz = request.azDeg
            aimAlt = request.altDeg
            followHand = false
            passNote = request.note
        }
    }
    // 过境跟随/卫星标记按秒推进，但放在叶子组件里；主体 HUD 只按分钟重组。
    ImmersiveLivePass(
        clock = clock,
        holder = holder,
        skyBuilt = skyBuilt,
        passTrack = passTrack,
        passName = state.gatewaySnapshot.nextPassName,
        followPass = followPass,
        onFollow = { az, el ->
            followHand = false
            aimAz = az
            aimAlt = el.coerceIn(0.0, 89.0)
        },
        onEnded = { name ->
            followPass = false
            passNote = "$name 过境已结束，已停止跟随。" +
                "现在可回工作台「刷新过境」，或点「换过境」看下一颗。"
        },
    )

    val bucket = nowUnix / 60
    LaunchedEffect(bucket, lat, lon, yawOffsetDeg) {
        holder.setRotation(SkyOrientation.quatFor(nowUnix, lat, lon))
    }
    // 默认不铺白噪音：用户自己会放水声/环境音。夜风只作为可选 QA 保留。
    val autoWind = remember {
        (context.findActivity() as? android.app.Activity)
            ?.intent?.getBooleanExtra("wind", false) ?: false
    }
    LaunchedEffect(skyBuilt, autoWind) {
        if (skyBuilt && autoWind) NightAmbience.start(context)
    }
    DisposableEffect(Unit) {
        onDispose { NightAmbience.stop() }
    }
    // 流星先不做常驻：一条均匀发亮的白色横杠看起来像飞机/故障，不是流星。
    // 只在 QA `--ez meteorTest true` 时钉一颗，方便以后换成带衰减尾迹的版本。
    val aimAzNow by rememberUpdatedState(aimAz)
    LaunchedEffect(skyBuilt, meteorTest) {
        if (!skyBuilt || !meteorTest) return@LaunchedEffect
        while (true) {
            holder.setMeteor(aimAzNow + 12.0, 33.0, aimAzNow + 10.0, 31.0, 1f)
            kotlinx.coroutines.delay(120)
        }
    }
    LaunchedEffect(lines, labels) { holder.setVariant(lines, labels) }
    // 太阳/月亮每 60 秒重算一次；低精度公式只用于亮标记，不用于精密指向。
    LaunchedEffect(nowUnix / 60, lat, lon, skyBuilt, yawOffsetDeg) {
        if (!skyBuilt) return@LaunchedEffect
        val (sunRa, sunDec) = SolarSystem.sunRaDec(nowUnix)
        val (sunAlt, sunAz) = BaseSky.altAz(sunRa, sunDec, lat, lon, nowUnix)
        holder.setBody(
            "sun", sunAz, sunAlt,
            angularDiameterToRadius(SolarSystem.sunAngularDiameterDeg(nowUnix)),
            com.pico.spatial.core.math.Color4(1f, 0.82f, 0.25f, 1f),
            halo = false,
        )
        val (moonRa, moonDec) = SolarSystem.moonRaDec(nowUnix)
        val (moonAlt, moonAz) = BaseSky.altAz(moonRa, moonDec, lat, lon, nowUnix)
        holder.setBody(
            "moon", moonAz, moonAlt,
            angularDiameterToRadius(SolarSystem.moonAngularDiameterDeg(nowUnix)),
            com.pico.spatial.core.math.Color4(0.9f, 0.92f, 1f, 1f),
            halo = false,
        )
    }
    val planetAltAz = remember(nowUnix / 60, lat, lon) {
        SolarSystem.planets(nowUnix).map { body ->
            val (alt, az) = BaseSky.altAz(body.raDeg, body.decDeg, lat, lon, nowUnix)
            Triple(body, alt, az)
        }
    }
    LaunchedEffect(planetAltAz, skyBuilt, yawOffsetDeg) {
        if (!skyBuilt) return@LaunchedEffect
        for ((body, alt, az) in planetAltAz) {
            // 真实行星在 45 m 天球上就是一个点：0.05 m ≈ 0.13°，约 3–4 像素。
            // 之前 0.5–0.7 m 会变成脸大的荧光盘；行星不需要「保底可见」。
            val radius = when (body.id) {
                "venus" -> 0.06f
                "jupiter" -> 0.07f
                "saturn" -> 0.06f
                "mars" -> 0.05f
                else -> 0.04f
            }
            val color = when (body.id) {
                "mars" -> com.pico.spatial.core.math.Color4(1f, 0.45f, 0.30f, 1f)
                "jupiter" -> com.pico.spatial.core.math.Color4(1f, 0.88f, 0.66f, 1f)
                "saturn" -> com.pico.spatial.core.math.Color4(0.95f, 0.85f, 0.55f, 1f)
                "venus" -> com.pico.spatial.core.math.Color4(1f, 0.97f, 0.82f, 1f)
                else -> com.pico.spatial.core.math.Color4(0.75f, 0.78f, 0.82f, 1f)
            }
            // 行星真实角径只有几角秒，按真实大小会看不见；给最小标记半径 + 光晕，
            // HUD 会写明「标记点，非角径放大」，不冒充真实大小。
            holder.setBody(
                "planet-${body.id}", az, alt,
                angularDiameterToRadius(SolarSystem.angularDiameterDeg(body, nowUnix)),
                color,
                minRadius = radius,
                halo = false,
            )
        }
    }
    // —— 浪漫叙事层（M7.1 / M7.5）：事实 → 文案。
    // 只在分钟桶/站址/锁定目标变化时重算；不把手部帧写进来，避免整屏跟着抖动重组。
    // 星表 141 颗亮星 + 日月行星：一分钟算一次，代价远小于一帧绘制。
    val storyBodies = remember(nowUnix / 60, lat, lon, baseReady) {
        val list = ArrayList<SkyBody>(BaseSky.namedInfo.size + 8)
        if (BaseSky.isLoaded) {
            for ((name, info) in BaseSky.namedInfo) {
                val altAz = BaseSky.namedAltAz(name, lat, lon, nowUnix) ?: continue
                // 星表的中文名是「天狼」这种简称；桥接到牌面口径交给 SkyStory，不在这里改。
                list += SkyBody(info.zh ?: name, altAz.first)
            }
        }
        for ((body, alt, _) in planetAltAz) list += SkyBody(body.zh, alt)
        val (sunRa, sunDec) = SolarSystem.sunRaDec(nowUnix)
        list += SkyBody("太阳", BaseSky.altAz(sunRa, sunDec, lat, lon, nowUnix).first)
        val (moonRa, moonDec) = SolarSystem.moonRaDec(nowUnix)
        list += SkyBody("月亮", BaseSky.altAz(moonRa, moonDec, lat, lon, nowUnix).first)
        list
    }
    val storyVisibleTargets = remember(storyBodies) { SkyStory.visibleTargets(storyBodies) }
    val storyFacts = remember(
        storyBodies, storyVisibleTargets, nowUnix / 60, lat, lon, siteName,
        bundleSite?.latDeg, gwSite, lock, gateway.weatherCloudPct,
    ) {
        val phase = SolarSystem.moonPhase(nowUnix)
        SkyStory.facts(
            siteLabel = siteName,
            siteIsExample = bundleSite?.latDeg == null && gwSite == null,
            moonPhaseLabel = phase.zh,
            moonIlluminationPct = Math.round(phase.illumination * 100).toInt(),
            planetsKnown = true,
            visiblePlanets = SkyStory.visiblePlanets(
                planetAltAz.map { SkyBody(it.first.zh, it.second) },
            ),
            cloudKnown = gateway.weatherCloudPct != null,
            cloudPct = gateway.weatherCloudPct,
            lstHours = BaseSky.lstDeg(nowUnix, lon) / 15.0,
            // 锁定标签形如「木星（行星）」；叙事里只要名字，不要括号注脚。
            targetName = lock?.label?.substringBefore("（"),
            targetAltDeg = lock?.let { lockAltAz(it, nowUnix, lat, lon)?.first },
        )
    }
    LaunchedEffect(storyFacts) {
        readoutModel.storyLine = Narrative.tonightLine(storyFacts)
        // 没锁定目标时不写「抬手指星」的引导；那一行已经由既有提示承担。
        readoutModel.storyTarget = if (lock != null && storyFacts.targetAltDeg != null) {
            Narrative.targetLine(storyFacts)
        } else {
            null
        }
        readoutModel.storyHonesty = Narrative.honestyLine(storyFacts)
    }

    // 首戴脚本计时：进沉浸后每秒加一，满 3 分钟停表。
    // 退出沉浸即随组合销毁，不留后台定时器（spec §8.7）。
    LaunchedEffect(Unit) {
        while (introElapsed < StoryBeats.TOTAL_SEC) {
            delay(1_000)
            introElapsed += 1
        }
    }
    val tonightTourReady = remember(nowUnix / 60, lat, lon) {
        SkyTour.tonight(nowUnix, lat, lon).isNotEmpty()
    }
    val introState = IntroState(
        baseReady = baseReady,
        baseFailure = BaseSky.loadFailure,
        handReady = handStatus.startsWith("手部追踪已就绪"),
        handReason = handStatus,
        tourAvailable = tonightTourReady,
        tarotAvailable = storyVisibleTargets.isNotEmpty(),
        gatewayPaired = gateway.paired,
    )
    val introBeats = remember(storyFacts, introState) {
        StoryBeats.beats(storyFacts, introState)
    }
    LaunchedEffect(introBeats, introElapsed) {
        readoutModel.introLine = if (StoryBeats.finished(introElapsed)) {
            null
        } else {
            StoryBeats.beatAt(introBeats, introElapsed)?.line
        }
    }

    // 民俗层：只在开启时算，关闭时连文案都不生成。
    // 节气来自太阳黄经，月相沿用事实层，星座名取当前锁定星的星座（不另查库）。
    val lockedConstellationZh = remember(lock?.starName) {
        lock?.starName?.let { name ->
            BaseSky.starConstellation[name]?.let { BaseSky.constellationZh[it] }
        }
    }
    LaunchedEffect(folkloreOn, nowUnix / 60, lat, lon, lock?.starName, lockedConstellationZh) {
        readoutModel.folkloreLine = if (!folkloreOn) {
            null
        } else {
            val (sunRa, sunDec) = SolarSystem.sunRaDec(nowUnix)
            val phase = SolarSystem.moonPhase(nowUnix)
            Folklore.hudLine(
                Folklore.lines(
                    eclipticLonDeg = Folklore.eclipticLongitudeDeg(sunRa, sunDec),
                    moonPhaseZh = phase.zh,
                    moonIlluminationPct = Math.round(phase.illumination * 100).toInt(),
                    constellationZh = lockedConstellationZh,
                ),
            )
        }
    }

    /** 星象牌的输入指纹：同一分钟 + 同一站址 + 同一批可见目标 → 同一张牌。 */
    fun tarotFingerprint(): SkyFingerprint = SkyFingerprint(
        minuteBucket = nowUnix / 60,
        siteKey = SkyStory.siteKey(siteName, lat, lon),
        visibleTargets = storyVisibleTargets,
    )

    fun flipTarot() {
        tarotReading = Tarot.read(tarotFingerprint())
        tarotNote = null
    }

    /** 牌面目标 → 真实方位。指不到就如实说，绝不把瞄准挪到一个看不见的方向。 */
    fun aimAtTarot(target: String) {
        val altAz = tarotAimAltAz(SkyStory.aimKey(target), nowUnix, lat, lon)
        if (altAz == null) {
            tarotNote = "没对准：星表里没有 $target 的坐标。"
            return
        }
        if (altAz.first < 0.0) {
            tarotNote = "$target 已在您的地平线下（高度 " +
                Math.round(altAz.first) + "°），此刻指不到。"
            return
        }
        followHand = false
        followPass = false
        clearTour()
        aimAz = altAz.second
        aimAlt = altAz.first.coerceIn(0.0, 89.0)
        lock = resolveLockTarget(altAz.second, altAz.first, nowUnix, lat, lon, "星象牌")
        val pos = "方位 " + String.format(java.util.Locale.US, "%.1f", altAz.second) +
            "° · 高度 " + String.format(java.util.Locale.US, "%.1f", altAz.first) + "°"
        // spec §8.4：对准后要显示一句真实读数；有锁定就取星表/星历详情，查不到就不写。
        val detail = lock?.let { lockDetailText(it, nowUnix) }
        tarotNote = if (lock != null) {
            "已对准 $target（$pos），环标在天球上。" + (detail?.let { " $it。" } ?: "")
        } else {
            "已转向 $target（$pos）；4° 内没有命名星，未锁定。"
        }
    }

    // 手势派发：传感器回调只把事件送进队列，动作统一在 Compose 侧执行，
    // 保证所有状态修改都发生在组合作用域里（与点按 HUD 完全同一条代码路径）。
    LaunchedEffect(Unit) {
        while (true) {
            val gesture = gestureEvents.receive()
            when (gesture) {
                // 捏合 = 确认/翻牌（spec §8.3）：没牌就翻一张，有牌就对牌面目标。
                Gesture.PINCH -> {
                    gestureStatus = "手势：捏合"
                    val reading = tarotReading
                    if (reading == null) {
                        flipTarot()
                        readoutModel.gestureNote =
                            tarotReading?.let { "星象牌 · " + it.card.nameZh }
                    } else if (reading.targetVisible) {
                        aimAtTarot(reading.card.target)
                        tarotNote?.let { readoutModel.gestureNote = it }
                    } else {
                        tarotNote = "这张牌此刻指不到；左右挥手可以翻下一张。"
                        readoutModel.gestureNote = tarotNote
                    }
                }
                // 挥动 = 下一站 / 下一张牌；都没有时如实说没有导览，不空转。
                Gesture.SWIPE_LEFT, Gesture.SWIPE_RIGHT -> {
                    gestureStatus = if (gesture == Gesture.SWIPE_LEFT) "手势：左挥" else "手势：右挥"
                    val reading = tarotReading
                    if (reading != null) {
                        val next = Tarot.next(tarotFingerprint(), reading.card.id)
                        tarotReading = next
                        tarotNote = null
                        // 牌在右侧面板里，但手的动作要有回执：紧凑 HUD 也报一句。
                        readoutModel.gestureNote = "星象牌 · " + next.card.nameZh +
                            if (next.targetVisible) " → " + next.card.target else "（此刻指不到）"
                    } else if (tour.isNotEmpty()) {
                        tourIndex = (tourIndex + 1) % tour.size
                        applyTourStop(tour, tourIndex)
                        readoutModel.gestureNote = tourNote
                    } else {
                        tourNote = "还没有导览：先点「控制台 → 导览」生成今夜的站序。"
                        readoutModel.gestureNote = tourNote
                    }
                }
                // 张开手掌 = 开工作台；与 HUD 按钮走同一个入口。
                Gesture.OPEN_PALM -> {
                    gestureStatus = "手势：张开手掌"
                    openWorkbench()
                    // 打开失败时原因原本只在控制台里；手势触发的人看不到控制台，必须回执。
                    workbenchNote?.let { readoutModel.gestureNote = it }
                }
                // 双手捧合 = 浪漫模式：只收起控制台与开场，退出仍是同一手势 + 控制台。
                Gesture.PRAYER -> {
                    gestureStatus = "手势：双手捧合"
                    romanticMode = !romanticMode
                    hudExpanded = false
                    if (romanticMode) {
                        introElapsed = StoryBeats.TOTAL_SEC
                        readoutModel.modeNote =
                            "浪漫模式：只留星空与一行读数；双手再捧合退出。"
                    } else {
                        readoutModel.modeNote = null
                    }
                }
                // 指向停留已由手部瞄准的 1.2 s 自动锁定承担，这里不重复触发。
                Gesture.POINT, Gesture.NONE -> Unit
            }
        }
    }


    // 过境弧线：从自适应轨迹抽稀为最多 12 个弧点，减少天球实体与每帧绘制。
    // 过境结束后不再留着整段弧：没有移动点时，静止的弧容易被误读成「它还在这条线上」。
    val passArc = remember(passTrack, passPhase) {
        if (passPhase == PassTrack.Phase.AFTER) emptyList()
        else PassTrack.visibleArc(passTrack).downsampleArc(PASS_ARC_POINTS)
    }
    LaunchedEffect(passArc, skyBuilt) {
        if (!skyBuilt) return@LaunchedEffect
        for (i in 0 until PASS_ARC_POINTS) {
            val p = passArc.getOrNull(i)
            holder.setBody(
                "pass-arc-$i",
                p?.first ?: 0.0,
                p?.second ?: -90.0,
                0.18f,
                // 过境弧线：低饱和月岩蓝，不与霓虹青争视线。
                com.pico.spatial.core.math.Color4(0.56f, 0.66f, 0.80f, 1f),
            )
        }
    }
    val aimEq = SkyOrientation.eqFromWorld(
        SkyOrientation.worldDir(effectiveAz, effectiveAlt), nowUnix, lat, lon,
    )
    val aimed = BaseSky.nearestNamed(aimEq.first, aimEq.second, 4.0)
    val aimedBody = SolarSystem.nearestBody(aimEq.first, aimEq.second, nowUnix, 4.0)
    val aimLabel = aimedBody?.let {
        val kind = when (it.id) {
            "sun" -> "太阳"
            "moon" -> "月亮"
            else -> "行星"
        }
        "${it.zh}（$kind）"
    } ?: aimed?.let { BaseSky.namedInfo[it]?.zh ?: it }
        // 没有锁定目标时给一个安静的标题；具体怎么锁定由下面那行提示说明，
        // 不再把「无命名星/行星（角距 4° 内）」这种调试口吻顶在 HUD 标题上。
        ?: "自由巡天"

    // ── 指给身边的人看 ───────────────────────────────────────────────
    // 手部 AimPose → 4° 锥内最近目标 → 高亮环 + 名牌；松手后保持 3 秒。
    // 纯状态机在 pointing/PointingSession，这里只做取样、发布与渲染绑定。
    val steadyPointingTargets = remember(nowUnix / 60, lat, lon, planetAltAz) {
        buildList {
            for (star in BaseSky.starsFor(nowUnix, lat, lon)) {
                val name = star.name ?: continue
                val alt = star.altDeg ?: continue
                val az = star.azDeg ?: continue
                if (!alt.isFinite() || !az.isFinite() || alt < 0.0) continue
                add(
                    PointingTarget(
                        id = "star:$name",
                        name = BaseSky.namedInfo[name]?.zh ?: name,
                        kind = TargetKind.STAR,
                        altDeg = alt,
                        azDeg = az,
                        mag = star.mag ?: BaseSky.namedInfo[name]?.mag,
                        raDeg = star.raDeg,
                        decDeg = star.decDeg,
                    )
                )
            }
            for ((body, alt, az) in planetAltAz) {
                if (!alt.isFinite() || !az.isFinite() || alt < 0.0) continue
                add(
                    PointingTarget(
                        id = "body:${body.id}",
                        name = body.zh,
                        kind = TargetKind.PLANET,
                        altDeg = alt,
                        azDeg = az,
                        raDeg = body.raDeg,
                        decDeg = body.decDeg,
                    )
                )
            }
        }
    }
    val pointing = remember { PointingController() }
    var pointTarget by remember { mutableStateOf<PointingTarget?>(null) }
    var pointHeld by remember { mutableStateOf(false) }
    var pointReason by remember { mutableStateOf<IdleReason?>(null) }
    var pointMarkerJson by remember { mutableStateOf<String?>(null) }
    var pointMarkerStatus by remember { mutableStateOf("") }
    // 头显 → 电脑：配对后把每次新指向结果发到桌面网关；未配对/失败都如实显示，不假装已送达。
    val markerTransport = remember(gateway.paired, gateway.host, gateway.portText, gateway.token) {
        if (!gateway.paired || gateway.host.isBlank() || gateway.token.isBlank()) null
        else runCatching {
            HeadsetPointingClient(gateway.host, gateway.portText.toInt(), gateway.token)
        }.getOrNull()
    }
    var pointNameplateEntity by remember { mutableStateOf<Entity?>(null) }
    var lastMarkerTarget by remember { mutableStateOf<String?>(null) }
    val pointNameplateModel = remember { ImmersivePointNameplateModel() }
    val pointingTargetsNow by rememberUpdatedState(steadyPointingTargets)
    val passTrackForPoint by rememberUpdatedState(passTrack)
    val passNameForPoint by rememberUpdatedState(state.gatewaySnapshot.nextPassName)
    val latForPoint by rememberUpdatedState(lat)
    val lonForPoint by rememberUpdatedState(lon)
    val siteKnownForPoint by rememberUpdatedState(siteKnown)
    val followHandForPoint by rememberUpdatedState(followHand)

    fun currentPointingTargets(): List<PointingTarget> {
        val sat = PassTrack.visiblePoint(passTrackForPoint, System.currentTimeMillis() / 1000)
        if (sat == null || sat.first < 0.0 || !sat.second.isFinite()) return pointingTargetsNow
        val name = passNameForPoint.ifBlank { "过境卫星" }
        return pointingTargetsNow + PointingTarget(
            id = "sat:$name",
            name = name,
            kind = TargetKind.SATELLITE,
            altDeg = sat.first,
            azDeg = sat.second,
        )
    }

    fun buildPointingMarker(target: PointingTarget, nowMillis: Long, hand: PointingHand): SharedSkyMarker? {
        if (!siteKnownForPoint) return null
        return SharedSkyMarker(
            id = "m-${nowMillis / 1000}-${target.id}",
            targetName = target.id.substringAfter(':', target.name),
            displayName = target.name,
            kind = target.kind,
            azDeg = target.azDeg,
            altDeg = target.altDeg,
            raDeg = target.raDeg,
            decDeg = target.decDeg,
            mag = target.mag,
            capturedAtUnix = nowMillis / 1000,
            siteLatDeg = latForPoint,
            siteLonDeg = lonForPoint,
            sourceHand = hand,
            note = "pointing",
        )
    }

    fun publishPointing(outcome: PointingOutcome, nowMillis: Long, hand: PointingHand) {
        val target = outcome.activeTarget
        val targetChanged = target?.id != pointTarget?.id ||
            target?.altDeg != pointTarget?.altDeg ||
            target?.azDeg != pointTarget?.azDeg
        if (targetChanged) {
            pointTarget = target
            if (target != null && target.id != lastMarkerTarget) {
                lastMarkerTarget = target.id
                val marker = buildPointingMarker(target, nowMillis, hand)
                if (marker == null) {
                    if (pointMarkerStatus.isEmpty()) {
                        pointMarkerStatus = "站址未知，未生成共享标记"
                    }
                } else {
                    pointMarkerJson = SharedMarkerCodec.encode(marker)
                    val transport = markerTransport
                    if (transport == null) {
                        pointMarkerStatus = "共享标记已生成（本机 · 未配对）"
                    } else {
                        pointMarkerStatus = "共享标记发送中…"
                        scope.launch {
                            val result = withContext(Dispatchers.IO) { transport.publish(marker) }
                            pointMarkerStatus = when (result) {
                                TransportResult.Delivered -> "共享标记已发送到电脑"
                                TransportResult.LocalOnly -> "共享标记已生成（本机 · 未联机）"
                                is TransportResult.Failed -> "共享标记发送失败：${result.reason}"
                            }
                        }
                    }
                }
            }
        }
        val held = outcome.state is PointingState.Held
        if (pointHeld != held) pointHeld = held
        if (pointReason != outcome.reason) pointReason = outcome.reason

        pointNameplateModel.visible = target != null
        if (target != null) {
            val positionText = String.format(
                Locale.US, "高度 %.1f° · 方位 %.1f°", target.altDeg, target.azDeg,
            )
            val stateText = when (val s = outcome.state) {
                is PointingState.Held -> {
                    val seconds = ((s.holdUntilMillis - nowMillis + 999) / 1000).coerceAtLeast(1)
                    "已松手 · 保持 ${seconds}s（旁人可看）"
                }
                is PointingState.Tracking -> "指向中 · " +
                    if (s.hand == PointingHand.RIGHT) "右手" else "左手"
                PointingState.Idle -> ""
            }
            if (pointNameplateModel.title != target.name) pointNameplateModel.title = target.name
            if (pointNameplateModel.positionText != positionText) {
                pointNameplateModel.positionText = positionText
            }
            if (pointNameplateModel.stateText != stateText) {
                pointNameplateModel.stateText = stateText
            }
            if (pointNameplateModel.markerText != pointMarkerStatus) {
                pointNameplateModel.markerText = pointMarkerStatus
            }
        }
    }

    LaunchedEffect(skyBuilt) {
        if (!skyBuilt) return@LaunchedEffect
        var lastSeq = -1L
        var lastFrameAt = 0L
        var lastHand = PointingHand.RIGHT
        while (isActive) {
            delay(100)
            val now = System.currentTimeMillis()
            val latest = handAimLatest.value
            val fresh = latest != null &&
                (latest.seq != lastSeq || now - lastFrameAt <= 500L)
            if (!followHandForPoint || !fresh) {
                pointing.release(lastHand, now)
                publishPointing(pointing.tick(now), now, lastHand)
            } else {
                val aim = latest ?: continue
                if (aim.seq != lastSeq) {
                    lastSeq = aim.seq
                    lastFrameAt = now
                }
                lastHand = aim.hand
                pointing.aim(aim.hand, aim.az, aim.alt, currentPointingTargets(), now)
                publishPointing(pointing.tick(now), now, aim.hand)
            }
        }
    }

    LaunchedEffect(pointTarget, pointHeld, skyBuilt, yawOffsetDeg) {
        if (!skyBuilt) return@LaunchedEffect
        val target = pointTarget
        if (target == null) {
            holder.setPointing(null, null, false)
        } else {
            holder.setPointing(target.azDeg, target.altDeg, pointHeld)
        }
    }

    LaunchedEffect(pointTarget, pointNameplateEntity, skyBuilt, yawOffsetDeg, sdrOnly) {
        val entity = pointNameplateEntity ?: return@LaunchedEffect
        val target = pointTarget
        if (sdrOnly || !skyBuilt || target == null) {
            entity.enabled = false
            return@LaunchedEffect
        }
        val placement = NameplateOrientation.place(
            targetAzDeg = target.azDeg,
            targetAltDeg = target.altDeg,
            distanceMeters = 2.4,
            yawOffsetDeg = yawOffsetDeg,
        )
        if (placement == null) {
            entity.enabled = false
            return@LaunchedEffect
        }
        entity.enabled = true
        entity.components.get(TransformComponent::class.java)?.apply {
            position = Vector3(
                placement.x.toFloat(),
                placement.y.toFloat(),
                placement.z.toFloat(),
            )
            quaternion = Quat(
                placement.qx.toFloat(),
                placement.qy.toFloat(),
                placement.qz.toFloat(),
                placement.qw.toFloat(),
            )
        }
    }

    // 指向即选：手指/手机指到 4° 内的命名星或行星后，保持 1.2 秒自动锁定；
    // 也可在 HUD 点「锁定指向」。锁定的是名字，不是锁定时那一刻的坐标。
    val liveTargetKey = aimedBody?.let { "body:${it.id}" } ?: aimed?.let { "star:$it" }
    val targetKeyNow by rememberUpdatedState(liveTargetKey)
    val handAimNow by rememberUpdatedState(handAimUi)
    val lockedNow by rememberUpdatedState(lock != null)
    LaunchedEffect(liveTargetKey, followHand, lock, autoLockSuppressed) {
        val key = liveTargetKey ?: return@LaunchedEffect
        if (!followHand || lock != null || key == autoLockSuppressed) return@LaunchedEffect
        delay(1_200)
        if (!followHandNow || lock != null || targetKeyNow != key) return@LaunchedEffect
        val aim = handAimNow ?: return@LaunchedEffect
        val target = resolveLockTarget(aim.az, aim.alt, nowUnix, lat, lon, "指向即选")
        if (target?.key == key) {
            lock = target
            aimNote = "指向即选：已锁定 ${target.label}（保持指向 1.2 秒）。" +
                "环标在天球上；点「取消锁定」恢复自由指向。"
        }
    }
    // 手动取消后 5 秒内不自动重锁同一目标，避免「刚取消又被锁上」。
    LaunchedEffect(autoLockSuppressed) {
        if (autoLockSuppressed != null) {
            delay(5_000)
            autoLockSuppressed = null
        }
    }

    val lockPosition = lock?.let { lockAltAz(it, nowUnix, lat, lon) }
    // 手部方向按传感器帧直驱 3D 环标：只读 State、不进入组合，不触发整屏重组。
    LaunchedEffect(skyBuilt, holder) {
        if (!skyBuilt) return@LaunchedEffect
        snapshotFlow { handAimLatest.value }.collect { aim ->
            if (aim != null && followHandNow) {
                holder.setAim(aim.az, aim.alt, locked = lockedNow)
            }
        }
    }
    // HUD 步进/手机指向/锁定变化仍走组合；手部在指时由上面的高频通道独占。
    LaunchedEffect(effectiveAz, effectiveAlt, lock, skyBuilt, yawOffsetDeg) {
        if (followHand && handAimUi != null) return@LaunchedEffect
        holder.setAim(effectiveAz, effectiveAlt, locked = lock != null)
    }
    LaunchedEffect(lock, nowUnix / 60, lat, lon, skyBuilt, yawOffsetDeg) {
        if (!skyBuilt) return@LaunchedEffect
        val pos = lockPosition
        if (lock == null || pos == null || pos.first < -1.0) holder.setLock(null, null)
        else holder.setLock(pos.second, pos.first)
    }

    // 选中星/锁定星的当前方向：指向镜与信息卡都按它做世界锚定。
    val focusStarName = lock?.starName ?: if (lock == null) aimed else null
    val focusInfo = focusStarName?.let { BaseSky.namedInfo[it] }
    val focusAltAz = when {
        focusStarName == null -> null
        lockPosition != null -> lockPosition
        else -> effectiveAlt to effectiveAz
    }
    // 设备环：选中星 / 正在跟随的过境卫星驱动云台、赤道仪、天线阵转向。
    // 20 Hz 步进只写节点变换与状态灯颜色，不进入整屏 Compose 状态。
    val focusNow by rememberUpdatedState(focusAltAz)
    val followPassNow by rememberUpdatedState(followPass)
    val passTrackNow by rememberUpdatedState(passTrack)
    LaunchedEffect(skyBuilt, equipment) {
        if (!skyBuilt) return@LaunchedEffect
        equipment.loadModels()
        var lastNanos = System.nanoTime()
        while (isActive) {
            delay(50)
            val nowNanos = System.nanoTime()
            val dtMs = ((nowNanos - lastNanos) / 1_000_000L).coerceIn(0L, 200L)
            lastNanos = nowNanos
            val unix = clock.unix
            val livePass = PassTrack.visiblePoint(passTrackNow, unix)
            val target: Pair<Double, Double>? = when {
                followPassNow && livePass != null -> livePass.second to livePass.first
                focusNow != null -> focusNow
                livePass != null -> livePass.second to livePass.first
                else -> null
            }
            equipment.update(
                targetAzDeg = target?.second,
                targetAltDeg = target?.first,
                dtMs = dtMs,
                nowMs = System.currentTimeMillis(),
            )
            val previous = PassTrack.pointAt(passTrackNow, unix - 2)
            val nextPoint = PassTrack.pointAt(passTrackNow, unix + 2)
            equipment.placeSatellite(livePass?.first, livePass?.second, previous, nextPoint)
        }
    }
    // 锁定星时同步工作台的「选中星」，回看/档案高亮不再与沉浸天球脱节。
    LaunchedEffect(lock?.starName, nowUnix / 60, lat, lon) {
        val name = lock?.starName ?: return@LaunchedEffect
        val altAz = BaseSky.namedAltAz(name, lat, lon, nowUnix) ?: return@LaunchedEffect
        state.selectedStar = Star(
            name = name,
            raDeg = null,
            decDeg = null,
            mag = BaseSky.namedInfo[name]?.mag,
            altDeg = altAz.first,
            azDeg = altAz.second,
            visible = true,
        )
    }
    LaunchedEffect(focusStarName, focusAltAz, pointerModel, skyBuilt, yawOffsetDeg) {
        if (!skyBuilt || focusStarName == null || focusAltAz == null) {
            holder.setPointerModel(null, null, null)
            pointerError = null
            return@LaunchedEffect
        }
        pointerError = holder.setPointerModel(pointerModel, focusAltAz.second, focusAltAz.first)
    }
    LaunchedEffect(focusStarName, focusInfo, focusAltAz) {
        if (focusStarName == null) {
            starCardModel.visible = false
            return@LaunchedEffect
        }
        val name = focusStarName ?: return@LaunchedEffect
        val constellation = BaseSky.starConstellation[name]
            ?.let { BaseSky.constellationZh[it] } ?: "星座未知"
        starCardModel.title = focusInfo?.zh ?: name
        starCardModel.subtitle = "$name · $constellation"
        starCardModel.magnitude = focusInfo?.mag?.let { String.format(java.util.Locale.US, "%.2f", it) } ?: "缺测"
        starCardModel.distance = focusInfo?.ly?.let { String.format(java.util.Locale.US, "%.1f", it) } ?: "缺测"
        starCardModel.spectral = focusInfo?.sp ?: "缺测"
        starCardModel.note = focusInfo?.note
            ?: "该星在 HYG v4.1 中无专名注记；读数来自星表原值。"
        starCardModel.visible = true
    }
    LaunchedEffect(focusStarName, focusAltAz, starCardEntity, skyBuilt, yawOffsetDeg, sdrOnly) {
        val entity = starCardEntity ?: return@LaunchedEffect
        if (sdrOnly || !skyBuilt || focusStarName == null || focusAltAz == null || focusAltAz.first < -1.0) {
            entity.enabled = false
            return@LaunchedEffect
        }
        val direction = SkyOrientation.worldDir(focusAltAz.second, focusAltAz.first)
        entity.enabled = true
        entity.components.get(TransformComponent::class.java)?.apply {
            // 卡贴在星的方向上，但放在 2.4 m 处，避免真的飞到 54 m 天球壁。
            position = Vector3(
                direction.x * 2.4f,
                direction.y * 2.4f,
                direction.z * 2.4f,
            )
            // 面板正面朝用户；SDK 对世界锚定面板的朝向仍需真机确认。
            quaternion = quatPointing(Vector3(-direction.x, -direction.y, -direction.z))
        }
    }
    LaunchedEffect(focusStarName, focusAltAz, effectiveAz, effectiveAlt) {
        val hint = focusHint(
            targetAzDeg = focusAltAz?.second,
            targetAltDeg = focusAltAz?.first,
            aimAzDeg = effectiveAz,
            aimAltDeg = effectiveAlt,
        )
        // 手上抖动会让该 effect 每帧重启；只有文案真的变了才写 Compose state。
        if (readoutModel.targetHint != hint) readoutModel.targetHint = hint
    }
    // 声音方向与画面同源：优先当前过境卫星，其次选中星；没有方向就退回正前方。
    LaunchedEffect(passTrack, nowUnix, focusAltAz, focusStarName) {
        val sat = PassTrack.visiblePoint(passTrack, System.currentTimeMillis() / 1000)
        when {
            sat != null -> state.spatialAudio.updateDirection(
                sat.first,
                sat.second,
                state.gatewaySnapshot.nextPassName.ifBlank { "过境卫星" } + "（此刻）",
            )
            focusAltAz != null && focusStarName != null -> state.spatialAudio.updateDirection(
                focusAltAz.second,
                focusAltAz.first,
                "选中星 $focusStarName",
            )
            else -> state.spatialAudio.updateDirection(null, null, null)
        }
    }

    LaunchedEffect(siteName, lat, lon, baseReady) {
        readoutModel.siteName = siteName
        readoutModel.lat = lat
        readoutModel.lon = lon
        readoutModel.baseReady = baseReady
        readoutModel.synced = true
    }
    LaunchedEffect(state.sdrRuntime) {
        readoutModel.sdrLine = SdrRuntimeFormat.line(state.sdrRuntime)
    }
    // 紧凑 HUD 的 SDR 段：在收报频率；闲置时报下一条真实过境与下行频点。
    LaunchedEffect(
        state.sdrRuntime, gateway.nextPassName, gateway.nextPassRiseUnix,
        gateway.nextPassPeakUnix, gateway.nextPassTrack, gateway.nextPassDownlinkHz,
        gateway.passesStale, nowUnix / 60,
    ) {
        readoutModel.sdrSegment = LinkLine.sdrSegment(
            running = state.sdrRuntime != null,
            centerMhzText = state.sdrRuntime?.let { SdrFormat.formatCenterMhz(it.centerHz) },
            passName = gateway.nextPassName,
            passRiseUnix = gateway.nextPassRiseUnix,
            // LOS 由轨迹末点给出：网关侧筛过境也用同一条轨迹，口径一致。
            passLosUnix = gateway.nextPassTrack.lastOrNull()?.unix ?: 0L,
            passPeakUnix = gateway.nextPassPeakUnix,
            downlinkHz = gateway.nextPassDownlinkHz,
            nowUnix = nowUnix,
            stale = gateway.passesStale,
        )
    }
    // 链路常驻（SDR/GNSS 时刻都插着）：已配对读桌面硬件段，未配对说明为什么读不到。
    LaunchedEffect(gateway.paired, gateway.hardwareText, gateway.statusStale, gateway.status) {
        readoutModel.linkLine = LinkLine.text(
            paired = gateway.paired,
            hardwareText = gateway.hardwareText,
            status = gateway.status,
            stale = gateway.statusStale,
        )
    }
    // 沉浸 HUD 必须能看到全局错误：默认入口不经过工作台。
    LaunchedEffect(state.error) {
        readoutModel.problemLine = state.error
    }
    // 手势回执是「刚才那一下做了什么」，不是常驻状态：6 秒后自动让位。
    LaunchedEffect(readoutModel.gestureNote) {
        val note = readoutModel.gestureNote ?: return@LaunchedEffect
        delay(6_000)
        if (readoutModel.gestureNote == note) readoutModel.gestureNote = null
    }
    LaunchedEffect(aimLabel, lock) {
        readoutModel.aimLabel = aimLabel
        readoutModel.lock = lock
    }
    var sdrTransitioning by remember { mutableStateOf(false) }
    fun setSdrOnly(next: Boolean) {
        if (sdrOnly == next || sdrTransitioning) return
        sdrTransitioning = true
        // 规范不允许「整屏内容突然消失」：先 150ms 压黑，切换场景，再 300ms 淡出。
        // 直接 ON/OFF 会让星空和陈设像被瞬时删掉，是这版最像「半成品」的瞬间。
        scope.launch {
            try {
                repeat(6) { i ->
                    curtain = (i + 1) / 6f
                    kotlinx.coroutines.delay(25)
                }
                state.sdrOnly = next
                holder.setSceneVisible(!next)
                // 只看 SDR 时连观测站陈设一起收起，避免望远镜悬在纯黑里。
                equipment.setStationVisible(!next)
                starCardEntity?.enabled = !next && starCardModel.visible
                pointNameplateEntity?.enabled = !next && pointNameplateModel.visible
                if (next) {
                    demoRunning = false
                    readoutModel.modeNote = "只听 SDR：星空已收起，只留频谱。"
                } else {
                    readoutModel.modeNote = null
                }
                try {
                    // 进/出只听都把频谱窗口带到眼前：只听时它就是主画面，
                    // 退回星空后也留在旁边，避免丢失接收上下文。
                    navigator.openWindowContainer(
                        SPECTRUM_SPEC.id,
                        SPECTRUM_SPEC.tag,
                        Bundle(),
                    )
                    workbenchNote = null
                } catch (e: Exception) {
                    workbenchNote = FriendlyError.line(e.message ?: e.javaClass.simpleName, "切换只听模式失败")
                }
            } finally {
                repeat(10) { i ->
                    curtain = 1f - (i + 1) / 10f
                    kotlinx.coroutines.delay(30)
                }
                curtain = 0f
                sdrTransitioning = false
            }
        }
    }

    LaunchedEffect(autoSdrOnly, skyBuilt) {
        if (autoSdrOnly && skyBuilt) setSdrOnly(true)
    }
    LaunchedEffect(state.sdrOnly, skyBuilt) {
        // 从独立 SDR 窗口点「返回观测站」时，Stage 不在 setSdrOnly 的协程里，
        // 这里负责恢复场景；不重放黑场，因为窗口自己会关闭并重新露出星空。
        if (skyBuilt) {
            holder.setSceneVisible(!state.sdrOnly)
            equipment.setStationVisible(!state.sdrOnly)
        }
    }
    LaunchedEffect(headReadoutOn, sdrOnly, headAnchorEntity, headPanelEntity) {
        // 只听时只保留独立 SDR 窗口；舞台头锚 HUD 整条停用，避免重复和空底板。
        headAnchorEntity?.enabled = headReadoutOn && !sdrOnly
        headPanelEntity?.enabled = !sdrOnly
    }
    LaunchedEffect(curtain, curtainPanelEntity) {
        // 透明度为 0 并不等于系统 AttachmentPanel 的材质底板消失；
        // 巨大黑场面板会在视野下方留下圆角边缘。仅转场时启用实体。
        curtainPanelEntity?.enabled = curtain > 0.001f
    }
    LaunchedEffect(sdrOnly, starCardEntity, pointNameplateEntity) {
        if (sdrOnly) {
            starCardEntity?.enabled = false
            pointNameplateEntity?.enabled = false
        }
    }
    LaunchedEffect(tarotReading, tarotPanelEntity, sdrOnly) {
        // 没有牌就没有面板；只听 SDR 时星空收起，牌也一起收，不留一块黑底浮在空中。
        tarotPanelEntity?.enabled = tarotReading != null && !sdrOnly
    }

    // 面板收在有限角度内：跟随视线的读数只占下方一条，不铺满 FOV。
    // PICO 设计规范：12sp 只是最小可读字号；沉浸 HUD 要比平面窗口更大。
    // 高度按「实际会出现几行附加读数」算，避免叠行时被裁掉半句。
    val headExtraLines = listOfNotNull(
        readoutModel.problemLine,
        readoutModel.introLine,
        // 开场脚本属于叙事层：水印与那句文案同屏，读完就知道这是叙事不是预测。
        if (readoutModel.introLine != null) Tarot.WATERMARK else null,
        readoutModel.storyTarget,
        readoutModel.folkloreLine,
        readoutModel.linkLine,
        readoutModel.modeNote,
        readoutModel.gestureNote,
    ).size
    val headPanelSize = panelSize(
        820.dp,
        if (sdrOnly) 96.dp else (172.dp + 22.dp * headExtraLines),
    )
    val starPanelSize = panelSize(300.dp, 220.dp)
    // 星象牌：牌面正文 + 常驻水印 + 两个入口；放在视右侧，不挡正前方星空。
    val tarotPanelSize = panelSize(460.dp, 360.dp)
    // 牌面旁边带一条真实的过境下行：频点只来自过境目录，查不到就不写（spec §8.4）。
    // 正处过境窗口时标「正在过境」——同一频点，「现在能收」与「过会儿能收」不同。
    val tarotLinkHint = remember(
        gateway.nextPassName, gateway.nextPassDownlinkHz, gateway.passesStale,
        gateway.nextPassRiseUnix, gateway.nextPassTrack, nowUnix / 60,
    ) {
        LinkLine.passLink(
            gateway.nextPassName,
            gateway.nextPassDownlinkHz,
            gateway.passesStale,
            passRiseUnix = gateway.nextPassRiseUnix,
            passLosUnix = gateway.nextPassTrack.lastOrNull()?.unix ?: 0L,
            nowUnix = nowUnix,
        )
    }
    // 「指给旁边的人看」名牌沿用 point2 的紧凑尺寸，与上面两块各自独立。
    val pointPanelSize = panelSize(300.dp, 190.dp)
    val statusPanelSize = panelSize(320.dp, 72.dp)
    val reticlePanelSize = panelSize(20.dp, 20.dp)
    val curtainPanelSize = panelSize(2600.dp, 2600.dp)

    Box(modifier = Modifier.fillMaxSize()) {
        // 真正的相机锚定读数：AttachmentPanel + AnchorEntity(camera)。
        // 世界锚定的台面 UI 在抬头时会离开视野，这块面板会跟着头走。
        SpatialView(
            modifier = Modifier.fillMaxSize(),
            attachments = {
                AttachmentPanel(1, headPanelSize) {
                    PicoTheme {
                        ImmersiveHeadReadout(
                            clock = clock,
                            model = readoutModel,
                            sdrOnly = sdrOnly,
                            onToggleDisplay = { switchDisplayMode() },
                            onEnterSdrOnly = { setSdrOnly(true) },
                            onExitSdrOnly = { setSdrOnly(false) },
                            onOpenWorkbench = { openWorkbench() },
                            onFlipTarot = { flipTarot() },
                            onSkipIntro = { introElapsed = StoryBeats.TOTAL_SEC },
                            onOpenConsole = { hudExpanded = true },
                        )
                    }
                }
                // 星信息卡：挂在世界实体下，随选中星方向走，不再固定在窗口右侧。
                AttachmentPanel(2, starPanelSize) {
                    PicoTheme { ImmersiveStarCard(starCardModel) }
                }
                // 「指给旁边的人看」名牌：只需名称/高度/方位与保持状态。
                AttachmentPanel(3, pointPanelSize) {
                    PicoTheme { ImmersivePointNameplate(pointNameplateModel) }
                }
                AttachmentPanel(4, statusPanelSize) {
                    // 世界锚点未恢复时不显示一块空面板；站址/追踪状态
                    // 在工作台「系统」页查看，避免首屏出现无内容的大圆角底板。
                    if (stationStatus.startsWith("观测站：已加载")) {
                        PicoTheme {
                            Text(
                                "观测站已锚定",
                                style = UiType.Body,
                                color = UiTokens.TextSecondary,
                                maxLines = 1,
                            )
                        }
                    }
                }
                // 视线准星：相机锚定的一颗小点，头转到哪都在正中。
                AttachmentPanel(5, reticlePanelSize) {
                    PicoTheme {
                        if (!sdrOnly) {
                            Box(
                                Modifier.size(8.dp)
                                    .clip(RoundedCornerShape(999.dp))
                                    .background(UiTokens.Selected.copy(alpha = 0.85f)),
                            )
                        }
                    }
                }
                // 环境切换黑场：贴近相机的一块大面板，替代 Stage 硬切的白闪。
                AttachmentPanel(6, curtainPanelSize) {
                    Box(Modifier.fillMaxSize().background(Color.Black.copy(alpha = curtain)))
                }
                // 星象牌：只有翻开后有内容；关掉即让位给星空。
                AttachmentPanel(7, tarotPanelSize) {
                    PicoTheme {
                        ImmersiveTarotCard(
                            reading = tarotReading,
                            note = tarotNote,
                            honesty = readoutModel.storyHonesty,
                            linkHint = tarotLinkHint,
                            onAim = {
                                tarotReading?.takeIf { it.targetVisible }?.let {
                                    aimAtTarot(it.card.target)
                                }
                            },
                            onNext = {
                                tarotReading?.let {
                                    tarotReading = Tarot.next(tarotFingerprint(), it.card.id)
                                    tarotNote = null
                                }
                            },
                            onClose = {
                                tarotReading = null
                                tarotNote = null
                            },
                        )
                    }
                }
            },
            initial = { content, attachment ->
            try {
                holder.build(
                    content,
                    EquipmentLayout.stationGroundGlows(),
                    qaHideGround = state.qaHideGround,
                    qaGroundUv = state.qaGroundUv,
                )
            } catch (e: Exception) {
                android.util.Log.e("MBDSDR", "沉浸场景构建失败", e)
            }
            stationWithUi.bind(content, attachment.entity(4))
            equipment.attach(content)
            state.spatialAudio.bind(content, "沉浸天球", priority = 1)
            if (headAnchorEntity == null) {
                val anchor = AnchorEntity(AnchorTarget.createCameraTarget())
                attachment.entity(1)?.let { panel ->
                    panel.components.set(TransformComponent().apply {
                        // 相机系：-Z 朝前，Y 向下偏移，落在视线下方约 15°；
                        // 稍微拉远，缩小占角，避免遮挡抬头可见的星。
                        position = Vector3(0f, -0.44f, -1.05f)
                    })
                    anchor.addChild(panel)
                    headPanelEntity = panel
                    panel.enabled = !sdrOnly
                }
                attachment.entity(5)?.let { dot ->
                    dot.components.set(TransformComponent().apply {
                        position = Vector3(0f, 0f, -0.9f)
                    })
                    anchor.addChild(dot)
                }
                attachment.entity(6)?.let { shade ->
                    shade.components.set(TransformComponent().apply {
                        position = Vector3(0f, 0f, -0.75f)
                    })
                    anchor.addChild(shade)
                    curtainPanelEntity = shade
                    shade.enabled = curtain > 0.001f
                }
                content.addEntity(anchor)
                headAnchorEntity = anchor
            }
            if (starCardEntity == null) {
                val cardRoot = Entity()
                cardRoot.components.set(TransformComponent())
                cardRoot.enabled = false
                attachment.entity(2)?.let { panel ->
                    panel.components.set(TransformComponent())
                    cardRoot.addChild(panel)
                }
                content.addEntity(cardRoot)
                starCardEntity = cardRoot
            }
            if (pointNameplateEntity == null) {
                val plateRoot = Entity()
                plateRoot.components.set(TransformComponent())
                plateRoot.enabled = false
                attachment.entity(3)?.let { panel ->
                    panel.components.set(TransformComponent())
                    plateRoot.addChild(panel)
                }
                content.addEntity(plateRoot)
                pointNameplateEntity = plateRoot
            }
            if (tarotPanelEntity == null) {
                // 相机锚定：牌跟着视线走，但偏到右侧，不压住准星和主 HUD。
                val anchor = AnchorEntity(AnchorTarget.createCameraTarget())
                attachment.entity(7)?.let { panel ->
                    panel.components.set(TransformComponent().apply {
                        position = Vector3(0.52f, 0.02f, -1.15f)
                    })
                    anchor.addChild(panel)
                    tarotPanelEntity = panel
                    panel.enabled = false
                }
                content.addEntity(anchor)
            }
            skyBuilt = true
            },
        )

        // 控制台入口常驻在右上角：「收起」只能把 hudExpanded 置 false，
        // 没有入口就永远打不开整块控制台（退出沉浸/重播演示/取消锁定/站址/校准都在里面）。
        if (!hudExpanded) {
            ActionChip(
                text = "控制台",
                on = !WelcomeMemory.welcomeSeen,
                modifier = Modifier.align(Alignment.TopEnd).padding(20.dp),
                onClick = { hudExpanded = true },
            )
        }
        if (hudExpanded) {
        Text(
            text = stringResource(R.string.hud_title),
            modifier = Modifier.align(Alignment.TopStart).padding(20.dp),
            style = UiType.Title,
            color = UiTokens.TextPrimary,
        )
        // 这里是世界锚定的细节卡；核心读数已移到相机锚定面板，抬头也能读。
        Text(
            text = stationStatus + "\n" + trackingStatus + "\n" + commandStatus + "\n" + gestureStatus,
            modifier = Modifier.align(Alignment.TopEnd).padding(20.dp),
            style = UiType.Body,
            color = UiTokens.Honest,
        )
        Column(
            modifier = Modifier.align(Alignment.Center)
                .padding(top = 150.dp)
                .widthIn(max = 560.dp)
                .clip(RoundedCornerShape(18.dp))
                .background(UiTokens.PanelSoft)
                .padding(16.dp),
            horizontalAlignment = Alignment.Start,
        ) {
            Text(
                text = stringResource(R.string.hud_base_credit) + "\n" +
                    stringResource(R.string.hud_base_limits, siteName),
                style = UiType.Body,
                color = UiTokens.TextTertiary,
            )
            if (!baseReady) {
                // 失败必须与「还在解析」区分：不能让人一直等一个不会再出现的星表。
                BaseSky.loadFailure?.let { failure ->
                    Text(
                        text = stringResource(R.string.hud_base_failed, failure),
                        style = UiType.Body,
                        color = UiTokens.Danger,
                    )
                } ?: Text(
                    text = stringResource(R.string.hud_base_loading),
                    style = UiType.Body,
                    color = UiTokens.Honest,
                )
            }
            if (gateway.authorityClockText.isNotBlank()) {
                Text(
                    text = gateway.authorityClockText,
                    style = UiType.Body,
                    color = UiTokens.TextTertiary,
                )
            }
            if (gateway.weatherText.isNotBlank()) {
                Text(
                    text = gateway.weatherText,
                    style = UiType.Body,
                    color = UiTokens.TextTertiary,
                )
            }
            if (gateway.stargazingText.isNotBlank()) {
                val stale = if (gateway.panoramaStale) {
                    GatewayFormat.STALE_OFFLINE_TAG
                } else {
                    ""
                }
                Text(
                    text = stringResource(
                        R.string.hud_conditions, gateway.stargazingText) + stale,
                    style = UiType.Body,
                    color = UiTokens.TextTertiary,
                )
            }
            if (gateway.tonightText.isNotBlank()) {
                Text(
                    text = stringResource(
                        if (clock.unix == 1796304600L) R.string.hud_tonight_demo else R.string.hud_tonight,
                        gateway.tonightText,
                    ),
                    style = UiType.Body,
                    color = UiTokens.TextTertiary,
                )
            }
            val visiblePlanets = planetAltAz.filter { it.second >= 0.0 }
            val sunAngDeg = SolarSystem.sunAngularDiameterDeg(nowUnix)
            val moonAngDeg = SolarSystem.moonAngularDiameterDeg(nowUnix)
            val planetAng = visiblePlanets.joinToString(" · ") {
                val d = SolarSystem.angularDiameterDeg(it.first, nowUnix)
                val text = if (d >= 0.1) {
                    String.format(java.util.Locale.US, "%.2f°", d)
                } else {
                    String.format(java.util.Locale.US, "%.1f″", d * 3600.0)
                }
                "${it.first.zh} $text"
            }
            Text(
                text = stringResource(
                    R.string.hud_angular,
                    String.format(java.util.Locale.US, "%.2f°", sunAngDeg),
                    String.format(java.util.Locale.US, "%.2f°", moonAngDeg),
                    if (planetAng.isNotEmpty()) {
                        stringResource(R.string.hud_angular_planets, planetAng)
                    } else {
                        ""
                    },
                ),
                style = UiType.Body,
                color = UiTokens.StatusSoft,
            )
            Text(
                text = stringResource(R.string.hud_angular_note),
                style = UiType.Body,
                color = UiTokens.Honest,
            )
            if (state.taskSourceLabel.isNotBlank()) {
                Text(
                    text = "任务数据：${state.taskSourceLabel}",
                    style = UiType.Body,
                    color = UiTokens.Honest,
                )
            }
            if (bundleSite?.latDeg == null && gwSite == null && localSite == null) {
                // 站址文案必须跟天球实际用的站址一致：从 sites[siteIdx] 现取名称与坐标，
                // 不再写死 0,0 假装天球按 0,0 算。
                // 站址可以在 HUD 里循环切换示例 A/B/C；文案必须跟着实际用的那个走，
                // 不能写死 0,0——否则用户切到示例站点 A 后读到的是假的站名。
                val s = sites[siteIdx]
                Text(
                    text = stringResource(
                        R.string.hud_site_example,
                        s.third,
                        String.format(java.util.Locale.US, "%.2f, %.2f", s.first, s.second),
                    ),
                    style = UiType.Body,
                    color = UiTokens.Honest,
                )
            }
            readoutModel.storyHonesty?.takeIf { it.isNotBlank() }?.let {
                Text(text = it, style = UiType.Body, color = UiTokens.Honest)
            }
        }
        }

        // 旧的屏幕底部视线坞与相机 HUD 重复，且在 Stage 截图中出现底板残留。
        // 默认不绘制；高级控制台仅在 QA/显式状态 hudExpanded=true 时展开。

        // 锁定后详情卡跟着锁定目标走，不再被手上的晃动带跑。
        // 按钮收进跟随视线中心的浮层：不再贴在台面最下边缘，避免低头/走位后
        // 按钮落在视野外。Stage 内容本身是否世界锚定由系统决定，真机仍需复核。
        if (hudExpanded) {
        Column(
            // 控制坞贴底：中心视野留给星空，不再压一条宽面板在视线中央。
            modifier = Modifier.align(Alignment.BottomCenter)
                .padding(bottom = 18.dp)
                .widthIn(max = 820.dp)
                .heightIn(max = 220.dp)
                .clip(RoundedCornerShape(18.dp))
                .background(UiTokens.PanelDock)
                .verticalScroll(rememberScrollState())
                .padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(text = "控制台", style = UiType.Value, color = UiTokens.TextPrimary)
                Text(
                    text = " 头转向哪，手一指就是哪",
                    style = UiType.Caption,
                    color = UiTokens.TextMuted,
                )
                Box(Modifier.weight(1f))
                ActionChip(text = "收起", on = true, onClick = { hudExpanded = false })
            }
            Hairline()
            Text(
                // 手势不是唯一路径，但必须先被人看见；这条守则在控制台常驻。
                text = "手势：捏合 翻牌/确认 · 张开手掌 工作台 · 左右挥手 下一站/下一张 · " +
                    "双手捧合 浪漫模式 · 指向停留 锁定星",
                style = UiType.Micro,
                color = UiTokens.TextMuted,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(text = stringResource(if (running) R.string.btn_pause else R.string.btn_continue), on = !running, onClick = { running = !running })
                Pill(text = stringResource(R.string.btn_now), onClick = {
                    clock.unix = System.currentTimeMillis() / 1000; rate = 1; running = true
                    clearTour()
                })
                Pill(text = stringResource(R.string.btn_rate, rate), onClick = {
                    rate = when (rate) { 1 -> 60; 60 -> 600; 600 -> 3600; 3600 -> -60; else -> 1 }
                    // 时间倍率一改，导览的「此刻」就变了；清空重算，不指旧位置。
                    clearTour()
                })
                Pill(text = stringResource(R.string.btn_reset), onClick = {
                    clock.unix = System.currentTimeMillis() / 1000; rate = 1; running = true
                    aimAz = 180.0; aimAlt = 30.0; lines = true; labels = true; siteIdx = 0
                    followHand = true; clearTour()
                })
                Pill(text = stringResource(R.string.btn_random_night), onClick = {
                    followHand = false
                    clearTour()
                    clock.unix = System.currentTimeMillis() / 1000 - (Math.random() * 6 * 3600).toLong()
                    val n = BaseSky.namedZh.keys.toList().let { it[(Math.random() * it.size).toInt()] }
                    BaseSky.namedAltAz(n, lat, lon, nowUnix)?.let {
                        aimAz = it.second; aimAlt = it.first.coerceIn(5.0, 85.0)
                    }
                })
                Pill(text = "演示", on = demoRunning, onClick = { demoRunning = true })
                // 星象牌入口在控制台里也留一份：手势/主 HUD 之外还有冗余路径（判据 23）。
                Pill(text = "星象牌", on = tarotReading != null, onClick = { flipTarot() })
                // 民俗层：默认关；开启后 HUD 常驻「民俗层已开启」，只做文化映射。
                Pill(
                    text = if (folkloreOn) "民俗层·开" else "民俗层·关",
                    on = folkloreOn,
                    onClick = {
                        folkloreOn = !folkloreOn
                        FolkloreStore.save(context, folkloreOn)
                    },
                )
                Pill(text = stringResource(if (tour.isEmpty()) R.string.btn_tour else R.string.btn_next_stop), onClick = {
                    if (tour.isEmpty()) {
                        val stops = SkyTour.tonight(nowUnix, lat, lon)
                        if (stops.isEmpty()) {
                            tourNote = "没生成导览：这一刻没有地平线以上的亮目标。" +
                                "现在可等时间推进、换一个站址，或直接手动指向。"
                        } else {
                            tour = stops
                            tourIndex = 0
                            applyTourStop(stops, 0)
                        }
                    } else {
                        tourIndex = (tourIndex + 1) % tour.size
                        applyTourStop(tour, tourIndex)
                    }
                })
                Pill(text = stringResource(R.string.btn_exit_immersive), onClick = { exitImmersive() })
                // Full Space 可与 WindowContainer 并存：任务窗口在沉浸里也能打开/复用。
                Pill(text = "任务", onClick = {
                    try {
                        navigator.openWindowContainer(TASK_SPEC.id, TASK_SPEC.tag, Bundle())
                        workbenchNote = null
                    } catch (e: Exception) {
                        workbenchNote = FriendlyError.line(e.message ?: e.javaClass.simpleName, "打开任务窗口失败")
                    }
                })
                // Stage + Window 混合：只想要 SDR 的人，不必进工作台。
                Pill(text = "SDR", onClick = {
                    try {
                        navigator.openWindowContainer(SPECTRUM_SPEC.id, SPECTRUM_SPEC.tag, Bundle())
                        workbenchNote = null
                    } catch (e: Exception) {
                        workbenchNote = FriendlyError.line(e.message ?: e.javaClass.simpleName, "打开 SDR 窗口失败")
                    }
                })
                // 只听：藏起星空与设备，只留 SDR 窗口；再点一次回到星空。
                Pill(
                    text = if (sdrOnly) "只听·开" else "只听",
                    on = sdrOnly,
                    onClick = { setSdrOnly(!sdrOnly) },
                )
                Pill(text = stringResource(R.string.btn_workbench), onClick = {
                    // 工作台是 DSL 注册的普通 WindowContainer，和 Stage 并存；
                    // 不再 startActivity(LaunchActivity)——Stage 作为 MAIN 时
                    // SDK 不会注册 "Default"，那条路会直接崩。
                    openWorkbench()
                })
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(text = stringResource(R.string.btn_lines), on = lines, onClick = { lines = !lines })
                Pill(text = stringResource(R.string.btn_stars), on = labels, onClick = { labels = !labels })
                Pill(text = stringResource(if (followHand) R.string.btn_hand_on else R.string.btn_hand_off), on = followHand,
                    onClick = {
                        followHand = !followHand
                        if (followHand) releaseTour()
                    })
                Pill(
                    text = stringResource(
                        if (headReadoutOn) R.string.btn_head_readout_on
                        else R.string.btn_head_readout_off,
                    ),
                    on = headReadoutOn,
                    onClick = { headReadoutOn = !headReadoutOn },
                )
                // 指向镜跟着选中/锁定星走；这里只切换模型，不代替锁定。
                Pill(
                    text = if (pointerModel == "astronomical-telescope") "指向镜·望远镜" else "指向镜·八木",
                    on = focusStarName != null,
                    onClick = {
                        pointerModel = if (pointerModel == "astronomical-telescope") {
                            "yagi-antenna"
                        } else {
                            "astronomical-telescope"
                        }
                    },
                )
                if (lock == null) {
                    Pill(text = stringResource(R.string.btn_lock_aim), onClick = {
                        val target = resolveLockTarget(
                            effectiveAz, effectiveAlt, nowUnix, lat, lon, "手动锁定",
                        )
                        if (target == null) {
                            aimNote = "没锁定：当前方向 4° 内没有命名星/行星。" +
                                "现在可继续用手指向目标（保持 1.2 秒自动锁定），" +
                                "或用「方位/高度」微调后再点「锁定指向」。"
                        } else {
                            lock = target
                            aimNote = "已锁定：${target.label}。" +
                                "环标在天球上；点「取消锁定」恢复自由指向。"
                        }
                    })
                } else {
                    Pill(text = stringResource(R.string.btn_unlock_aim), on = true, onClick = {
                        val previous = lock
                        lock = null
                        autoLockSuppressed = previous?.key
                        aimNote = "已取消锁定：${previous?.label ?: "目标"}。" +
                            "现在可继续自由指向，或点「锁定指向」重新锁定。"
                    })
                }
                Pill(text = stringResource(R.string.btn_site, siteName), onClick = { siteIdx = (siteIdx + 1) % sites.size })
                if (gateway.paired || gateway.fusedAzDeg != null) {
                    Pill(text = stringResource(R.string.btn_point_phone), onClick = {
                        val target = GatewayFormat.fusedAimTarget(gateway, nowUnix)
                        if (target == null) {
                            aimNote = GatewayFormat.fuseAimFailure(gateway, nowUnix)
                        } else {
                            followHand = false
                            followPass = false
                            clearTour()
                            aimAz = target.first
                            aimAlt = target.second.coerceIn(0.0, 89.0)
                            val locked = resolveLockTarget(
                                target.first, target.second, nowUnix, lat, lon, "手机指向",
                            )
                            lock = locked
                            val pose = "方位 " +
                                String.format(java.util.Locale.US, "%.1f", target.first) +
                                "° · 高度 " +
                                String.format(java.util.Locale.US, "%.1f", target.second) + "°"
                            aimNote = if (locked != null) {
                                "已按手机融合位姿瞄准并锁定：${locked.label}（$pose）。" +
                                    "环标在天球上；点「取消锁定」恢复自由指向。"
                            } else {
                                "已按手机融合位姿瞄准：$pose。" +
                                    "4° 内没有命名星/行星，未锁定；可继续用手机/步进微调。"
                            }
                        }
                    })
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(text = stringResource(R.string.btn_az_minus), onClick = {
                    followHand = false; releaseTour()
                    aimAz = ((aimAz - 10) % 360 + 360) % 360
                })
                Pill(text = stringResource(R.string.btn_az_plus), onClick = {
                    followHand = false; releaseTour(); aimAz = (aimAz + 10) % 360
                })
                Pill(text = stringResource(R.string.btn_alt_minus), onClick = {
                    followHand = false; releaseTour()
                    aimAlt = (aimAlt - 5).coerceIn(0.0, 89.0)
                })
                Pill(text = stringResource(R.string.btn_alt_plus), onClick = {
                    followHand = false; releaseTour()
                    aimAlt = (aimAlt + 5).coerceIn(0.0, 89.0)
                })
            }
            // 指向校准：用右手食指指向已知真方位后确认；校准值随站址/时间失效。
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(
                    text = "校准·北极星",
                    on = calibrationStatus == CalibrationStatus.VALID,
                    onClick = { calibrateToPolaris() },
                )
                Pill(
                    text = "校准·正北",
                    on = calibrationStatus == CalibrationStatus.VALID,
                    onClick = { calibrateToNorth() },
                )
                Pill(text = "清除校准", onClick = { clearPointingCalibration() })
            }
            Text(
                text = calibrationText,
                style = UiType.Body,
                color = if (calibrationStatus == CalibrationStatus.VALID) {
                    UiTokens.Status
                } else {
                    UiTokens.Honest
                },
            )
            calNote?.let {
                Text(
                    text = it,
                    style = UiType.Body,
                    color = UiTokens.Honest,
                )
            }
            Text(
                text = stringResource(
                    R.string.hud_aim,
                    stringResource(
                        if (followHand && handAimUi != null) R.string.hud_aim_hand else R.string.hud_aim_hud,
                    ),
                    Math.round(effectiveAz).toInt(),
                    Math.round(effectiveAlt).toInt(),
                    aimLabel,
                ),
                style = UiType.Body,
                color = UiTokens.Selected,
            )
            if (!headReadoutOn) {
                Text(
                    text = "视线读数已关：核心状态暂不显示。" +
                        "现在可点「视线读数 开」恢复相机锚定面板。",
                    style = UiType.Body,
                    color = UiTokens.Honest,
                )
            }
            pointTarget?.let { target ->
                Text(
                    text = "指向：${target.name} · 高度 " +
                        String.format(Locale.US, "%.1f", target.altDeg) + "° · 方位 " +
                        String.format(Locale.US, "%.1f", target.azDeg) + "°" +
                        if (pointHeld) " · 松手保持 3 秒（旁人可看）" else " · 指向中",
                    style = UiType.Body,
                    color = UiTokens.Selected,
                )
            } ?: run {
                val reasonText = when (pointReason) {
                    IdleReason.NO_TARGET -> "指向 4° 内没有命名星/行星/卫星"
                    IdleReason.BELOW_HORIZON -> "指向地平线以下，不算看天上"
                    IdleReason.AMBIGUOUS -> "两个目标太近，分不清指哪一个"
                    IdleReason.INPUT_UNAVAILABLE -> "手部输入暂不可用"
                    IdleReason.HOLD_EXPIRED, IdleReason.NONE, null -> null
                }
                if (reasonText != null && followHand) {
                    Text(
                        text = "指向未命中：$reasonText",
                        style = UiType.Body,
                        color = UiTokens.Honest,
                    )
                }
            }
            pointMarkerJson?.let {
                Text(
                    text = "共享标记已序列化（${it.length} 字符）· $pointMarkerStatus",
                    style = UiType.Body,
                    color = UiTokens.TextTertiary,
                )
            }
            lock?.let {
                Text(
                    text = "已锁定：${it.label}（${it.source}）· 点「取消锁定」恢复自由指向",
                    style = UiType.Body,
                    color = UiTokens.Selected,
                )
            }
            aimNote?.let {
                Text(
                    text = it,
                    style = UiType.Body,
                    color = UiTokens.Honest,
                )
            }
            pointerError?.let {
                Text(
                    text = it,
                    style = UiType.Body,
                    color = PicoTheme.colorScheme.error,
                )
            }
            workbenchNote?.let {
                Text(
                    text = it,
                    style = UiType.Body,
                    color = UiTokens.Honest,
                )
            }
            tourNote?.let {
                Text(
                    text = it,
                    style = UiType.Body,
                    color = UiTokens.Status,
                )
            }
            Text(
                text = stringResource(R.string.hud_hand_tracking, handStatus),
                style = UiType.Body,
                color = UiTokens.TextTertiary,
            )
            val nextPass = state.gatewaySnapshot
            if (nextPass.nextPassName.isNotBlank() && nextPass.nextPassRiseAzDeg != null) {
                val passUtc = DateTimeFormatter.ofPattern("HH:mm")
                    .withZone(ZoneOffset.UTC)
                    .format(Instant.ofEpochSecond(nextPass.nextPassRiseUnix))
                val downlinkHz = nextPass.nextPassDownlinkHz
                // 多链路星没有单一下行：用户在工作台挑了哪条，就按那条算多普勒
                // （与 SDR 面板共用同一个基准函数）。挑的那条不属于这条过境时
                // `pickedLinkHzFor` 返回 null——有数比没数更危险。
                val pickedHz = PassActions.pickedLinkHzFor(
                    state.pickedLinkPassName, nextPass.nextPassName,
                    state.pickedLinkHz)
                val dopplerBase = PassActions.dopplerBaseHz(downlinkHz, pickedHz)
                // 与 SDR 面板的「本星链路」同一份映射：SSTV → SSTV 图像；
                // 未知模式仍原样显示，不按默认解调猜。
                val linkTitle = LinkModeHint
                    .forMode(nextPass.nextPassDownlinkMode)?.title
                val downlink = downlinkHz?.let { hz ->
                    " · 下行 " + String.format("%.3f", hz / 1e6) + " MHz" +
                        if (nextPass.nextPassDownlinkMode.isNotBlank()) {
                            "（${linkTitle ?: nextPass.nextPassDownlinkMode}）"
                        } else {
                            ""
                        }
                } ?: pickedHz?.let { hz ->
                    // 挑过就写清是哪条，而不是继续说「未替你选」——那是自相矛盾。
                    " · 下行 " + String.format(java.util.Locale.US, "%.4f", hz / 1e6) +
                        " MHz（你挑的链路）"
                } ?: PassActions.downlinkUnpickedNote(nextPass.nextPassDownlinkCount)
                    ?.let { " · $it" }
                    ?: " · 下行频点缺测"
                val track = nextPass.nextPassTrack
                val current = PassTrack.pointAt(track, nowUnix)
                // 只在轨迹时间范围内报多普勒；范围外夹端点会误导成「此刻」的值。
                val doppler = if (track.size >= 2 &&
                    nowUnix >= track.first().unix && nowUnix <= track.last().unix
                ) {
                    dopplerBase?.let { PassTrack.dopplerHz(track, nowUnix, it) }
                } else {
                    null
                }
                val dopplerText = doppler?.let {
                    " · 多普勒 " + String.format(java.util.Locale.US, "%+.1f", it / 1000.0) +
                        " kHz（此刻）"
                } ?: ""
                val rowLabel = when (passPhase) {
                    PassTrack.Phase.AFTER -> "过境已结束"
                    PassTrack.Phase.LIVE -> "过境中"
                    else -> "下一过境"
                }
                val phaseText = if (passPhase == PassTrack.Phase.AFTER) {
                    " · 现在可回工作台「刷新过境」"
                } else ""
                Row(
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        text = "$rowLabel：${nextPass.nextPassName} $passUtc Z · 最高 " +
                            "${String.format("%.0f", nextPass.nextPassMaxAltDeg ?: 0.0)}° · " +
                            "AOS 方位 ${String.format("%.0f", nextPass.nextPassRiseAzDeg)}°" +
                            downlink + dopplerText + phaseText,
                        modifier = Modifier.weight(1f),
                        style = UiType.Body,
                        color = UiTokens.Status,
                    )
                    // 「下一过境」也带数据年龄：过境表可能是上一轮拉到的旧结果。
                    ImmersivePassFreshness(clock, nextPass)
                    Pill(text = stringResource(if (track.isEmpty()) R.string.btn_aim_aos else R.string.btn_aim_now), onClick = {
                        if (passPhase == PassTrack.Phase.AFTER) {
                            // 夹在最后一个点会让人以为「此刻还在那」，明确拒绝。
                            passNote = "没改瞄准：这条过境已结束。" +
                                "现在可回工作台「刷新过境」，或点「换过境」看下一颗。"
                        } else {
                            followHand = false
                            clearTour()
                            val point = current
                            if (point != null) {
                                aimAz = point.first
                                aimAlt = point.second.coerceIn(0.0, 89.0)
                            } else {
                                aimAz = nextPass.nextPassRiseAzDeg!!
                                aimAlt = 5.0
                            }
                        }
                    })
                    if (track.isNotEmpty()) {
                        Pill(
                            text = stringResource(if (followPass) R.string.btn_follow_on else R.string.btn_follow_off),
                            on = followPass,
                            onClick = {
                                if (!followPass && passPhase == PassTrack.Phase.AFTER) {
                                    passNote = "没继续跟随：这条过境已结束。" +
                                        "现在可回工作台「刷新过境」，或点「换过境」看下一颗。"
                                } else {
                                    followPass = !followPass
                                    followHand = false
                                    if (followPass) clearTour()
                                }
                            },
                        )
                    }
                    if (downlinkHz != null) {
                        Pill(text = stringResource(R.string.btn_open_sdr), onClick = {
                            state.sdrPresetMhz = downlinkHz / 1e6
                            state.sdrPresetMode =
                                nextPass.nextPassDownlinkMode.takeIf { it.isNotBlank() }
                            openWorkbench()
                        })
                    }
                    if (nextPass.passChoices.size > 1) {
                        Pill(
                            text = "换过境 ${nextPass.passChoiceIndex + 1}/" +
                                nextPass.passChoices.size,
                            onClick = {
                                // 换一颗卫星时先停掉「跟过境」，否则瞄准会跳回旧轨迹。
                                followPass = false
                                passNote = null
                                clearTour()
                                state.gateway.selectNextPass()
                                state.gatewaySnapshot = state.gateway.state
                            },
                        )
                    }
                }
                passNote?.let {
                    Text(
                        text = it,
                        style = UiType.Body,
                        color = UiTokens.Honest,
                    )
                }
                // 只在过境时间窗内且地平线以上报「此刻在天球上」；否则不写，
                // 不用夹住端点的旧位置冒充正在飞越。
                val satNow = PassTrack.visiblePoint(track, nowUnix)
                if (satNow != null) {
                    val remainMin = ((track.last().unix - nowUnix) / 60).coerceAtLeast(0)
                    Text(
                        text = "${nextPass.nextPassName} 此刻在天球上：方位 " +
                            String.format(java.util.Locale.US, "%.0f", satNow.first) + "° · 高度 " +
                            String.format(java.util.Locale.US, "%.0f", satNow.second) + "°" +
                            " · 约 $remainMin 分钟后飞出 · 轨迹插值（亮青点+虚线弧）",
                        style = UiType.Body,
                        color = UiTokens.StatusSoft,
                    )
                }
            }
        }
        }
    }
}

/** 「下一过境」的数据年龄：每秒只重组这个叶子，过境表可能是上一轮拉到的。 */
@Composable
private fun ImmersivePassFreshness(clock: ImmersiveClock, state: GatewayUiState) {
    val unix = clock.unix
    val stale = state.passesStale ||
        (state.passesUpdatedUnix > 0L &&
            unix - state.passesUpdatedUnix > GatewayController.PASSES_TTL_SEC)
    val freshness = GatewayFormat.freshnessSuffix(
        unix,
        state.passesUpdatedUnix,
        GatewayController.PASSES_TTL_SEC,
        state.passesStale,
    ).removePrefix(" · ")
    // 「数据几秒前」讲的是拉取时间；预报准不准还看 TLE 多旧——两件事都写，
    // 陈旧结果不谈年龄（旧列表的 TLE 龄不代表现在这份）。
    val tleAge = if (!stale) PassActions.tleAgeCaption(state.tleAgeHours) else null
    Text(
        text = if (tleAge == null) freshness else "$freshness · $tleAge",
        style = UiType.Body,
        color = if (stale) UiTokens.Honest else UiTokens.TextTertiary,
    )
}

/**
 * 相机锚定读数面板的数据源：面板由独立 ComposeView 渲染，
 * 这里用 Compose 状态把站址/SDR/锁定目标同步进去，避免捕获一次性旧值。
 */
/**
 * 手势采样用的相机位置（Stage 坐标，米）。
 *
 * PICO Stage 原点在游玩区地面中心，站立/坐姿眼高约 1.5 m；这里只用它判
 * 「掌心法线是否朝向观察者」，不参与指向与测距。**真机需复核**：若用户
 * 长期远离原点坐姿使用，这个近似会有偏差；偏差只会影响「张开手掌」
 * 这一个开关类手势，不会影响捏合/挥手/捧合。
 */
private val GESTURE_CAMERA_STAGE = Vec3(0f, 1.5f, 0f)

/** 从一帧手部姿态取识别器需要的关键关节；缺任何一个就返回 null（不猜位置）。 */
private fun handPointsOf(pose: HandPose): HandPoints? {
    fun vec(index: HandJoint.Index): Vec3? = runCatching {
        pose.joint(index).position
    }.getOrNull()?.let { Vec3(it.x, it.y, it.z) }

    val wrist = vec(HandJoint.Index.WRIST) ?: return null
    val palm = vec(HandJoint.Index.PALM) ?: return null
    val indexTip = vec(HandJoint.Index.INDEX_TIP) ?: return null
    val thumbTip = vec(HandJoint.Index.THUMB_TIP) ?: return null
    val middleTip = vec(HandJoint.Index.MIDDLE_TIP) ?: return null
    val indexBase = vec(HandJoint.Index.INDEX_METACARPAL) ?: return null
    val littleBase = vec(HandJoint.Index.LITTLE_METACARPAL) ?: return null
    return HandPoints(
        wrist = wrist,
        palm = palm,
        indexTip = indexTip,
        thumbTip = thumbTip,
        middleTip = middleTip,
        indexMetacarpal = indexBase,
        littleMetacarpal = littleBase,
    )
}

private class ImmersiveReadoutModel {
    var synced by mutableStateOf(false)
    var siteName by mutableStateOf("—")
    var lat by mutableStateOf(0.0)
    var lon by mutableStateOf(0.0)
    var sdrLine by mutableStateOf("SDR：状态读取中…")
    /** 紧凑 HUD 的 SDR 段：在收报频率，闲置报下一条过境；由 LinkLine 统一措辞。 */
    var sdrSegment by mutableStateOf("闲置")
    var baseReady by mutableStateOf(false)
    var aimLabel by mutableStateOf("")
    var lock by mutableStateOf<ImmersiveLock?>(null)
    /** 选中星在视野外时的转向指引；视野内为 null。 */
    var targetHint by mutableStateOf<String?>(null)
    /** 当前显示模式：HUD 必须如实显示「透视」还是「纯 VR」。 */
    var displayMode by mutableStateOf(SkyDisplayMode.DEFAULT)
    /** 平台皇冠键的当前沉浸度（0..100）；-1 表示宿主没提供。 */
    var crownPercent by mutableStateOf(-1)
    /** 只在刚拧过皇冠键的两三秒内显示沉浸度，不常驻占着 HUD。 */
    var crownHint by mutableStateOf(false)
    var modeNote by mutableStateOf<String?>(null)
    /**
     * 全局错误（档案/回放/加载）在沉浸 HUD 的投影。
     *
     * 沉浸模式是默认入口；错误只在工作台显示，等于默认路径上看不到原因
     * （spec §6 判据 16 的欠账）。这里只做投影，不在这里改错误本身。
     */
    var problemLine by mutableStateOf<String?>(null)
    /** 「今夜」一行（月相/照亮/可见行星）；由事实层直接生成，缺测写未知。 */
    var storyLine by mutableStateOf<String?>(null)
    /** 当前锁定目标的叙事行；没锁定就没有这一行。 */
    var storyTarget by mutableStateOf<String?>(null)
    /** 缺测清单；常驻但只在有缺项时非空，HUD 与星象牌都读同一份。 */
    var storyHonesty by mutableStateOf<String?>(null)
    /** 首戴 3 分钟脚本的当前一句；开场结束或用户跳过后为 null。 */
    var introLine by mutableStateOf<String?>(null)
    /** 民俗层摘要（含常驻标注）；关闭时为 null，HUD 不出现任何民俗字样。 */
    var folkloreLine by mutableStateOf<String?>(null)
    /**
     * 链路一行（SDR/GNSS/租约）：来自桌面 `/status` 的硬件段，不含站址坐标。
     * 未配对时也写「GNSS 状态不可读」，不让缺失被误读成「一切正常」。
     */
    var linkLine by mutableStateOf<String?>(null)
    /** 手势动作的瞬时回执；6 秒后自动消失，不与常驻读数抢位置。 */
    var gestureNote by mutableStateOf<String?>(null)
}

/** 星信息卡的数据模型：世界锚定面板只读这些字段，避免面板自己算天球。 */
private class ImmersiveStarCardModel {
    var visible by mutableStateOf(false)
    var title by mutableStateOf("")
    var subtitle by mutableStateOf("")
    var magnitude by mutableStateOf("—")
    var distance by mutableStateOf("—")
    var spectral by mutableStateOf("—")
    var note by mutableStateOf("")
}

/** 「指给旁边的人看」名牌：名称、高度/方位、保持状态与共享标记状态。 */
private class ImmersivePointNameplateModel {
    var visible by mutableStateOf(false)
    var title by mutableStateOf("")
    var positionText by mutableStateOf("")
    var stateText by mutableStateOf("")
    var markerText by mutableStateOf("")
}

/**
 * 目标相对当前朝向的转向指引。沉浸模式没有固定 FOV，用 25°/20° 的近似阈值：
 * 超过就提示，未超过不打扰。方位角差归一化到 [-180, 180]。
 */
private fun focusHint(
    targetAzDeg: Double?,
    targetAltDeg: Double?,
    aimAzDeg: Double,
    aimAltDeg: Double,
): String? {
    if (targetAzDeg == null || targetAltDeg == null) return null
    if (!targetAzDeg.isFinite() || !targetAltDeg.isFinite() || targetAltDeg < 0.0) {
        return "目标在地平线以下，当前看不到"
    }
    val dAz = (targetAzDeg - aimAzDeg + 540.0) % 360.0 - 180.0
    val dAlt = targetAltDeg - aimAltDeg
    if (Math.abs(dAz) <= 25.0 && Math.abs(dAlt) <= 20.0) return null
    val horizontal = when {
        dAz > 8.0 -> "右侧"
        dAz < -8.0 -> "左侧"
        else -> ""
    }
    val vertical = when {
        dAlt > 8.0 -> "上方"
        dAlt < -8.0 -> "下方"
        else -> ""
    }
    val where = (horizontal + vertical).ifBlank { "附近" }
    return "目标在${where}约 ${Math.abs(dAz).toInt()}° / ${Math.abs(dAlt).toInt()}°；" +
        "转头朝向方位 ${Math.round(targetAzDeg)}°、高度 ${Math.round(targetAltDeg)}°"
}

/** 「指向即选」锁定的目标；存名字，方位/高度按当前分钟重算。 */
private data class ImmersiveLock(
    val label: String,
    val starName: String? = null,
    val bodyId: String? = null,
    val source: String,
    val atUnix: Long,
) {
    val key: String
        get() = starName?.let { "star:$it" }
            ?: bodyId?.let { "body:$it" }
            ?: "label:$label"
}

/** 锁定目标的当前 alt/az；星表/行星都按给定时刻重算，不拿锁定时那一刻冒充现在。 */
private fun lockAltAz(
    lock: ImmersiveLock,
    unix: Long,
    lat: Double,
    lon: Double,
): Pair<Double, Double>? {
    lock.starName?.let { return BaseSky.namedAltAz(it, lat, lon, unix) }
    val id = lock.bodyId ?: return null
    val raDec = when (id) {
        "sun" -> SolarSystem.sunRaDec(unix)
        "moon" -> SolarSystem.moonRaDec(unix)
        else -> SolarSystem.planets(unix).firstOrNull { it.id == id }
            ?.let { it.raDeg to it.decDeg } ?: return null
    }
    return BaseSky.altAz(raDec.first, raDec.second, lat, lon, unix)
}

/**
 * 星象牌的指向键 → 此刻的真实方位/高度。
 *
 * `body:<id>` 走太阳系星历，`star:<星表中文名>` 走星表；任何一步缺测都返回 null，
 * 调用方据此说「指不到」，不拿别的目标的位置顶替。
 */
private fun tarotAimAltAz(
    key: String,
    unix: Long,
    lat: Double,
    lon: Double,
): Pair<Double, Double>? {
    val kind = key.substringBefore(':')
    val name = key.substringAfter(':')
    if (kind == "body") {
        val raDec = when (name) {
            "sun" -> SolarSystem.sunRaDec(unix)
            "moon" -> SolarSystem.moonRaDec(unix)
            else -> SolarSystem.planets(unix).firstOrNull { it.id == name }
                ?.let { it.raDeg to it.decDeg } ?: return null
        }
        return BaseSky.altAz(raDec.first, raDec.second, lat, lon, unix)
    }
    // 星表里按拉丁名索引；中文名先查回拉丁名，查不到再按原样试一次。
    val latin = BaseSky.namedZh[name] ?: name
    return BaseSky.namedAltAz(latin, lat, lon, unix)
}

/** 当前瞄准方向能锁定的命名星/行星；4° 内没有就返回 null，不硬凑。 */
private fun resolveLockTarget(
    azDeg: Double,
    altDeg: Double,
    unix: Long,
    lat: Double,
    lon: Double,
    source: String,
): ImmersiveLock? {
    val eq = SkyOrientation.eqFromWorld(SkyOrientation.worldDir(azDeg, altDeg), unix, lat, lon)
    val body = SolarSystem.nearestBody(eq.first, eq.second, unix, 4.0)
    if (body != null) {
        val kind = when (body.id) {
            "sun" -> "太阳"
            "moon" -> "月亮"
            else -> "行星"
        }
        return ImmersiveLock(
            label = "${body.zh}（$kind）",
            bodyId = body.id,
            source = source,
            atUnix = unix,
        )
    }
    val star = BaseSky.nearestNamed(eq.first, eq.second, 4.0) ?: return null
    return ImmersiveLock(
        label = BaseSky.namedInfo[star]?.zh ?: star,
        starName = star,
        source = source,
        atUnix = unix,
    )
}

/** 锁定目标的一行详情：星表给星等/距离/光谱，行星给视直径。 */
private fun lockDetailText(lock: ImmersiveLock, unix: Long): String? {
    lock.starName?.let { name ->
        val info = BaseSky.namedInfo[name] ?: return null
        val parts = ArrayList<String>()
        BaseSky.starConstellation[name]?.let { base ->
            BaseSky.constellationZh[base]?.let { parts += it }
        }
        info.mag?.let { parts += "视星等 " + String.format(java.util.Locale.US, "%.2f", it) }
        info.ly?.let { parts += "距离 " + String.format(java.util.Locale.US, "%.1f", it) + " 光年" }
        info.sp?.let { parts += "光谱 $it" }
        return parts.joinToString(" · ").ifBlank { null }
    }
    val id = lock.bodyId ?: return null
    val diameter = when (id) {
        "sun" -> SolarSystem.sunAngularDiameterDeg(unix)
        "moon" -> SolarSystem.moonAngularDiameterDeg(unix)
        else -> SolarSystem.planets(unix).firstOrNull { it.id == id }
            ?.let { SolarSystem.angularDiameterDeg(it, unix) }
    } ?: return null
    return if (diameter >= 0.1) {
        String.format(java.util.Locale.US, "视直径 %.2f°", diameter)
    } else {
        String.format(java.util.Locale.US, "视直径 %.1f″", diameter * 3600.0)
    }
}

/**
 * HUD 头部的小胶囊入口：视觉上仍是紧凑的 StatusChip，
 * 但命中区补到 48dp，并在按下时给一层很淡的药丸底色。
 */
@Composable
private fun HudPill(
    text: String,
    tone: Color,
    onClick: () -> Unit,
) {
    val interaction = remember { MutableInteractionSource() }
    val pressed by interaction.collectIsPressedAsState()
    Box(
        modifier = Modifier
            .defaultMinSize(minWidth = 76.dp, minHeight = 56.dp)
            .clip(RoundedCornerShape(16.dp))
            .background(if (pressed) UiTokens.SelectedPressed else UiTokens.NeutralTrack)
            .clickable(
                interactionSource = interaction,
                indication = null,
                onClick = onClick,
            ),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = text,
            style = UiType.Body,
            color = tone,
            maxLines = 1,
        )
    }
}

/**
 * 相机锚定的紧凑核心读数：跟着头走，抬头看星时仍在视野下方。
 * 这是「读数跟随视线」在 Full Space 里能真做对的方式；
 * 世界锚定的台面 UI 只能当细节卡，不能保证抬头可读。
 */
@Composable
private fun ImmersiveHeadReadout(
    clock: ImmersiveClock,
    model: ImmersiveReadoutModel,
    sdrOnly: Boolean,
    onToggleDisplay: () -> Unit,
    onEnterSdrOnly: () -> Unit,
    onExitSdrOnly: () -> Unit,
    onOpenWorkbench: () -> Unit,
    onFlipTarot: () -> Unit,
    onSkipIntro: () -> Unit,
    onOpenConsole: () -> Unit,
) {
    if (sdrOnly) {
        Row(
            modifier = Modifier.fillMaxSize()
                .clip(RoundedCornerShape(16.dp))
                .background(Brush.verticalGradient(listOf(UiTokens.PanelTop, UiTokens.PanelBottom)))
                .border(1.dp, UiTokens.Hairline, RoundedCornerShape(16.dp))
                .padding(horizontal = 16.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            Column(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                Text(
                    text = "只听 SDR · 星空已收起",
                    style = UiType.Value,
                    color = UiTokens.TextPrimary,
                    maxLines = 1,
                )
                // 只剩 SDR 时，这一条就是用户唯一的状态来源：
                // 中心频率、模式、回放还是实时，必须仍然看得见。
                Text(
                    text = model.sdrLine,
                    style = UiType.Micro,
                    color = UiTokens.TextTertiary,
                    maxLines = 1,
                )
            }
            // 提示里写着「在工作台开始接收」，就必须给一个能直接去工作台的按钮，
            // 否则用户只能退出只听模式才能继续，等于把 SDR 模式做成死路。
            ActionChip(text = "工作台", on = false, onClick = onOpenWorkbench)
            ActionChip(text = "退出只听", on = true, onClick = onExitSdrOnly)
        }
        return
    }
    var helpOpen by remember { mutableStateOf(false) }
    val unix = clock.unix
    val nowUnix = (unix / 60) * 60
    val lstHours = BaseSky.lstDeg(nowUnix, model.lon) / 15.0
    val (sunAlt, moonAlt, moonPhase) = remember(nowUnix, model.lat, model.lon) {
        val (sunRa, sunDec) = SolarSystem.sunRaDec(nowUnix)
        val sunAlt = BaseSky.altAz(sunRa, sunDec, model.lat, model.lon, nowUnix).first
        val (moonRa, moonDec) = SolarSystem.moonRaDec(nowUnix)
        val moonAlt = BaseSky.altAz(moonRa, moonDec, model.lat, model.lon, nowUnix).first
        Triple(sunAlt, moonAlt, SolarSystem.moonPhase(nowUnix))
    }
    Column(
        modifier = Modifier.fillMaxWidth()
            .wrapContentHeight()
            .clip(RoundedCornerShape(20.dp))
            .background(UiTokens.Panel)
            .border(1.dp, UiTokens.Hairline, RoundedCornerShape(20.dp))
            .padding(horizontal = 20.dp, vertical = 14.dp),
        verticalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(
                text = model.aimLabel,
                style = UiType.Title,
                color = UiTokens.TextPrimary,
                maxLines = 1,
                modifier = Modifier.weight(1f),
            )
            // 三个入口原来只有文字大小的点击区（约 28dp 高），手指点不稳，
            // 按下也没有任何反馈。PICO 指南要求手/指交互给最小 48dp 命中区
            // 和可见的按压反馈，这里补上，胶囊本身仍保持原来的小尺寸。
            // 文案写成动作，并与工作台共用 SkyDisplayMode.labelZh 一套词
            // （透视 / 星空），不再一会儿「现实」一会儿「透视」。
            HudPill(
                text = if (model.displayMode == SkyDisplayMode.VR) {
                    "切到${SkyDisplayMode.PASSTHROUGH.labelZh}"
                } else {
                    "切到${SkyDisplayMode.VR.labelZh}"
                },
                tone = UiTokens.TextSecondary,
                onClick = onToggleDisplay,
            )
            // 只听 SDR：不必先开工作台，直接把星空和陈设收起，只留频谱窗口。
            // 用户明确说过「有的时候只需要 SDR 部分」，入口必须在手边。
            // 文案与退出时的「退出只听」同一套词，不要一会儿「只看」一会儿「只听」。
            HudPill(
                text = "只听 SDR",
                tone = UiTokens.TextSecondary,
                onClick = onEnterSdrOnly,
            )
            // 工作台：Stage 里没有别的平面入口（底部 2D 控制条在 Stage 中不渲染），
            // 想调频、配对、看档案必须从这里进。
            HudPill(
                text = "工作台",
                tone = UiTokens.TextSecondary,
                onClick = onOpenWorkbench,
            )
            // 星象牌：只在事实层有目标时才有意义，但入口常驻——
            // 至少要知道「这一步能做什么」，翻开后有没有可指目标是牌面自己的事。
            HudPill(
                text = "星象牌",
                tone = UiTokens.TextMuted,
                onClick = onFlipTarot,
            )
            // 控制台：导览/校准/站点切换/民俗层开关都在里面。
            // 之前 `hudExpanded` 从没有入口置 true，等于整块控制台不可达；
            // 这个胶囊就是它唯一的入口，不能省。
            HudPill(
                text = "控制台",
                tone = UiTokens.TextMuted,
                onClick = onOpenConsole,
            )
            // 开场脚本不阻塞操作：随时可以一整段跳过，回到常驻读数。
            if (model.introLine != null) {
                HudPill(
                    text = "跳过",
                    tone = UiTokens.TextMuted,
                    onClick = onSkipIntro,
                )
            }
            // 帮助：随时重看「这台头显能做什么」与手势提示；看过不再自动出现。
            HudPill(
                text = stringResource(R.string.hud_help_pill),
                tone = UiTokens.TextSecondary,
                onClick = {
                    helpOpen = !helpOpen
                    WelcomeMemory.markGestureHintSeen()
                },
            )
        }
        Text(
            // 首屏只保留地点、月色和接收状态；轨道、增益、网关等技术细节
            // 进工作台查看，避免把 HUD 写成一行调试日志。
            text = model.siteName + "   ·   月 " + Math.round(moonAlt) + "° / " +
                Math.round(moonPhase.illumination * 100) + "%   ·   " +
                model.sdrSegment,
            style = UiType.Body,
            color = UiTokens.TextSecondary,
            maxLines = 1,
        )
        // 开场脚本优先占「一句叙事」的位置；结束后自动让位给常驻的「今夜」一行。
        // 一屏只留一句叙事（spec §8.1），不叠两段文案。
        (model.introLine ?: model.storyLine)?.takeIf { it.isNotBlank() }?.let { line ->
            // 每个数字都来自事实层；缺测时写「未知」，不按晴天假设。
            Text(
                text = line,
                style = if (model.introLine != null) UiType.Body else UiType.Micro,
                color = if (model.introLine != null) UiTokens.TextSecondary else UiTokens.TextTertiary,
                maxLines = 2,
            )
            if (model.introLine != null) {
                // 叙事层水印：开场脚本期间常驻，不在任何分支里被省掉（spec §8.1）。
                Text(
                    text = Tarot.WATERMARK,
                    style = UiType.Micro,
                    color = UiTokens.TextMuted,
                    maxLines = 1,
                )
            }
        }
        model.storyTarget?.takeIf { it.isNotBlank() }?.let { line ->
            Text(
                text = line,
                style = UiType.Micro,
                color = UiTokens.Honest,
                maxLines = 1,
            )
        }
        model.folkloreLine?.takeIf { it.isNotBlank() }?.let { line ->
            // 民俗层是可选文化层：开启后常驻标注，关闭时不出现任何字样。
            Text(
                text = line,
                style = UiType.Micro,
                color = UiTokens.TextTertiary,
                maxLines = 1,
            )
        }
        model.linkLine?.takeIf { it.isNotBlank() }?.let { line ->
            // SDR/GNSS 时刻插着：链路一行常驻，未配对时也写清为什么读不到 GNSS。
            Text(
                text = line,
                style = UiType.Micro,
                color = UiTokens.TextMuted,
                maxLines = 2,
            )
        }
        model.problemLine?.takeIf { it.isNotBlank() }?.let { problem ->
            // 沉浸是默认入口：档案/回放/加载失败必须在这里就能读到原因，
            // 而不是要求用户先进工作台（spec §6 判据 16）。
            Text(
                text = "⚠ $problem",
                style = UiType.Body,
                color = UiTokens.Danger,
                maxLines = 2,
            )
        }
        // 皇冠是平台级控制（Progressive 样式），两种模式下都能拧；
        // 只要用户真的拧动过就短暂显示当前值，不再只在「现实」模式里提示。
        if (model.crownHint) {
            Text(
                text = if (model.crownPercent >= 0) {
                    "皇冠 ${model.crownPercent}% · 沉浸度"
                } else {
                    "拧皇冠键：星空会从真实房间里慢慢浮出来。"
                },
                style = UiType.Micro,
                color = UiTokens.TextMuted,
                maxLines = 1,
            )
        }
        if (model.synced && !model.baseReady) {
            Text(
                text = BaseSky.loadFailure?.let { "星表加载失败：$it" }
                    ?: "星表加载中，星名稍后补齐。",
                style = UiType.Micro,
                color = if (BaseSky.loadFailure != null) UiTokens.Danger else UiTokens.Honest,
                maxLines = 2,
            )
        }
        model.modeNote?.let {
            Text(text = it, style = UiType.Micro, color = UiTokens.Honest, maxLines = 2)
        }
        if (helpOpen) {
            GlassPanel(modifier = Modifier.fillMaxWidth(), padding = 14) {
                Text(
                    text = stringResource(R.string.welcome_title),
                    style = UiType.Value,
                    color = UiTokens.TextPrimary,
                )
                Text(
                    text = stringResource(R.string.welcome_fact_sky),
                    style = UiType.Caption,
                    color = UiTokens.TextSecondary,
                )
                Text(
                    text = stringResource(R.string.welcome_fact_radio),
                    style = UiType.Caption,
                    color = UiTokens.TextSecondary,
                )
                Text(
                    text = stringResource(R.string.welcome_fact_gesture),
                    style = UiType.Caption,
                    color = UiTokens.TextSecondary,
                )
                Text(
                    text = stringResource(R.string.hud_lock_hint),
                    style = UiType.Caption,
                    color = UiTokens.TextSecondary,
                )
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    ActionChip(
                        text = stringResource(R.string.welcome_dismiss),
                        on = true,
                        onClick = { helpOpen = false },
                    )
                }
            }
        }
        model.gestureNote?.takeIf { it.isNotBlank() }?.let {
            // 手势回执：6 秒后自动消失；常驻模式提示仍走上面的 modeNote。
            Text(text = it, style = UiType.Micro, color = UiTokens.Selected, maxLines = 2)
        }
        val currentLock = model.lock
        var showGestureHint by remember { mutableStateOf(!WelcomeMemory.gestureHintSeen) }
        LaunchedEffect(Unit) {
            delay(12_000)
            if (showGestureHint) {
                showGestureHint = false
                WelcomeMemory.markGestureHintSeen()
            }
        }
        if (currentLock == null) {
            // 错误/目标提示优先；普通手势教学只在首次进入时短暂出现，
            // 不让一条常驻说明把观测 HUD 撑成三行调试面板。
            model.targetHint?.let {
                NoticeLine(text = it, tone = UiTokens.Honest)
            } ?: if (showGestureHint) {
                Text(
                    text = stringResource(R.string.hud_lock_hint),
                    style = UiType.Micro,
                    color = UiTokens.TextMuted,
                    maxLines = 1,
                )
            } else {
                Spacer(Modifier.height(0.dp))
            }
        } else {
            val pos = lockAltAz(currentLock, nowUnix, model.lat, model.lon)
            val detail = when {
                pos == null -> "目标位置暂不可算；现在可点「取消锁定」恢复自由指向。"
                pos.first < 0.0 -> "目标已落到地平线以下（高度 ${Math.round(pos.first)}°）。"
                else -> lockDetailText(currentLock, nowUnix)
            }
            Text(
                text = stringResource(R.string.hud_lock_title, currentLock.label) +
                    (detail?.let { " · $it" } ?: ""),
                style = UiType.Caption,
                color = if (pos != null && pos.first >= 0.0) UiTokens.Selected else UiTokens.Honest,
            )
            // 皇冠读数只在拧动后的两秒多出现；这期间让出「锁定来源」那一行，
            // 面板高度不必为最坏叠满的情况加高，演示时的留白也不会变大。
            if (!model.crownHint) {
                Text(
                    text = stringResource(R.string.hud_lock_source, currentLock.source),
                    style = UiType.Micro,
                    color = UiTokens.TextMuted,
                )
            }
        }
    }
}

/**
 * 世界锚定的星信息卡：面板实体挂在选中星方向，用户转头时它留在天球上。
 * 字段由 [ImmersiveStarCardModel] 填好，面板本身不算天球，避免和主 HUD 两套读数。
 */
/**
 * 星象牌：一张真实目标绑定的牌 + 一句诗 + 一个能立刻做的动作。
 *
 * 三条边界在这里也必须成立：
 * - 水印常驻，和正文分开显示，不让「叙事娱乐」被文案层吃掉；
 * - 目标不可见时不提供「对准」按钮，改用文字说明此刻没有可指目标；
 * - 缺测清单（[honesty]）照实列出，不因为牌面好看就把未知藏起来。
 */
@Composable
private fun ImmersiveTarotCard(
    reading: TarotReading?,
    note: String?,
    honesty: String?,
    linkHint: String?,
    onAim: () -> Unit,
    onNext: () -> Unit,
    onClose: () -> Unit,
) {
    if (reading == null) return
    Column(
        modifier = Modifier.fillMaxSize()
            .clip(RoundedCornerShape(18.dp))
            .background(UiTokens.Panel)
            .border(1.dp, UiTokens.Hairline, RoundedCornerShape(18.dp))
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            text = "星象牌 · " + reading.card.nameZh,
            style = UiType.Title,
            color = UiTokens.TextPrimary,
            maxLines = 1,
        )
        Text(
            text = reading.card.poem,
            style = UiType.Body,
            color = UiTokens.TextSecondary,
            maxLines = 2,
        )
        Text(
            text = reading.text,
            style = UiType.Body,
            color = UiTokens.TextSecondary,
            maxLines = 4,
        )
        Text(
            text = reading.watermark,
            style = UiType.Micro,
            color = UiTokens.Honest,
            maxLines = 1,
        )
        honesty?.takeIf { it.isNotBlank() }?.let {
            Text(text = it, style = UiType.Micro, color = UiTokens.TextTertiary, maxLines = 2)
        }
        linkHint?.takeIf { it.isNotBlank() }?.let {
            // 频点来自过境目录而不是牌面：写明出处，避免读成「牌说用这个频率」。
            Text(
                text = it + "（来自过境目录，不是牌面预测）",
                style = UiType.Micro,
                color = UiTokens.TextMuted,
                maxLines = 2,
            )
        }
        note?.takeIf { it.isNotBlank() }?.let {
            Text(text = it, style = UiType.Micro, color = UiTokens.Honest, maxLines = 2)
        }
        Spacer(Modifier.height(2.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (reading.targetVisible) {
                ActionChip(
                    text = "对准 " + reading.card.target,
                    on = true,
                    onClick = onAim,
                )
            } else {
                ActionChip(text = "此刻指不到", on = false, onClick = {})
            }
            // 挥手的冗余入口：控制器/鼠标/触控用户同样能翻下一张。
            ActionChip(text = "下一张", on = false, onClick = onNext)
            ActionChip(text = "收起", on = false, onClick = onClose)
        }
    }
}

@Composable
private fun ImmersiveStarCard(model: ImmersiveStarCardModel) {
    if (!model.visible) return
    Column(
        modifier = Modifier.fillMaxSize()
            .clip(RoundedCornerShape(16.dp))
            .background(UiTokens.Panel)
            .border(1.dp, UiTokens.Hairline, RoundedCornerShape(16.dp))
            .padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Text(
            text = model.title,
            style = PicoTheme.typography.headlineSmall,
            color = UiTokens.TextPrimary,
        )
        Text(
            text = model.subtitle,
            style = UiType.Body,
            color = UiTokens.Selected,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
            Column {
                Text(text = model.magnitude, style = UiType.Value, color = UiTokens.Status)
                Text(text = "视星等", style = UiType.Body, color = UiTokens.TextTertiary)
            }
            Column {
                Text(text = model.distance, style = UiType.Value, color = UiTokens.Status)
                Text(text = "光年", style = UiType.Body, color = UiTokens.TextTertiary)
            }
            Column {
                Text(text = model.spectral, style = UiType.Value, color = UiTokens.Status)
                Text(text = "光谱", style = UiType.Body, color = UiTokens.TextTertiary)
            }
        }
        Text(
            text = model.note,
            style = UiType.Body,
            color = UiTokens.TextSecondary,
        )
        Text(
            text = "这张卡贴在星的方向上；视野外时看相机读数里的转向指引。",
            style = UiType.Body,
            color = UiTokens.TextTertiary,
        )
    }
}

/**
 * 「指给旁边的人看」名牌：面向观察者、抬到地平线以上；
 * 文本只保留旁人当场能用的信息（名称、高度、方位、保持状态）。
 */
@Composable
private fun ImmersivePointNameplate(model: ImmersivePointNameplateModel) {
    if (!model.visible) return
    Column(
        modifier = Modifier.fillMaxSize()
            .clip(RoundedCornerShape(16.dp))
            .background(UiTokens.Panel)
            .border(1.dp, UiTokens.Hairline, RoundedCornerShape(16.dp))
            .padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Text(
            text = model.title,
            style = PicoTheme.typography.headlineSmall,
            color = UiTokens.TextPrimary,
        )
        Text(
            text = model.positionText,
            style = UiType.Value,
            color = UiTokens.Selected,
        )
        Text(
            text = model.stateText,
            style = UiType.Body,
            color = UiTokens.Status,
        )
        Text(
            text = model.markerText,
            style = UiType.Body,
            color = UiTokens.TextTertiary,
        )
        Text(
            text = "按第一观察者视角定位。",
            style = UiType.Body,
            color = UiTokens.TextTertiary,
        )
    }
}

/**
 * 过境秒级同步：卫星标记与「跟过境」在这里按秒更新。
 * 主体 HUD 只订阅分钟派生值；本组件自己读 [clock] 的秒级状态。
 */
@Composable
private fun ImmersiveLivePass(
    clock: ImmersiveClock,
    holder: SkySphereHolder,
    skyBuilt: Boolean,
    passTrack: List<TrackPoint>,
    passName: String,
    followPass: Boolean,
    onFollow: (Double, Double) -> Unit,
    onEnded: (String) -> Unit,
) {
    val unix = clock.unix
    LaunchedEffect(unix, passTrack, skyBuilt) {
        if (!skyBuilt) return@LaunchedEffect
        val point = PassTrack.visiblePoint(passTrack, unix)
        holder.setBody(
            "pass-sat",
            point?.first ?: 0.0,
            point?.second ?: -90.0,
            0.05f,
            com.pico.spatial.core.math.Color4(0.80f, 0.86f, 0.94f, 1f),
        )
    }
    LaunchedEffect(unix, passTrack, followPass) {
        if (!followPass) return@LaunchedEffect
        if (PassTrack.phase(passTrack, unix) == PassTrack.Phase.AFTER) {
            onEnded(passName)
            return@LaunchedEffect
        }
        PassTrack.pointAt(passTrack, unix)?.let { (az, el) ->
            if (el >= 0.0) onFollow(az, el)
        }
    }
}

private val UTC_CLOCK_FORMAT: DateTimeFormatter =
    DateTimeFormatter.ofPattern("HH:mm:ss").withZone(ZoneOffset.UTC)

/** 指向镜：真实程序化 GLB（望远镜/八木），选中星后镜筒指向它。 */
@Composable
private fun PointingScope(
    modelId: String,
    azDeg: Double?,
    altDeg: Double?,
    modifier: Modifier,
    onError: (String?) -> Unit = {},
) {
    val holder = remember(modelId) { mutableStateOf<Entity?>(null) }
    var loadError by remember(modelId) { mutableStateOf<String?>(null) }
    var attempted by remember(modelId) { mutableStateOf(false) }
    DisposableEffect(modelId) {
        onDispose { holder.value?.let { runCatching { it.destroy(true) } } }
    }
    LaunchedEffect(loadError) { onError(loadError) }
    Box(modifier = modifier, contentAlignment = Alignment.Center) {
        SpatialView(modifier = Modifier.fillMaxSize()) { content, _ ->
            if (!attempted) {
                attempted = true
                runCatching { Entity.load("asset://models/$modelId.glb") }
                    .onSuccess { e ->
                        e.components.get(TransformComponent::class.java)?.position =
                            Vector3(0f, -0.4f, -2.5f)
                        content.addEntity(e)
                        holder.value = e
                    }
                    .onFailure { e ->
                        loadError = FriendlyError.line(e.message ?: e.javaClass.simpleName, "指向镜模型加载失败")
                    }
            }
        }
        loadError?.let {
            Text(
                text = it,
                modifier = Modifier.padding(8.dp)
                    .clip(RoundedCornerShape(10.dp))
                    .background(UiTokens.PanelSoft)
                    .padding(8.dp),
                style = UiType.Body,
                color = PicoTheme.colorScheme.error,
            )
        }
    }
    LaunchedEffect(azDeg, altDeg, modelId) {
        val e = holder.value ?: return@LaunchedEffect
        if (azDeg != null && altDeg != null) {
            e.components.get(TransformComponent::class.java)?.quaternion =
                quatPointing(SkyOrientation.worldDir(azDeg, altDeg))
        }
    }
}
