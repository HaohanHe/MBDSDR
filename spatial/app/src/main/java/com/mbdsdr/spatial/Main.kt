package com.mbdsdr.spatial

import android.annotation.SuppressLint
import android.app.Application
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.Color
import com.mbdsdr.spatial.sky.BaseSky
import com.mbdsdr.spatial.sky.SkyOrientation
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
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import com.mbdsdr.spatial.sky.quatPointing
import com.pico.spatial.core.ecs.TransformComponent
import com.pico.spatial.core.ecs.Entity
import com.pico.spatial.core.math.Vector3
import com.pico.spatial.tracking.DataProvider
import com.pico.spatial.tracking.hand.HandTrackingData
import com.pico.spatial.tracking.hand.HandTrackingProvider
import java.time.Instant
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import androidx.compose.animation.core.tween
import androidx.compose.animation.core.Animatable
import kotlinx.coroutines.launch
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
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
import com.mbdsdr.spatial.net.PassTrack
import com.mbdsdr.spatial.sdr.SdrRuntimeFormat
import com.mbdsdr.spatial.sdr.SdrRuntimeStatus
import com.mbdsdr.spatial.sky.Selection
import com.mbdsdr.spatial.sky.SkyCanvas
import com.mbdsdr.spatial.sky.SkyTour
import com.mbdsdr.spatial.sky.SkyRender
import com.mbdsdr.spatial.sky.SpectrumCanvas
import com.mbdsdr.spatial.ui.ArchivePanel
import com.mbdsdr.spatial.ui.GatewayPanel
import com.mbdsdr.spatial.ui.HardwareModelGallery
import com.mbdsdr.spatial.ui.LayoutOpKind
import com.mbdsdr.spatial.ui.PassesPanel
import com.mbdsdr.spatial.ui.SdrPanel
import com.mbdsdr.spatial.ui.StationPanel
import com.mbdsdr.spatial.ui.TerrainPreview
import com.mbdsdr.spatial.ui.WindowLayout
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
    val player = MediaPlayerAudioPlayback()
    /** SAF 目录授权与包内音频 URI 只随当前包保存；换包或失败时清空。 */
    var treeUri: Uri? = null
    var audioUri: Uri? = null
    /** 天球「开收」写入的下行频点（MHz）；SDR 面板消费后清空。 */
    var sdrPresetMhz by mutableStateOf<Double?>(null)
    /** SDR 面板上报的运行摘要；天球 HUD 直接读，没有会话时为 null。 */
    var sdrRuntime by mutableStateOf<SdrRuntimeStatus?>(null)
}

private val appState = ObservationState()

