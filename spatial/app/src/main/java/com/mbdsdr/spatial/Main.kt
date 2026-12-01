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
import com.mbdsdr.spatial.sky.PointingCalibration
import com.mbdsdr.spatial.sky.PointingCalibrationMath
import com.mbdsdr.spatial.sky.PointingCalibrationStore
import com.mbdsdr.spatial.sky.SharedPrefsPointingCalibrationStore
import com.mbdsdr.spatial.sky.SkyOrientation
import com.mbdsdr.spatial.sky.StageYaw
import com.mbdsdr.spatial.equipment.EquipmentSceneHolder
import com.mbdsdr.spatial.sky.SkySphereHolder
import com.mbdsdr.spatial.sky.SolarSystem
import com.pico.spatial.ui.foundation.dsl.Stage
import androidx.compose.foundation.layout.Box
import com.pico.spatial.ui.foundation.content.SpatialView
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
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
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import com.mbdsdr.spatial.R
import com.mbdsdr.spatial.ui.UiTokens
import com.mbdsdr.spatial.ui.UiType
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.offset
import com.mbdsdr.spatial.audio.AudioPlayback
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
import com.mbdsdr.spatial.data.PassRow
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
import com.mbdsdr.spatial.net.PassTrack
import com.mbdsdr.spatial.net.TrackPoint
import com.mbdsdr.spatial.net.SharedPrefsGatewayPairingStore
import com.mbdsdr.spatial.pointing.Hand as PointingHand
import com.mbdsdr.spatial.pointing.IdleReason
import com.mbdsdr.spatial.pointing.LocalOnlyTransport
import com.mbdsdr.spatial.pointing.NameplateOrientation
import com.mbdsdr.spatial.pointing.PointingController
import com.mbdsdr.spatial.pointing.PointingOutcome
import com.mbdsdr.spatial.pointing.PointingState
import com.mbdsdr.spatial.pointing.PointingTarget
import com.mbdsdr.spatial.pointing.SharedMarkerCodec
import com.mbdsdr.spatial.pointing.SharedSkyMarker
import com.mbdsdr.spatial.pointing.TargetKind
import com.mbdsdr.spatial.pointing.TransportResult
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
import com.mbdsdr.spatial.ui.LayoutOpKind
import com.mbdsdr.spatial.ui.PassesPanel
import com.mbdsdr.spatial.ui.SdrPanel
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
import com.pico.spatial.ui.foundation.dsl.Form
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
    /** SDR 面板上报的运行摘要；天球 HUD 直接读，没有会话时为 null。 */
    var sdrRuntime by mutableStateOf<SdrRuntimeStatus?>(null)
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

        // 默认体验＝浪漫天球主窗（天空全屏做主角，控制收进暗玻璃坞）。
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

        // 沉浸 Full Space：整个空间即天球。显式入口；模拟器渲染未目验，真机待验。
        // Stage 内容与普通窗口一样需要 PicoTheme，否则排版/字号回退到裸 Compose。
        Stage(id = "immersive-sky") {
            PicoTheme { ImmersiveRoot(state) }
        }

        WindowContainer(
            id = SPECTRUM_SPEC.id,
            form = Form.Planar,
            defaultSize = WindowContainerSize(SPECTRUM_SPEC.widthDp.dp, SPECTRUM_SPEC.heightDp.dp),
            resizeType = ContainerResizeType.ContentSize,
            enableMaterialBackground = true,
            placement = { WindowLayout.placementFor(SPECTRUM_SPEC, containers) },
        ) {
            PicoTheme {
                SpectrumWindow(
                    state = state,
                    modifier = Modifier.windowConstraints(
                        width = SPECTRUM_SPEC.widthDp.dp,
                        height = SPECTRUM_SPEC.heightDp.dp,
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
            placement = { WindowLayout.placementFor(ARCHIVE_SPEC, containers) },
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
            placement = { WindowLayout.placementFor(STATION_SPEC, containers) },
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
            placement = { WindowLayout.placementFor(TASK_SPEC, containers) },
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
 * 默认布局复位：关闭全部伴随窗口后按注册的 `placement` 重新打开。
 * 不关闭主窗口「头顶」，也不改 `ObservationState` 里的观测包与选中星。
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
private fun SkyWindow(state: ObservationState, modifier: Modifier = Modifier) {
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
    LaunchedEffect(Unit) {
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
    var stageNote by remember { mutableStateOf<String?>(null) }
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
        val cardY = starDp?.let { (it.second + 18.dp).coerceIn(56.dp, maxCardY) }
            ?: 56.dp
        val scopeX = starDp?.let { (it.first - scopeWidthDp - 12.dp).coerceIn(edgeMarginDp, maxScopeX) }
            ?: maxScopeX
        val scopeY = starDp?.let { (it.second - scopeHeightDp - 12.dp).coerceIn(56.dp, maxScopeY) }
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
                "底图：星表解析中…（首帧不阻塞，稍后自动出现）"
            } else if (showBase) {
                "底图：HYG v4.1 真实星表 V≤6.0 · J2000 · 未含岁差/自行/折射 · " +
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
            Column(
                modifier = Modifier.align(Alignment.TopStart)
                    .offset(x = cardX, y = cardY)
                    .width(cardWidthDp)
                    .clip(RoundedCornerShape(18.dp))
                    .background(UiTokens.Panel)
                    .padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = info?.zh ?: sel.name ?: "未命名星",
                    style = PicoTheme.typography.headlineSmall,
                    color = UiTokens.TextPrimary,
                )
                Text(
                    text = (sel.name ?: "") + " · " +
                        (BaseSky.starConstellation[sel.name]?.let { BaseSky.constellationZh[it] } ?: "星座未知"),
                    style = UiType.Body,
                    color = UiTokens.Selected,
                )
                Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                    Column {
                        Text(text = String.format("%.2f", sel.mag ?: Double.NaN), style = UiType.Value, color = UiTokens.Status)
                        Text(text = "视星等", style = UiType.Body, color = UiTokens.TextTertiary)
                    }
                    Column {
                        Text(text = info?.ly?.let { String.format("%.1f", it) } ?: "缺测", style = UiType.Value, color = UiTokens.Status)
                        Text(text = "光年", style = UiType.Body, color = UiTokens.TextTertiary)
                    }
                    Column {
                        Text(text = info?.sp ?: "缺测", style = UiType.Value, color = UiTokens.Status)
                        Text(text = "光谱", style = UiType.Body, color = UiTokens.TextTertiary)
                    }
                }
                Text(
                    text = info?.note ?: "该星在 HYG v4.1 中无专名注记；读数来自星表原值。",
                    style = UiType.Body,
                    color = UiTokens.TextSecondary,
                )
                offscreenHint?.let {
                    Text(text = it, style = UiType.Body, color = UiTokens.Honest)
                }
                pointerError?.let {
                    Text(text = it, style = UiType.Body, color = PicoTheme.colorScheme.error)
                }
                Text(
                    text = "想把它交给望远镜/云台：桌面端已把指向做成工具（tool call），选定即指向、接收、解调一条链。",
                    style = UiType.Body,
                    color = UiTokens.TextTertiary,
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
                .widthIn(max = 900.dp).heightIn(max = 240.dp)
                .clip(RoundedCornerShape(18.dp))
                .background(UiTokens.PanelDock)
                .verticalScroll(dockScroll)
                .padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
            horizontalAlignment = Alignment.Start,
        ) {
            stageNote?.let {
                Text(text = it, style = UiType.Body, color = PicoTheme.colorScheme.error)
            }
            // 首屏先说清「现在能用什么、不能用什么」，不让用户从按钮墙里猜。
            // 只占一行，避免把下面的主操作挤出坞的可视区。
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
                        append("；实时链路已配对，可去「射电」开始接收")
                    } else {
                        append("；实时链路与 SDR 未配对，暂不可用")
                    }
                    if (bundle != null && bundle.site.latDeg == null) {
                        append("；星空按示例站址 0,0 计算，不是你所在地")
                    }
                    append("。")
                },
                style = UiType.Body,
                color = UiTokens.Honest,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(text = stringResource(R.string.btn_pick_dir), onClick = { picker.launch(null) })
                Pill(text = stringResource(R.string.btn_reset_layout), onClick = { resetWindowLayout(navigator) })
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
                Pill(text = "进入${immersiveMode.labelZh}", onClick = {
                    immersiveScope.launch {
                        SkyModeStore.save(context, immersiveMode)
                        val style = if (immersiveMode == SkyDisplayMode.PASSTHROUGH) {
                            StageStyle.Mixed
                        } else {
                            StageStyle.Full
                        }
                        val result = try {
                            navigator.openStage("immersive-sky", style = style)
                        } catch (e: kotlinx.coroutines.CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            stageNote = "没能进入沉浸：${e.message ?: e.javaClass.simpleName}。" +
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
            }
            // 三个伴随窗口的显式入口：不依赖「复位布局」间接重开。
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
                    onPresetConsumed = { state.sdrPresetMhz = null },
                    passName = state.gatewaySnapshot.nextPassName,
                    passTrack = state.gatewaySnapshot.nextPassTrack,
                    passDownlinkHz = state.gatewaySnapshot.nextPassDownlinkHz,
                    onStatus = { state.sdrRuntime = it },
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
                    text = "硬件模型演示画廊（六件旧 + 首批工作台件）",
                    style = UiType.Body,
                    color = UiTokens.TextSecondary,
                )
                HardwareModelGallery(
                    models = HardwareModelCatalog.models + EquipmentWorkbenchCatalog.models,
                    title = "硬件模型演示画廊",
                )
            }
            // 按钮变灰也要说明「没做成什么」和「现在能做什么」。
            val audioDisabledReason = when {
                state.audioStopUnknown -> null
                audio != null && audioUri != null -> null
                bundle == null -> "播放不可用：还没有加载观测包。" +
                    "现在可点「选择观测包目录」加载包含 bundle.json 的整个目录。"
                audio == null -> "播放不可用：这个观测包没有录音条目。" +
                    "现在可换一个带录音的包，或先用「听见」看频谱。"
                else -> "播放不可用：包内录音路径无效。" +
                    "现在可重新选择观测包目录，并确认 audio/ 下的文件存在。"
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
                        "现在可点「重试停止」；若仍失败，重新选择观测包目录后再播放。"
                    } else {
                        "现在可点「播放」重试；若反复失败，重新选择观测包目录。"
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

/**
 * 暗玻璃坞里的胶囊按钮：_on_ 态借金色，未态借纸白。
 * 命中高度不低于 56dp；按下有可见底色；语义角色是 Button。
 */
@Composable
private fun Pill(text: String, on: Boolean = false, onClick: () -> Unit) {
    val interaction = remember { MutableInteractionSource() }
    val pressed by interaction.collectIsPressedAsState()
    val background = when {
        pressed -> UiTokens.SelectedPressed
        on -> UiTokens.SelectedTrack
        else -> UiTokens.NeutralTrack
    }
    Box(
        modifier = Modifier
            .defaultMinSize(minWidth = 56.dp, minHeight = 56.dp)
            .clip(RoundedCornerShape(999.dp))
            .background(background)
            .clickable(
                interactionSource = interaction,
                indication = null,
                role = Role.Button,
                onClick = onClick,
            )
            .padding(horizontal = 14.dp, vertical = 8.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = text,
            style = UiType.Body,
            color = if (on) UiTokens.Selected else UiTokens.TextPrimary,
        )
    }
}/** 子窗口「听见」：只读回放共享 bundle 的频谱帧，进度与录制时刻分两处显示。 */
@Composable
private fun SpectrumWindow(state: ObservationState, modifier: Modifier = Modifier) {
    val bundle = state.bundle
    // 加载新包会得到新实例：借此把进度复位到 0 并暂停。
    val loadKey = System.identityHashCode(bundle)
    var elapsed by remember(loadKey) { mutableStateOf(0.0) }
    var playing by remember(loadKey) { mutableStateOf(false) }

    val spectrum = bundle?.spectrum
    val duration = spectrum?.let { SpectrumFormat.durationS(it) }
    val info = bundle?.let { SpectrumFormat.info(it, elapsed) }
    val playable = duration != null && duration > 0.0 && (spectrum?.frames?.size ?: 0) >= 2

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
        modifier = modifier.fillMaxSize().padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(text = "听见", style = UiType.Value)
        if (info != null) {
            Text(
                text = "${info.recordedAt} · 中心 ${info.centerFreq} · 采样 ${info.sampleRate} · ${info.source}",
                style = UiType.Body,
                color = PicoTheme.colorTokens.LabelSecondaryAlpha,
            )
            Text(
                text = info.event,
                style = UiType.Body,
                color = PicoTheme.colorTokens.LabelTertiaryAlpha,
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
                        "现在可点「选择观测包目录」加载含 bundle.json 的目录。"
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

/** 子窗口「回看」：事件列表；点一行请求「听见」跳到该时刻。 */
@Composable
private fun ArchiveWindow(state: ObservationState, modifier: Modifier = Modifier) {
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
                state.requestedAtS = decision.atS
            }
            state.jumpNote = decision.note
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
        sdrRunning = sdr != null,
        sdrCenterHz = sdr?.centerHz?.toDouble(),
        recording = sdr?.recording == true,
        audioProduced = sdr?.listening == true,
        archived = false,
    )

    // 「查过境」步的真实过境表：回放取 bundle 的 sky.passes，实时取网关已取到的
    // 过境（第一页，条数由网关 max_items 限制）；两边都用同一套 PassRow 展示。
    val taskPassRows: List<PassRow> = if (state.task.mode == TaskDataMode.LIVE) {
        gw.passChoices.map { target ->
            PassFormat.liveRow(
                name = target.name,
                riseUnix = target.riseUnix,
                trackUnix = target.track.map { it.unix },
                maxAltDeg = target.maxAltDeg,
            )
        }
    } else {
        PassFormat.rows(state.bundle?.sky?.passes.orEmpty())
    }
    val selectedPassIndex = remember(state.task.mode, taskPassRows.size) {
        mutableStateOf(0)
    }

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
        passRows = taskPassRows,
        selectedPassIndex = selectedPassIndex.value,
        onSelectPass = { index ->
            selectedPassIndex.value = index
            if (state.task.mode == TaskDataMode.LIVE && index in gw.passChoices.indices) {
                // 实时模式：选中哪条就把网关的「下一过境」换成哪条，
                // 后续指向/调谐读到的才是这一条，而不是列表第一行。
                state.gateway.selectPass(index)
                state.gatewaySnapshot = state.gateway.state
            }
            state.taskVersion++
            if (state.task.stateOf(TaskStepId.CHECK_PASSES) != TaskStepState.SUCCESS) {
                // 选中即推进：仍走真实执行器，「查过境」成功后才轮到「指向」。
                state.task.requestRun(TaskStepId.CHECK_PASSES)?.let {
                    runTicket(it, confirmed = false)
                }
            } else {
                state.task.applyDisplay(TaskDisplayCommand.Focus(TaskStepId.POINT))
            }
        },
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
    return "$name · $mag · alt $alt / az $az"
}

class SpatialApplication : Application() {
    private val appScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    override fun onCreate() {
        super.onCreate()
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
            val loaded = withContext(Dispatchers.IO) { BuiltinReplayArchive.load(this@SpatialApplication) }
                ?: return@launch
            if (appState.bundle != null) return@launch
            stopAudio(appState)
            appState.treeUri = null
            appState.audioUri = loaded.audioUri
            // 先清旧包再载入；解析失败时保留 store 的原始错误，不显示假星空。
            appState.bundle = null
            appState.store.clear()
            if (appState.store.load(loaded.json)) {
                appState.bundle = appState.store.bundle
                appState.taskSourceLabel = BuiltinReplayArchive.SOURCE_LABEL
                appState.error = null
            } else {
                appState.error = appState.store.lastError
            }
        }
        launch(::mainApp)
    }
}

@SuppressLint("CustomSplashScreen") class LaunchActivity : SpatialLaunchActivity()

/** 沉浸 Full Space 的承载 Activity（manifest 挂 pico.spatial.stage.id）。 */
@SuppressLint("CustomSplashScreen") class ImmersiveActivity : SpatialLaunchActivity()
/**
 * 沉浸主体验：Full Space 里整个空间即真实天球。
 * 头部转动由 SDK 相机天然承担；瞄准支持手部/手机指 + HUD 步进，
 * 指到 4° 内保持 1.2 秒即锁定（也可点「锁定指向」），并给出环标与取消入口。
 * 核心读数放在相机锚定面板，抬头看星时仍留在视野下方。
 * 所有读数来自 BaseSky 真实星表；无命名星时如实说「无命名星」。
 */
@Composable
private fun ImmersiveRoot(state: ObservationState) {
    val context = LocalContext.current
    val navigator = LocalSpatialNavigator.current
    val scope = rememberCoroutineScope()
    var baseReady by remember { mutableStateOf(BaseSky.isLoaded) }
    LaunchedEffect(Unit) {
        if (!baseReady) {
            withContext(Dispatchers.IO) { BaseSky.load(context) }
            baseReady = BaseSky.isLoaded
        }
    }
    val holder = remember { SkySphereHolder() }
    val equipment = remember { EquipmentSceneHolder() }
    var skyBuilt by remember { mutableStateOf(false) }
    // 当前显示模式：从工作台落盘的意图读取；切换必须重进 Stage（样式不能热改）。
    var displayMode by remember { mutableStateOf(SkyModeStore.load(context)) }
    val modeMachine = remember { SkyModeStateMachine(displayMode) }
    var modeNote by remember { mutableStateOf<String?>(null) }
    val clock = remember { ImmersiveClock(System.currentTimeMillis() / 1000) }
    val minuteBucket by clock.minute
    val nowUnix = minuteBucket * 60
    var rate by remember { mutableStateOf(1) }
    var running by remember { mutableStateOf(true) }
    var lines by remember { mutableStateOf(true) }
    var labels by remember { mutableStateOf(true) }
    var aimAz by remember { mutableStateOf(180.0) }
    var aimAlt by remember { mutableStateOf(30.0) }
    var siteIdx by remember { mutableStateOf(0) }
    val sites = listOf(
        Triple(0.0, 0.0, "示例站点 0,0"),
        Triple(40.0, 116.4, "北京"),
        Triple(29.6, 91.1, "拉萨"),
        Triple(-33.9, 151.2, "悉尼"),
    )
    LaunchedEffect(running, rate) {
        while (true) {
            delay(1_000)
            if (running) clock.unix += rate
        }
    }
    val bundleSite = state.bundle?.site
    val gateway = state.gatewaySnapshot
    val gwLat = gateway.authorityLatDeg
    val gwLon = gateway.authorityLonDeg
    val gwSite = if (gwLat != null && gwLon != null) gwLat to gwLon else null
    val lat = bundleSite?.latDeg ?: gwSite?.first ?: sites[siteIdx].first
    val lon = bundleSite?.lonDeg ?: gwSite?.second ?: sites[siteIdx].second
    val siteName = when {
        bundleSite?.latDeg != null -> "包内站址"
        gwSite != null && gateway.panoramaStale -> "权威端站址（上次）"
        gwSite != null -> "权威端站址"
        else -> sites[siteIdx].third
    }
    // 没有可信站址时不能判定校准是否仍适用；此时按「站址已变」处理并提示，
    // 不用 0,0 站址悄悄沿用旧残差。
    val siteKnown = bundleSite?.latDeg != null || gwSite != null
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
    var followHand by remember { mutableStateOf(true) }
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

    // 连续过境跟踪：权威端给 24 点 SGP4 轨迹，头显只做时间插值，不外推。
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
    var tour by remember { mutableStateOf<List<SkyTour.Stop>>(emptyList()) }
    var tourIndex by remember { mutableStateOf(0) }
    var tourNote by remember { mutableStateOf<String?>(null) }
    // 只有「跟着导览走」时才在时间推进时重算方位；人一动手/换瞄准来源就交还控制权。
    var tourFollowing by remember { mutableStateOf(false) }
    // 打开工作台/退出沉浸失败时如实显示，不能像以前那样把异常吞掉。
    var workbenchNote by remember { mutableStateOf<String?>(null) }
    // 「指向即选」的锁定目标：只存名字，方位/高度每次按当前分钟重算。
    var lock by remember { mutableStateOf<ImmersiveLock?>(null) }
    // 手动取消后短暂压制自动锁定，避免手还指着同一颗星时立刻又被锁上。
    var autoLockSuppressed by remember { mutableStateOf<String?>(null) }
    // 相机锚定的紧凑读数：默认开，用户可关掉以换取纯星空视野。
    var headReadoutOn by remember { mutableStateOf(true) }
    var headAnchorEntity by remember { mutableStateOf<Entity?>(null) }
    val readoutModel = remember { ImmersiveReadoutModel() }
    // 指向镜/星信息卡都按选中星做世界锚定；模型加载失败要如实说。
    var pointerModel by remember { mutableStateOf("astronomical-telescope") }
    var pointerError by remember { mutableStateOf<String?>(null) }
    val starCardModel = remember { ImmersiveStarCardModel() }
    var starCardEntity by remember { mutableStateOf<Entity?>(null) }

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
            context.startActivity(Intent(context, LaunchActivity::class.java))
            workbenchNote = null
        } catch (e: Exception) {
            workbenchNote = "打开工作台失败：${e.message ?: e.javaClass.simpleName}。" +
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
                workbenchNote = "退出沉浸失败：${e.message ?: e.javaClass.simpleName}。" +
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
                navigator.closeStage()
                delay(350)
                navigator.openStage(
                    "immersive-sky",
                    style = if (target == SkyDisplayMode.PASSTHROUGH) StageStyle.Mixed else StageStyle.Full,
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
            halo = true,
        )
        val (moonRa, moonDec) = SolarSystem.moonRaDec(nowUnix)
        val (moonAlt, moonAz) = BaseSky.altAz(moonRa, moonDec, lat, lon, nowUnix)
        holder.setBody(
            "moon", moonAz, moonAlt,
            angularDiameterToRadius(SolarSystem.moonAngularDiameterDeg(nowUnix)),
            com.pico.spatial.core.math.Color4(0.9f, 0.92f, 1f, 1f),
            halo = true,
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
            val radius = when (body.id) {
                "venus" -> 0.60f
                "jupiter" -> 0.70f
                "saturn" -> 0.65f
                "mars" -> 0.50f
                else -> 0.35f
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
                halo = true,
            )
        }
    }
    // 过境弧线：只保留 12 个均匀采样点（原 24 点），减少天球实体与每帧绘制。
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
                com.pico.spatial.core.math.Color4(0.42f, 0.82f, 0.95f, 1f),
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
        ?: "无命名星/行星（角距 4° 内）"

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

    fun buildPointingMarker(target: PointingTarget, nowMillis: Long, hand: PointingHand): String? {
        if (!siteKnownForPoint) return null
        val marker = SharedSkyMarker(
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
        return when (val result = LocalOnlyTransport().publish(marker)) {
            TransportResult.LocalOnly -> {
                pointMarkerStatus = "共享标记已生成（本机 · 未联机）"
                SharedMarkerCodec.encode(marker)
            }
            TransportResult.Delivered -> {
                pointMarkerStatus = "共享标记已生成"
                SharedMarkerCodec.encode(marker)
            }
            is TransportResult.Failed -> {
                pointMarkerStatus = "共享标记生成失败：${result.reason}"
                null
            }
        }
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
                pointMarkerJson = buildPointingMarker(target, nowMillis, hand)
                if (pointMarkerJson == null && pointMarkerStatus.isEmpty()) {
                    pointMarkerStatus = "站址未知，未生成共享标记"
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

    LaunchedEffect(pointTarget, pointNameplateEntity, skyBuilt, yawOffsetDeg) {
        val entity = pointNameplateEntity ?: return@LaunchedEffect
        val target = pointTarget
        if (!skyBuilt || target == null) {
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
    LaunchedEffect(focusStarName, focusAltAz, starCardEntity, skyBuilt, yawOffsetDeg) {
        val entity = starCardEntity ?: return@LaunchedEffect
        if (!skyBuilt || focusStarName == null || focusAltAz == null || focusAltAz.first < -1.0) {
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
    LaunchedEffect(aimLabel, lock) {
        readoutModel.aimLabel = aimLabel
        readoutModel.lock = lock
    }
    LaunchedEffect(headReadoutOn, headAnchorEntity) {
        headAnchorEntity?.enabled = headReadoutOn
    }

    // 面板收在有限角度内：跟随视线的读数只占下方一条，不铺满 FOV。
    val headPanelSize = panelSize(430.dp, 210.dp)
    val starPanelSize = panelSize(300.dp, 220.dp)
    // 「指给旁边的人看」名牌沿用 point2 的紧凑尺寸，与上面两块各自独立。
    val pointPanelSize = panelSize(300.dp, 190.dp)

    Box(modifier = Modifier.size(2400.dp, 1400.dp)) {
        // 真正的相机锚定读数：AttachmentPanel + AnchorEntity(camera)。
        // 世界锚定的台面 UI 在抬头时会离开视野，这块面板会跟着头走。
        SpatialView(
            modifier = Modifier.fillMaxSize(),
            attachments = {
                AttachmentPanel(1, headPanelSize) {
                    PicoTheme { ImmersiveHeadReadout(clock, readoutModel) }
                }
                // 星信息卡：挂在世界实体下，随选中星方向走，不再固定在窗口右侧。
                AttachmentPanel(2, starPanelSize) {
                    PicoTheme { ImmersiveStarCard(starCardModel) }
                }
                // 「指给旁边的人看」名牌：只需名称/高度/方位与保持状态。
                AttachmentPanel(3, pointPanelSize) {
                    PicoTheme { ImmersivePointNameplate(pointNameplateModel) }
                }
            },
        ) { content, attachment ->
            holder.build(content)
            equipment.attach(content)
            state.spatialAudio.bind(content, "沉浸天球", priority = 1)
            if (headAnchorEntity == null) {
                val anchor = AnchorEntity(AnchorTarget.createCameraTarget())
                attachment.entity(1)?.let { panel ->
                    panel.components.set(TransformComponent().apply {
                        // 相机系：-Z 朝前，Y 向下偏移，落在视线下方约 15°；
                        // 稍微拉远，缩小占角，避免遮挡抬头可见的星。
                        position = Vector3(0f, -0.34f, -1.18f)
                    })
                    anchor.addChild(panel)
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
            skyBuilt = true
        }

        Text(
            text = stringResource(R.string.hud_title),
            modifier = Modifier.align(Alignment.TopStart).padding(20.dp),
            style = UiType.Title,
            color = UiTokens.TextPrimary,
        )
        // 这里是世界锚定的细节卡；核心读数已移到相机锚定面板，抬头也能读。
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
                Text(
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
            if (gateway.tonightText.isNotBlank()) {
                Text(
                    text = stringResource(R.string.hud_tonight, gateway.tonightText),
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
            if (bundleSite?.latDeg == null && gwSite == null) {
                Text(
                    text = stringResource(R.string.hud_site_example),
                    style = UiType.Body,
                    color = UiTokens.Honest,
                )
            }
        }

        // 锁定后详情卡跟着锁定目标走，不再被手上的晃动带跑。
        // 按钮收进跟随视线中心的浮层：不再贴在台面最下边缘，避免低头/走位后
        // 按钮落在视野外。Stage 内容本身是否世界锚定由系统决定，真机仍需复核。
        Column(
            // 控制坞贴底：中心视野留给星空，不再压一条宽面板在视线中央。
            modifier = Modifier.align(Alignment.BottomCenter)
                .padding(bottom = 18.dp)
                .widthIn(max = 820.dp)
                .heightIn(max = 190.dp)
                .clip(RoundedCornerShape(18.dp))
                .background(UiTokens.PanelDock)
                .verticalScroll(rememberScrollState())
                .padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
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
                        workbenchNote = "打开任务窗口失败：${e.message ?: e.javaClass.simpleName}"
                    }
                })
                Pill(text = stringResource(R.string.btn_workbench), onClick = {
                    // 主窗（SDR/网关/录音都在这里）只能通过 LaunchActivity 打开；
                    // DefaultWindowContainer 没有可用的 openWindowContainer tag。
                    openWorkbench()
                })
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                // HUD 直接显示并切换模式；按下会退出并重进 Stage（样式不支持热改）。
                Pill(
                    text = "显示：${displayMode.labelZh}",
                    on = displayMode == SkyDisplayMode.PASSTHROUGH,
                    onClick = { switchDisplayMode() },
                )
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
                val downlink = downlinkHz?.let { hz ->
                    " · 下行 " + String.format("%.3f", hz / 1e6) + " MHz" +
                        if (nextPass.nextPassDownlinkMode.isNotBlank()) {
                            "（${nextPass.nextPassDownlinkMode}）"
                        } else {
                            ""
                        }
                } ?: " · 下行频点缺测"
                val track = nextPass.nextPassTrack
                val current = PassTrack.pointAt(track, nowUnix)
                // 只在轨迹时间范围内报多普勒；范围外夹端点会误导成「此刻」的值。
                val doppler = if (track.size >= 2 &&
                    nowUnix >= track.first().unix && nowUnix <= track.last().unix
                ) {
                    downlinkHz?.let { PassTrack.dopplerHz(track, nowUnix, it) }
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

/** 「下一过境」的数据年龄：每秒只重组这个叶子，过境表可能是上一轮拉到的。 */
@Composable
private fun ImmersivePassFreshness(clock: ImmersiveClock, state: GatewayUiState) {
    val unix = clock.unix
    val stale = state.passesStale ||
        (state.passesUpdatedUnix > 0L &&
            unix - state.passesUpdatedUnix > GatewayController.PASSES_TTL_SEC)
    Text(
        text = GatewayFormat.freshnessSuffix(
            unix,
            state.passesUpdatedUnix,
            GatewayController.PASSES_TTL_SEC,
            state.passesStale,
        ).removePrefix(" · "),
        style = UiType.Body,
        color = if (stale) UiTokens.Honest else UiTokens.TextTertiary,
    )
}

/**
 * 相机锚定读数面板的数据源：面板由独立 ComposeView 渲染，
 * 这里用 Compose 状态把站址/SDR/锁定目标同步进去，避免捕获一次性旧值。
 */
private class ImmersiveReadoutModel {
    var synced by mutableStateOf(false)
    var siteName by mutableStateOf("—")
    var lat by mutableStateOf(0.0)
    var lon by mutableStateOf(0.0)
    var sdrLine by mutableStateOf("SDR：状态读取中…")
    var baseReady by mutableStateOf(false)
    var aimLabel by mutableStateOf("")
    var lock by mutableStateOf<ImmersiveLock?>(null)
    /** 选中星在视野外时的转向指引；视野内为 null。 */
    var targetHint by mutableStateOf<String?>(null)
    /** 当前显示模式：HUD 必须如实显示「透视」还是「纯 VR」。 */
    var displayMode by mutableStateOf(SkyDisplayMode.DEFAULT)
    var modeNote by mutableStateOf<String?>(null)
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
 * 相机锚定的紧凑核心读数：跟着头走，抬头看星时仍在视野下方。
 * 这是「读数跟随视线」在 Full Space 里能真做对的方式；
 * 世界锚定的台面 UI 只能当细节卡，不能保证抬头可读。
 */
@Composable
private fun ImmersiveHeadReadout(clock: ImmersiveClock, model: ImmersiveReadoutModel) {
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
    val visiblePlanets = remember(nowUnix, model.lat, model.lon) {
        SolarSystem.planets(nowUnix).mapNotNull { body ->
            val alt = BaseSky.altAz(body.raDeg, body.decDeg, model.lat, model.lon, nowUnix).first
            if (alt >= 0.0) body.zh to alt else null
        }
    }
    Column(
        modifier = Modifier.fillMaxSize()
            .clip(RoundedCornerShape(16.dp))
            .background(UiTokens.Panel)
            .padding(horizontal = 14.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = stringResource(R.string.hud_gaze_title),
                style = UiType.Value,
                color = UiTokens.Selected,
            )
            Text(
                text = stringResource(R.string.hud_gaze_anchor),
                style = UiType.Body,
                color = UiTokens.TextTertiary,
            )
        }
        Text(
            text = "显示：${model.displayMode.labelZh} · " + when (model.displayMode) {
                SkyDisplayMode.PASSTHROUGH -> "星点叠加真实环境，地面淡出"
                SkyDisplayMode.VR -> "真实环境被星空遮挡"
            },
            style = UiType.Value,
            color = UiTokens.Selected,
        )
        model.modeNote?.let {
            Text(
                text = it,
                style = UiType.Body,
                color = UiTokens.Honest,
            )
        }
        Text(
            text = "UTC " + UTC_CLOCK_FORMAT.format(Instant.ofEpochSecond(unix)) +
                " · LST " + String.format(java.util.Locale.US, "%.2f", lstHours) +
                " h · " + model.siteName,
            style = UiType.Body,
            color = UiTokens.StatusSoft,
        )
        Text(
            text = "太阳 ${Math.round(sunAlt)}° · 月亮 ${Math.round(moonAlt)}° · " +
                "照亮 ${Math.round(moonPhase.illumination * 100)}% ${moonPhase.zh}",
            style = UiType.Body,
            color = UiTokens.TextTertiary,
        )
        Text(
            text = if (visiblePlanets.isEmpty()) {
                "行星：地平线以上无亮行星"
            } else {
                "行星：" + visiblePlanets.joinToString(" · ") {
                    "${it.first} ${Math.round(it.second)}°"
                }
            },
            style = UiType.Body,
            color = UiTokens.TextTertiary,
        )
        Text(
            text = "SDR：" + model.sdrLine,
            style = UiType.Body,
            color = UiTokens.Status,
        )
        if (model.synced && !model.baseReady) {
            Text(
                text = "星表加载中：天球先出，星名与读数稍后补齐；现在可继续看天球或等加载完成。",
                style = UiType.Body,
                color = UiTokens.Honest,
            )
        }
        Text(
            text = stringResource(R.string.hud_gaze_aim, model.aimLabel),
            style = UiType.Body,
            color = UiTokens.TextSecondary,
        )
        model.targetHint?.let {
            Text(
                text = it,
                style = UiType.Body,
                color = UiTokens.Honest,
            )
        }
        val currentLock = model.lock
        if (currentLock == null) {
            Text(
                text = stringResource(R.string.hud_lock_hint),
                style = UiType.Body,
                color = UiTokens.TextTertiary,
            )
        } else {
            val pos = lockAltAz(currentLock, nowUnix, model.lat, model.lon)
            Text(
                text = stringResource(R.string.hud_lock_title, currentLock.label),
                style = UiType.Value,
                color = UiTokens.Selected,
            )
            when {
                pos == null -> Text(
                    text = "目标位置暂不可算。现在可点「取消锁定」恢复自由指向。",
                    style = UiType.Body,
                    color = UiTokens.Honest,
                )
                pos.first < 0.0 -> Text(
                    text = "目标已落到地平线以下（高度 ${Math.round(pos.first)}°）。" +
                        "现在可点「取消锁定」，或等它升起。",
                    style = UiType.Body,
                    color = UiTokens.Honest,
                )
                else -> {
                    lockDetailText(currentLock, nowUnix)?.let {
                        Text(text = it, style = UiType.Body, color = UiTokens.StatusSoft)
                    }
                    currentLock.starName?.let { name ->
                        BaseSky.namedInfo[name]?.note?.takeIf { it.isNotBlank() }?.let { note ->
                            Text(
                                text = if (note.length > 70) note.take(70) + "…" else note,
                                style = UiType.Body,
                                color = UiTokens.TextSecondary,
                            )
                        }
                    }
                    Text(
                        text = stringResource(R.string.hud_lock_source, currentLock.source),
                        style = UiType.Body,
                        color = UiTokens.TextTertiary,
                    )
                }
            }
        }
    }
}

/**
 * 世界锚定的星信息卡：面板实体挂在选中星方向，用户转头时它留在天球上。
 * 字段由 [ImmersiveStarCardModel] 填好，面板本身不算天球，避免和主 HUD 两套读数。
 */
@Composable
private fun ImmersiveStarCard(model: ImmersiveStarCardModel) {
    if (!model.visible) return
    Column(
        modifier = Modifier.fillMaxSize()
            .clip(RoundedCornerShape(16.dp))
            .background(UiTokens.Panel)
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
            text = "仅按本机观察者视角朝向；第二个人站在侧面时读数会变窄。",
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
            com.pico.spatial.core.math.Color4(0.55f, 0.95f, 1f, 1f),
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
                        loadError = "指向镜模型加载失败：${e.message ?: e.javaClass.simpleName}"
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