/** 停止结果直接驱动 UI；未知时保留错误与重试入口，绝不显示成已停止。 */
private fun stopAudio(state: ObservationState) {
    state.playing = false
    when (val result = state.player.stop()) {
        StopResult.Confirmed -> {
            state.audioStopUnknown = false
            state.audioError = null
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
        Stage(id = "immersive-sky") {
            ImmersiveRoot(state)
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
    }

/**
 * 默认布局复位：关闭三个伴随窗口后按注册的 `placement` 重新打开。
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

/** 主窗口「头顶」：加载与播放入口放在这里，星图画布占据剩余空间。 */
@Composable
private fun SkyWindow(state: ObservationState, modifier: Modifier = Modifier) {
    val context = LocalContext.current
    val navigator = LocalSpatialNavigator.current
    // 伴随窗不再自动开：默认体验是沉浸天球；工作台由 HUD 显式打开。
    DisposableEffect(Unit) {
        onDispose { stopAudio(state) }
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
                state.error = null
            } else {
                state.bundle = null
                state.error = if (text == null) {
                    "无法读取包内 bundle.json（目录中不存在或不可读）"
                } else {
                    state.store.lastError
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
    var nowUnix by remember { mutableStateOf(System.currentTimeMillis() / 1000) }
    LaunchedEffect(Unit) {
        while (true) {
            delay(1000)
            nowUnix = System.currentTimeMillis() / 1000
        }
    }
    BaseSky.load(context)
    val siteLat = bundle?.site?.latDeg ?: 0.0
    val siteLon = bundle?.site?.lonDeg ?: 0.0
    val baseStars = if (showBase) BaseSky.starsFor(nowUnix, siteLat, siteLon) else emptyList()
    val stars = baseStars + skyContent.stars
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
    val pickedInfo = state.selectedStar?.name?.let { BaseSky.namedInfo[it] }

    BoxWithConstraints(modifier = modifier.fillMaxSize()) {
        val widthPx = constraints.maxWidth
        val heightPx = constraints.maxHeight
        SkyCanvas(
            stars = stars,
            totalStars = if (skyAllowed) bundle?.sky?.totalStars ?: 0 else 0,
            truncated = skyAllowed && bundle?.sky?.truncated == true,
            selected = state.selectedStar,
            modifier = Modifier.fillMaxSize().pointerInput(Unit) {
                    detectDragGestures { change, drag ->
                        change.consume()
                        viewAz = ((viewAz - drag.x * viewFov / size.width) % 360 + 360) % 360
                        viewAlt = (viewAlt + drag.y * viewFov / size.height).coerceIn(-8.0, 89.0)
                    }
                },
            loaded = bundle != null,
            emptyHint = SkyFormat.emptyHint(bundle),
            dsos = skyContent.dsos,
            dsoSource = bundle?.sky?.dsoSource,
            dsoHonesty = bundle?.sky?.dsoHonesty,
            baseCount = baseStars.size,
            constellationLines = if (showBase) BaseSky.lines else emptyList(),
            starNames = BaseSky.namedZh,
            showLines = showLines,
            showLabels = showLabels,
            reveal = reveal.value,
            firstPerson = true,
            centerAz = viewAz,
            centerAlt = viewAlt,
            fov = viewFov,
            baseNote = if (showBase) {
                "底图：HYG v4.1 真实星表 V≤6.0 · J2000 · 未含岁差/自行/折射 · " +
                    (if (bundle?.site?.latDeg != null) "包内站址" else "示例站址 0,0")
            } else {
                null
            },
            onTap = { x, y ->
                val dots = SkyRender.plan(stars, widthPx, heightPx)
                state.selectedStar = Selection.pick(dots, x, y)?.star
            },
        )

        /* 指星即答：点一颗星，告诉不懂的人它是什么、多远、一句人话的故事。 */
        PointingScope(
            modelId = pointerModel,
            azDeg = state.selectedStar?.azDeg,
            altDeg = state.selectedStar?.altDeg,
            modifier = Modifier.align(Alignment.Center).offset(x = 760.dp, y = (-60).dp)
                .size(200.dp, 260.dp),
        )
        if (state.selectedStar != null) {
            val sel = state.selectedStar!!
            val info = pickedInfo
            Column(
                modifier = Modifier.align(Alignment.Center).offset(x = 760.dp, y = 330.dp)
                    .widthIn(max = 300.dp)
                    .clip(RoundedCornerShape(18.dp))
                    .background(Color(0xE60A1024))
                    .padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = info?.zh ?: sel.name ?: "未命名星",
                    style = PicoTheme.typography.headlineSmall,
                    color = Color(0xFFF4EAD8),
                )
                Text(
                    text = (sel.name ?: "") + " · " +
                        (BaseSky.starConstellation[sel.name]?.let { BaseSky.constellationZh[it] } ?: "星座未知"),
                    style = PicoTheme.typography.bodySmall,
                    color = Color(0xFFF5C76A),
                )
                Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                    Column {
                        Text(text = String.format("%.2f", sel.mag ?: Double.NaN), style = PicoTheme.typography.bodyLarge, color = Color(0xFF59E3FF))
                        Text(text = "视星等", style = PicoTheme.typography.bodySmall, color = Color(0x99F4EAD8))
                    }
                    Column {
                        Text(text = info?.ly?.let { String.format("%.1f", it) } ?: "缺测", style = PicoTheme.typography.bodyLarge, color = Color(0xFF59E3FF))
                        Text(text = "光年", style = PicoTheme.typography.bodySmall, color = Color(0x99F4EAD8))
                    }
                    Column {
                        Text(text = info?.sp ?: "缺测", style = PicoTheme.typography.bodyLarge, color = Color(0xFF59E3FF))
                        Text(text = "光谱", style = PicoTheme.typography.bodySmall, color = Color(0x99F4EAD8))
                    }
                }
                Text(
                    text = info?.note ?: "该星在 HYG v4.1 中无专名注记；读数来自星表原值。",
                    style = PicoTheme.typography.bodySmall,
                    color = Color(0xB8F4EAD8),
                )
                Text(
                    text = "想把它交给望远镜/云台：桌面端已把指向做成工具（tool call），选定即指向、接收、解调一条链。",
                    style = PicoTheme.typography.bodySmall,
                    color = Color(0x99F4EAD8),
                )
            }
        }

        /* 控制坞：暗玻璃、可滚、常驻；天空才是主角。 */
        Column(
            modifier = Modifier.align(Alignment.Center).offset(y = 680.dp)
                .widthIn(max = 900.dp).heightIn(max = 300.dp)
                .clip(RoundedCornerShape(18.dp))
                .background(Color(0xD90A1024))
                .verticalScroll(dockScroll)
                .padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
            horizontalAlignment = Alignment.Start,
        ) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(text = "选择观测包目录", onClick = { picker.launch(null) })
                Pill(text = "复位布局", onClick = { resetWindowLayout(navigator) })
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
                Pill(text = "沉浸模式", onClick = {
                    immersiveScope.launch { navigator.openStage("immersive-sky", style = StageStyle.Full) }
                })
                Pill(text = "张开双臂", onClick = { revealTrigger++ })
                Pill(text = "抬头", onClick = { viewAlt = (viewAlt + 10).coerceIn(-8.0, 89.0) })
                Pill(text = "低头", onClick = { viewAlt = (viewAlt - 10).coerceIn(-8.0, 89.0) })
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
                text = if (bundle == null) "底图·真实星表" else state.store.description(),
                style = PicoTheme.typography.bodySmall,
                color = Color(0x99F4EAD8),
            )
            state.error?.let {
                Text(text = it, style = PicoTheme.typography.bodySmall, color = PicoTheme.colorScheme.error)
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
                )
            }
            if (showTerrain) {
                Text(
                    text = "地形三维预览（示意地景，不参与天文计算）",
                    style = PicoTheme.typography.bodySmall,
                    color = Color(0xB8F4EAD8),
                )
                TerrainPreview()
            }
            if (showHardwareModels) {
                Text(
                    text = "硬件模型演示画廊（六件本地程序化 GLB）",
                    style = PicoTheme.typography.bodySmall,
                    color = Color(0xB8F4EAD8),
                )
                HardwareModelGallery()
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
                        style = PicoTheme.typography.bodySmall,
                    )
                }
            }
            if (audio != null && audioUri == null) {
                Text(
                    text = "包内录音不存在或路径无效",
                    style = PicoTheme.typography.bodySmall,
                    color = PicoTheme.colorScheme.error,
                )
            }
            state.audioError?.let {
                Text(text = it, style = PicoTheme.typography.bodySmall, color = PicoTheme.colorScheme.error)
            }
            Text(
                text = selectionText(state.selectedStar),
                style = PicoTheme.typography.bodySmall,
                color = Color(0xFFF5C76A),
            )
        }
    }
}

/** 暗玻璃坞里的胶囊按钮：_on_ 态借金色，未态借纸白，反馈即时。 */
@Composable
private fun Pill(text: String, on: Boolean = false, onClick: () -> Unit) {
    Text(
        text = text,
        modifier = Modifier
            .clip(RoundedCornerShape(999.dp))
            .background(if (on) Color(0x33F5C76A) else Color(0x1FFFFFFF))
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 7.dp),
        style = PicoTheme.typography.bodySmall,
        color = if (on) Color(0xFFF5C76A) else Color(0xE6F4EAD8),
    )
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
        Text(text = "听见", style = PicoTheme.typography.bodyLarge)
        if (info != null) {
            Text(
                text = "${info.recordedAt} · 中心 ${info.centerFreq} · 采样 ${info.sampleRate} · ${info.source}",
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelSecondaryAlpha,
            )
            Text(
                text = info.event,
                style = PicoTheme.typography.bodySmall,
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
                style = PicoTheme.typography.bodySmall,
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
    override fun onCreate() {
        super.onCreate()
        launch(::mainApp)
    }
}

@SuppressLint("CustomSplashScreen") class LaunchActivity : SpatialLaunchActivity()

/** 沉浸 Full Space 的承载 Activity（manifest 挂 pico.spatial.stage.id）。 */
@SuppressLint("CustomSplashScreen") class ImmersiveActivity : SpatialLaunchActivity()
/**
 * 沉浸主体验：Full Space 里整个空间即真实天球。
 * 头部转动由 SDK 相机天然承担；瞄准用 HUD 步进（方位/高度），
 * 瞄准方向反解赤道坐标后角距匹配命名星——「指哪颗，说哪颗」。
 * 所有读数来自 BaseSky 真实星表；无命名星时如实说「无命名星」。
 */
@Composable
private fun ImmersiveRoot(state: ObservationState) {
    val context = LocalContext.current
    BaseSky.load(context)
    val holder = remember { SkySphereHolder() }
    var skyBuilt by remember { mutableStateOf(false) }
    var nowUnix by remember { mutableStateOf(System.currentTimeMillis() / 1000) }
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
    LaunchedEffect(Unit) {
        while (true) {
            delay(1000)
            if (running) nowUnix += rate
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
    val utcText = DateTimeFormatter.ofPattern("HH:mm:ss")
        .withZone(ZoneOffset.UTC)
        .format(Instant.ofEpochSecond(nowUnix))
    val lstHours = BaseSky.lstDeg(nowUnix, lon) / 15.0

    // 手部瞄准：抬起手/食指指向天空，直接用 AimPose 射线反解方位高度。
    // 不支持/未授权时如实报状态，HUD 步进仍可用（绝不假装手部已就绪）。
    var handAz by remember { mutableStateOf<Double?>(null) }
    var handAlt by remember { mutableStateOf<Double?>(null) }
    var handStatus by remember { mutableStateOf("未启动") }
    var followHand by remember { mutableStateOf(true) }
    val handProvider = remember { HandTrackingProvider() }
    DisposableEffect(Unit) {
        val listener = DataProvider.DataListener<HandTrackingData> { data ->
            val aim = data.rightAim?.takeIf { it.isReady } ?: data.leftAim?.takeIf { it.isReady }
            if (aim != null) {
                val (alt, az) = SkyOrientation.azAltFromWorld(
                    aim.aimPose.rotation.rotateVector(Vector3.FORWARD),
                )
                handAlt = alt
                handAz = az
            } else {
                // 手离开视野就清掉旧方向：不能拿上一帧的指向继续冒充「正在指」。
                handAz = null
                handAlt = null
            }
        }
        handProvider.addListener(listener)
        val started = runCatching { handProvider.start() }.getOrNull()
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
        onDispose {
            handProvider.removeListener(listener)
            handProvider.stop()
        }
    }
    val effectiveAz = if (followHand) handAz ?: aimAz else aimAz
    val effectiveAlt = if (followHand) handAlt ?: aimAlt else aimAlt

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
            tourNote = "导览 ${tourIndex + 1}/${tour.size}：${current.zh} 位置暂不可算，已停止跟随"
            return@LaunchedEffect
        }
        if (moved.altDeg >= 0.0) {
            aimAz = moved.azDeg
            aimAlt = moved.altDeg.coerceIn(0.0, 89.0)
            tourNote = "导览 ${tourIndex + 1}/${tour.size}：${moved.zh}（${moved.kind}）" +
                String.format(java.util.Locale.US, " %.0f°", moved.altDeg)
        } else {
            tourFollowing = false
            tourNote = "导览 ${tourIndex + 1}/${tour.size}：${current.zh} 已落到地平线下，" +
                "按「下一站」换目标"
        }
    }
    val passTrack = state.gatewaySnapshot.nextPassTrack
    val passPhase = PassTrack.phase(passTrack, nowUnix)
    // 新的一条过境（或刷新出空表）就别再显示上一条的「已结束」提示。
    LaunchedEffect(passTrack) { passNote = null }
    LaunchedEffect(nowUnix, followPass, passTrack, passPhase) {
        if (followPass) {
            if (passPhase == PassTrack.Phase.AFTER) {
                // 过境结束后不再夹在最后一个点假装还在跟；明确停手并留提示。
                followPass = false
                passNote = "${state.gatewaySnapshot.nextPassName} 已结束过境，已停止跟随" +
                    "（回工作台刷新过境）"
                return@LaunchedEffect
            }
            PassTrack.pointAt(passTrack, nowUnix)?.let { (az, el) ->
                followHand = false
                if (el >= 0.0) {
                    aimAz = az
                    aimAlt = el.coerceIn(0.0, 89.0)
                }
            }
        }
    }

    val bucket = nowUnix / 60
    LaunchedEffect(bucket, lat, lon) {
        holder.setRotation(SkyOrientation.quatFor(nowUnix, lat, lon))
    }
    LaunchedEffect(lines, labels) { holder.setVariant(lines, labels) }
    // 太阳/月亮每 60 秒重算一次；低精度公式只用于亮标记，不用于精密指向。
    LaunchedEffect(nowUnix / 60, lat, lon, skyBuilt) {
        if (!skyBuilt) return@LaunchedEffect
        val (sunRa, sunDec) = SolarSystem.sunRaDec(nowUnix)
        val (sunAlt, sunAz) = BaseSky.altAz(sunRa, sunDec, lat, lon, nowUnix)
        holder.setBody("sun", sunAz, sunAlt, 0.9f, com.pico.spatial.core.math.Color4(1f, 0.82f, 0.25f, 1f))
        val (moonRa, moonDec) = SolarSystem.moonRaDec(nowUnix)
        val (moonAlt, moonAz) = BaseSky.altAz(moonRa, moonDec, lat, lon, nowUnix)
        holder.setBody("moon", moonAz, moonAlt, 0.8f, com.pico.spatial.core.math.Color4(0.9f, 0.92f, 1f, 1f))
    }
    val planetAltAz = remember(nowUnix / 60, lat, lon) {
        SolarSystem.planets(nowUnix).map { body ->
            val (alt, az) = BaseSky.altAz(body.raDeg, body.decDeg, lat, lon, nowUnix)
            Triple(body, alt, az)
        }
    }
    LaunchedEffect(planetAltAz, skyBuilt) {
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
            holder.setBody("planet-${body.id}", az, alt, radius, color)
        }
    }
    // 过境卫星在天球上的亮标记：只在轨迹时间窗内且在地平线以上出现。
    // 轨迹外不夹端点，避免「卫星停在地平线上不动」的假象。
    LaunchedEffect(nowUnix, passTrack, skyBuilt) {
        if (!skyBuilt) return@LaunchedEffect
        val point = PassTrack.visiblePoint(passTrack, nowUnix)
        holder.setBody(
            "pass-sat",
            point?.first ?: 0.0,
            point?.second ?: -90.0,
            0.45f,
            com.pico.spatial.core.math.Color4(0.55f, 0.95f, 1f, 1f),
        )
    }
    // 过境弧线：把整条轨迹里地平线以上的采样点画成暗青小点，
    // 让人看见它从哪边升起、落到哪边；没有轨迹就全部移到看不见的位置。
    // 过境结束后不再留着整段弧：没有移动点时，静止的弧容易被误读成「它还在这条线上」。
    val passArc = remember(passTrack, passPhase) {
        if (passPhase == PassTrack.Phase.AFTER) emptyList()
        else PassTrack.visibleArc(passTrack)
    }
    LaunchedEffect(passArc, skyBuilt) {
        if (!skyBuilt) return@LaunchedEffect
        for (i in 0 until 24) {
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
    LaunchedEffect(effectiveAz, effectiveAlt) { holder.setAim(effectiveAz, effectiveAlt) }

    val aimEq = SkyOrientation.eqFromWorld(
        SkyOrientation.worldDir(effectiveAz, effectiveAlt), nowUnix, lat, lon,
    )
    val aimed = BaseSky.nearestNamed(aimEq.first, aimEq.second, 4.0)
    val aimedBody = SolarSystem.nearestBody(aimEq.first, aimEq.second, nowUnix, 4.0)
    val info = aimed?.let { BaseSky.namedInfo[it] }
    val aimLabel = aimedBody?.let {
        val kind = when (it.id) {
            "sun" -> "太阳"
            "moon" -> "月亮"
            else -> "行星"
        }
        "${it.zh}（$kind）"
    } ?: aimed?.let { BaseSky.namedInfo[it]?.zh ?: it }
        ?: "无命名星/行星（角距 4° 内）"

    Box(modifier = Modifier.size(2400.dp, 1400.dp)) {
        SpatialView(modifier = Modifier.fillMaxSize()) { content, _ ->
            holder.build(content)
            skyBuilt = true
        }

        Text(
            text = "星穹 · 整个空间即天球",
            modifier = Modifier.align(Alignment.TopStart).padding(20.dp),
            style = PicoTheme.typography.bodyLarge,
            color = Color(0xE6F4EAD8),
        )
        Column(
            modifier = Modifier.align(Alignment.TopEnd).padding(20.dp),
            horizontalAlignment = Alignment.End,
        ) {
            Text(
                text = "底图 HYG v4.1 真实星表 V≤6.0 · J2000 · 未含岁差/自行/折射 · $siteName",
                style = PicoTheme.typography.bodySmall,
                color = Color(0x99F4EAD8),
            )
            Text(
                text = "UTC $utcText · LST ${String.format("%.2f", lstHours)} h",
                style = PicoTheme.typography.bodySmall,
                color = Color(0x99F4EAD8),
            )
            if (gateway.authorityClockText.isNotBlank()) {
                Text(
                    text = gateway.authorityClockText,
                    style = PicoTheme.typography.bodySmall,
                    color = Color(0x99F4EAD8),
                )
            }
            if (gateway.weatherText.isNotBlank()) {
                Text(
                    text = gateway.weatherText,
                    style = PicoTheme.typography.bodySmall,
                    color = Color(0x99F4EAD8),
                )
            }
            if (gateway.tonightText.isNotBlank()) {
                Text(
                    text = "今夜：${gateway.tonightText}",
                    style = PicoTheme.typography.bodySmall,
                    color = Color(0x99F4EAD8),
                )
            }
            val (sunRaNow, sunDecNow) = SolarSystem.sunRaDec(nowUnix)
            val sunAltNow = BaseSky.altAz(sunRaNow, sunDecNow, lat, lon, nowUnix).first
            val (moonRaNow, moonDecNow) = SolarSystem.moonRaDec(nowUnix)
            val moonAltNow = BaseSky.altAz(moonRaNow, moonDecNow, lat, lon, nowUnix).first
            val moonPhase = SolarSystem.moonPhase(nowUnix)
            Text(
                text = "太阳 ${String.format("%.0f", sunAltNow)}° · 月亮 " +
                    "${String.format("%.0f", moonAltNow)}° · 照亮 " +
                    "${String.format("%.0f", moonPhase.illumination * 100)}% · " +
                    "${moonPhase.zh}（低精度）",
                style = PicoTheme.typography.bodySmall,
                color = Color(0x99F4EAD8),
            )
            val visiblePlanets = planetAltAz.filter { it.second >= 0.0 }
            Text(
                text = if (visiblePlanets.isEmpty()) {
                    "可见行星：无（都在地平线下）"
                } else {
                    "可见行星：" + visiblePlanets.joinToString(" · ") {
                        "${it.first.zh} ${String.format("%.0f", it.second)}°"
                    }
                },
                style = PicoTheme.typography.bodySmall,
                color = Color(0x99F4EAD8),
            )
            Text(
                text = "SDR：" + SdrRuntimeFormat.line(state.sdrRuntime),
                style = PicoTheme.typography.bodySmall,
                color = Color(0x99F4EAD8),
            )
            if (bundleSite?.latDeg == null && gwSite == null) {
                Text(
                    text = "示例站址 0,0：不是你所在地，方位不代表你家窗外；" +
                        "请在工作台加载观测包或配对权威端",
                    style = PicoTheme.typography.bodySmall,
                    color = Color(0xFFF5C76A),
                )
            }
        }

        if (info != null) {
            Column(
                modifier = Modifier.align(Alignment.CenterEnd).padding(20.dp)
                    .widthIn(max = 320.dp)
                    .clip(RoundedCornerShape(18.dp))
                    .background(Color(0xE60A1024))
                    .padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = info.zh ?: aimed ?: "",
                    style = PicoTheme.typography.headlineSmall,
                    color = Color(0xFFF4EAD8),
                )
                Text(
                    text = (aimed ?: "") + " · " +
                        (BaseSky.starConstellation[aimed]?.let { BaseSky.constellationZh[it] } ?: "星座未知"),
                    style = PicoTheme.typography.bodySmall,
                    color = Color(0xFFF5C76A),
                )
                Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                    Column {
                        Text(text = String.format("%.2f", info.mag ?: Double.NaN), style = PicoTheme.typography.bodyLarge, color = Color(0xFF59E3FF))
                        Text(text = "视星等", style = PicoTheme.typography.bodySmall, color = Color(0x99F4EAD8))
                    }
                    Column {
                        Text(text = info.ly?.let { String.format("%.1f", it) } ?: "缺测", style = PicoTheme.typography.bodyLarge, color = Color(0xFF59E3FF))
                        Text(text = "光年", style = PicoTheme.typography.bodySmall, color = Color(0x99F4EAD8))
                    }
                    Column {
                        Text(text = info.sp ?: "缺测", style = PicoTheme.typography.bodyLarge, color = Color(0xFF59E3FF))
                        Text(text = "光谱", style = PicoTheme.typography.bodySmall, color = Color(0x99F4EAD8))
                    }
                }
                Text(
                    text = info.note ?: "该星在 HYG v4.1 中无专名注记；读数来自星表原值。",
                    style = PicoTheme.typography.bodySmall,
                    color = Color(0xB8F4EAD8),
                )
            }
        }

        Column(
            modifier = Modifier.align(Alignment.BottomCenter).fillMaxWidth().padding(16.dp)
                .clip(RoundedCornerShape(18.dp))
                .background(Color(0xD90A1024))
                .padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(text = if (running) "暂停" else "继续", on = !running, onClick = { running = !running })
                Pill(text = "回到此刻", onClick = {
                    nowUnix = System.currentTimeMillis() / 1000; rate = 1; running = true
                    clearTour()
                })
                Pill(text = "倍率 ×$rate", onClick = {
                    rate = when (rate) { 1 -> 60; 60 -> 600; 600 -> 3600; 3600 -> -60; else -> 1 }
                    // 时间倍率一改，导览的「此刻」就变了；清空重算，不指旧位置。
                    clearTour()
                })
                Pill(text = "复位", onClick = {
                    nowUnix = System.currentTimeMillis() / 1000; rate = 1; running = true
                    aimAz = 180.0; aimAlt = 30.0; lines = true; labels = true; siteIdx = 0
                    followHand = true; clearTour()
                })
                Pill(text = "随机一夜", onClick = {
                    followHand = false
                    clearTour()
                    nowUnix = System.currentTimeMillis() / 1000 - (Math.random() * 6 * 3600).toLong()
                    val n = BaseSky.namedZh.keys.toList().let { it[(Math.random() * it.size).toInt()] }
                    BaseSky.namedAltAz(n, lat, lon, nowUnix)?.let {
                        aimAz = it.second; aimAlt = it.first.coerceIn(5.0, 85.0)
                    }
                })
                Pill(text = if (tour.isEmpty()) "今夜导览" else "下一站", onClick = {
                    if (tour.isEmpty()) {
                        val stops = SkyTour.tonight(nowUnix, lat, lon)
                        if (stops.isEmpty()) {
                            tourNote = "这一刻没有地平线以上的亮目标"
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
                Pill(text = "工作台", onClick = {
                    // 主窗（SDR/网关/录音都在这里）只能通过 LaunchActivity 打开；
                    // DefaultWindowContainer 没有可用的 openWindowContainer tag。
                    runCatching {
                        context.startActivity(Intent(context, LaunchActivity::class.java))
                    }
                })
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(text = "连线", on = lines, onClick = { lines = !lines })
                Pill(text = "星名", on = labels, onClick = { labels = !labels })
                Pill(text = if (followHand) "手随" else "手随关", on = followHand,
                    onClick = {
                        followHand = !followHand
                        if (followHand) releaseTour()
                    })
                Pill(text = "站址 · $siteName", onClick = { siteIdx = (siteIdx + 1) % sites.size })
                if (gateway.fusedAzDeg != null) {
                    Pill(text = "按手机指", onClick = {
                        val target = GatewayFormat.fusedAimTarget(gateway, nowUnix)
                        if (target == null) {
                            val age = nowUnix - gateway.fuseUpdatedUnix
                            aimNote = "融合位姿已陈旧（${age.coerceAtLeast(0)} 秒前），" +
                                "回工作台「刷新融合」再试"
                        } else {
                            followHand = false
                            followPass = false
                            clearTour()
                            aimAz = target.first
                            aimAlt = target.second.coerceIn(0.0, 89.0)
                            aimNote = "已按手机融合位姿瞄准：方位 " +
                                String.format(java.util.Locale.US, "%.1f", target.first) +
                                "° · 高度 " +
                                String.format(java.util.Locale.US, "%.1f", target.second) + "°"
                        }
                    })
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(text = "方位 −10°", onClick = {
                    followHand = false; releaseTour()
                    aimAz = ((aimAz - 10) % 360 + 360) % 360
                })
                Pill(text = "方位 +10°", onClick = {
                    followHand = false; releaseTour(); aimAz = (aimAz + 10) % 360
                })
                Pill(text = "高度 −5°", onClick = {
                    followHand = false; releaseTour()
                    aimAlt = (aimAlt - 5).coerceIn(0.0, 89.0)
                })
                Pill(text = "高度 +5°", onClick = {
                    followHand = false; releaseTour()
                    aimAlt = (aimAlt + 5).coerceIn(0.0, 89.0)
                })
            }
            Text(
                text = "瞄准（${if (followHand && handAz != null) "手部" else "HUD"}）" +
                    " az ${String.format("%.0f", effectiveAz)}° / alt ${String.format("%.0f", effectiveAlt)}° → " +
                    aimLabel,
                style = PicoTheme.typography.bodySmall,
                color = Color(0xFFF5C76A),
            )
            aimNote?.let {
                Text(
                    text = it,
                    style = PicoTheme.typography.bodySmall,
                    color = Color(0xFFFFB86B),
                )
            }
            tourNote?.let {
                Text(
                    text = it,
                    style = PicoTheme.typography.bodySmall,
                    color = Color(0xFF59E3FF),
                )
            }
            Text(
                text = "手部追踪：$handStatus",
                style = PicoTheme.typography.bodySmall,
                color = Color(0x99F4EAD8),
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
                    " · 回工作台刷新过境"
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
                        style = PicoTheme.typography.bodySmall,
                        color = Color(0xFF59E3FF),
                    )
                    Pill(text = if (track.isEmpty()) "对准 AOS" else "对准此刻", onClick = {
                        if (passPhase == PassTrack.Phase.AFTER) {
                            // 夹在最后一个点会让人以为「此刻还在那」，明确拒绝。
                            passNote = "过境已结束，未改瞄准（回工作台刷新过境）"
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
                            text = if (followPass) "跟过境" else "跟过境关",
                            on = followPass,
                            onClick = {
                                if (!followPass && passPhase == PassTrack.Phase.AFTER) {
                                    passNote = "过境已结束，不能继续跟随（回工作台刷新过境）"
                                } else {
                                    followPass = !followPass
                                    followHand = false
                                    if (followPass) clearTour()
                                }
                            },
                        )
                    }
                    if (downlinkHz != null) {
                        Pill(text = "开收", onClick = {
                            state.sdrPresetMhz = downlinkHz / 1e6
                            runCatching {
                                context.startActivity(
                                    Intent(context, LaunchActivity::class.java),
                                )
                            }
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
                        style = PicoTheme.typography.bodySmall,
                        color = Color(0xFFFFB86B),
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
                        style = PicoTheme.typography.bodySmall,
                        color = Color(0xFF9BE9FF),
                    )
                }
            }
        }
    }
}

/** 右侧指向镜：真实程序化 GLB（望远镜/八木），选中星后镜筒指向它。 */
@Composable
private fun PointingScope(modelId: String, azDeg: Double?, altDeg: Double?, modifier: Modifier) {
    val holder = remember(modelId) { mutableStateOf<Entity?>(null) }
    SpatialView(modifier = modifier) { content, _ ->
        if (holder.value == null) {
            val e = Entity.load("asset://models/$modelId.glb")
            e.components.get(TransformComponent::class.java)?.position = Vector3(0f, -0.4f, -2.5f)
            content.addEntity(e)
            holder.value = e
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
