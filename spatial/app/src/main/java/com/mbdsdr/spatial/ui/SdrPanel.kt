package com.mbdsdr.spatial.ui

import android.content.Context
import android.os.SystemClock
import android.util.Log
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.mbdsdr.spatial.audio.LiveAudioSink
import com.mbdsdr.spatial.appLifecycle
import com.mbdsdr.spatial.audio.SpatialAudioAnchor
import com.mbdsdr.spatial.dsp.AmDemodulator
import com.mbdsdr.spatial.dsp.AptDecoder
import com.mbdsdr.spatial.dsp.DemodMode
import com.mbdsdr.spatial.dsp.IqAudioDemodulator
import com.mbdsdr.spatial.dsp.NfmDemodulator
import com.mbdsdr.spatial.dsp.SstvImageDecoder
import com.mbdsdr.spatial.dsp.SstvRobot36Decoder
import com.mbdsdr.spatial.dsp.SstvRobot72Decoder
import com.mbdsdr.spatial.dsp.WfmDemodulator
import com.mbdsdr.spatial.net.DeviceGatewayClient
import com.mbdsdr.spatial.net.GATEWAY_AUTH_INVALID_MESSAGE
import com.mbdsdr.spatial.net.GatewayController
import com.mbdsdr.spatial.net.PassTrack
import com.mbdsdr.spatial.net.TrackPoint
import com.mbdsdr.spatial.sdr.DeviceGatewaySdrPort
import com.mbdsdr.spatial.sdr.IqWavReader
import com.mbdsdr.spatial.sdr.RecordedAptDecoder
import com.mbdsdr.spatial.sdr.RecordedSstvDecoder
import com.mbdsdr.spatial.sdr.LinkModeHint
import com.mbdsdr.spatial.sdr.IqWavRecorder
import com.mbdsdr.spatial.sdr.SdrBookmark
import com.mbdsdr.spatial.sdr.SdrBookmarkCodec
import com.mbdsdr.spatial.sdr.SdrFormat
import com.mbdsdr.spatial.dsp.SstvVisDetector
import com.mbdsdr.spatial.sdr.SdrRuntimeStatus
import com.mbdsdr.spatial.sdr.SdrSession
import com.mbdsdr.spatial.sdr.SdrSource
import com.mbdsdr.spatial.sdr.UsbSdrSession
import com.mbdsdr.spatial.sdr.usb.LocalSdrHub
import com.mbdsdr.spatial.sdr.WaterfallBuffer
import com.mbdsdr.spatial.sdr.iqWavSummary
import com.mbdsdr.spatial.sdr.playRecordedSpectrum
import com.mbdsdr.spatial.sdr.readSpectrumLoop
import com.pico.spatial.ui.design.Button
import com.pico.spatial.ui.design.Text
import com.pico.spatial.ui.design.TextField
import com.mbdsdr.spatial.ui.UiTokens
import com.mbdsdr.spatial.ui.UiType
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.util.concurrent.atomic.AtomicReference

/**
 * 头显直连 SDR 的最小面板（M4.2）：申请授权 → 连接 rtl_tcp → 调谐 → 画幅度谱。
 *
 * 诚实边界：
 * * 只有 `headset` 角色可用；未配对/非 headset 直接写原因，不发请求。
 * * 频率由用户输入（MHz），不在本地面板里猜「该听什么」。
 * * 画的是**按峰值归一化**的相对幅度，不是 dBm，也没有天线/滤波校准。
 * * 停止/离开窗口会关闭连接并释放授权；释放失败会保留同一会话供重试，清理完成前不开放新会话。
 * * 没有后台服务、不自动重连。
 */
@Composable
fun SdrPanel(
    gateway: GatewayController,
    modifier: Modifier = Modifier,
    presetMhz: Double? = null,
    /** 天球「开收」带来的链路模式（sstv/apt/nfm…）；只做提示，不自动开始。 */
    presetMode: String? = null,
    onPresetConsumed: () -> Unit = {},
    passName: String = "",
    passTrack: List<TrackPoint> = emptyList(),
    passDownlinkHz: Double? = null,
    onStatus: (SdrRuntimeStatus?) -> Unit = {},
    /** 把最新一帧实时频谱交给外层（沉浸小窗复用）；停止时回传空数组。 */
    onSpectrum: (FloatArray) -> Unit = {},
    /** 有可用 3D 场景时，实时音频挂到这颗空间节点；null 时如实降级为 2D。 */
    audioAnchor: SpatialAudioAnchor? = null,
    /** 只听窗口：保留频率、接收、收听和大频谱；录制/解码/多普勒等高级项折叠。 */
    compact: Boolean = false,
    onExitCompact: (() -> Unit)? = null,
    onOpenFullControls: (() -> Unit)? = null,
) {
    var freqText by remember { mutableStateOf("145.800") }
    // 增益留空＝AGC；PPM 默认 0。两者都在「开始接收」时下发，运行中改不生效。
    var gainText by remember { mutableStateOf("") }
    var ppmText by remember { mutableStateOf("0") }
    // 天球「开收」带来的下行频点与链路：只预填，不自动开始（接收仍要人确认）。
    // 链路模式只映射成人话提示，不按默认值猜解调。
    var linkHint by remember { mutableStateOf<LinkModeHint.Hint?>(null) }
    // 用户从工作台候选 chip 挑的那条下行（Hz）。多链路星的 `/passes` 不给
    // 单一 `downlink_hz`，不记住这个就会「刚选完却说没有下行频点」。
    // 按过境名重置：换了一条过境还带着上一颗星的频点会算错多普勒对象。
    var pickedLinkHz by remember(passName) { mutableStateOf<Double?>(null) }
    LaunchedEffect(presetMhz, presetMode) {
        val mhz = presetMhz
        if (mhz != null && mhz.isFinite() && mhz > 0.0) {
            freqText = String.format(java.util.Locale.US, "%.3f", mhz)
            linkHint = LinkModeHint.forMode(presetMode)
            pickedLinkHz = mhz * 1e6
            onPresetConsumed()
        }
    }
    var running by remember { mutableStateOf(false) }
    var status by remember {
        mutableStateOf("未连接：先在网关面板配对；点「开始接收」会申请 SDR 授权")
    }
    var spectrum by remember { mutableStateOf(FloatArray(0)) }
    // 峰-噪裕度只用于 HUD 诊断，约每秒更新一次；样本不足/无会话时保持 null。
    var peakToNoiseDb by remember { mutableStateOf<Double?>(null) }
    var lastDiagAtMs by remember { mutableStateOf(0L) }
    var receivedFrame by remember { mutableStateOf(false) }
    var connectStartedAtMs by remember { mutableStateOf(0L) }
    var tunedCenterHz by remember { mutableStateOf(0L) }
    var tunedSampleRateHz by remember {
        mutableStateOf(SdrSession.DEFAULT_SAMPLE_RATE_HZ)
    }
    var session by remember { mutableStateOf<SdrSource?>(null) }
    var pendingSession by remember { mutableStateOf<SdrSource?>(null) }
    // 本地 SDR 直插（U2）：默认仍走网关 rtl_tcp；用户切到本地源且设备已授权才用 USB。
    var localSource by remember { mutableStateOf(false) }
    var sessionGeneration by remember { mutableStateOf(0L) }
    var sessionOperation by remember { mutableStateOf(0L) }
    var cleanupContext by remember { mutableStateOf<String?>(null) }
    var job by remember { mutableStateOf<Job?>(null) }
    // 瀑布：256 列 × 48 行，够看清滚动趋势又不至于每帧画几万个矩形。
    val waterfall = remember { WaterfallBuffer(columns = 256, rows = 48) }
    var waterfallTick by remember { mutableStateOf(0) }
    // 收听期间每秒把声源方向贴到过境卫星此刻方位；不在听时不跑，不额外重组整窗。
    var audioDirectionJob by remember { mutableStateOf<Job?>(null) }
    val scope = rememberCoroutineScope()
    // 方向跟随要读最新过境轨迹，不能一直用点「收听」那一刻捕获的旧列表。
    val passTrackNow by rememberUpdatedState(passTrack)
    val passNameNow by rememberUpdatedState(passName)

    fun newCoordinator(): SdrPanelSessionCoordinator<SdrSource> {
        lateinit var coordinator: SdrPanelSessionCoordinator<SdrSource>
        coordinator = SdrPanelSessionCoordinator(
            cleanupScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
            cleanupDispatcher = Dispatchers.IO,
            closeSession = { it.close() },
            onDisposeFailure = { error ->
                SdrPanelSessionRegistry.retain(gateway, coordinator)
                Log.e("SdrPanel", "SDR 销毁清理失败，授权释放未确认", error)
            },
        )
        return coordinator
    }

    // 销毁后释放失败时，面板注册表继续持有同一会话；重建面板直接恢复重试入口。
    var coordinator by remember(gateway) {
        mutableStateOf(SdrPanelSessionRegistry.existing(gateway) ?: newCoordinator())
    }
    var cleanupFailed by remember(gateway) {
        mutableStateOf(coordinator.cleanupFailed)
    }
    var stopping by remember(gateway) {
        mutableStateOf(coordinator.cleanupFailed)
    }

    // 基带录制：录的是未解调的原始 IQ8（标准 WAV），不是解调后的音频；
    // 文件放在应用私有外部目录 iq/，不需要存储权限，卸载即清理。
    val context = LocalContext.current
    // 本地 SDR 直插（U2）：只有「本地设备」卡里授权了 RTL2832U，源切换 chip 才出现。
    val localUsbAvailable = LocalSdrHub.device != null
    val bookmarkPrefs = remember {
        context.getSharedPreferences("sdr_bookmarks", Context.MODE_PRIVATE)
    }
    var bookmarks by remember {
        mutableStateOf(SdrBookmarkCodec.decode(bookmarkPrefs.getString("items", null)))
    }
    val recorderRef = remember { AtomicReference<IqWavRecorder?>(null) }
    val recordWriteError = remember { AtomicReference<String?>(null) }
    var recording by remember { mutableStateOf(false) }
    var recordBytes by remember { mutableStateOf(0L) }
    var recordGeneration by remember { mutableStateOf(0L) }
    var recordText by remember {
        mutableStateOf("未录制：可把原始 IQ8 存成 WAV（未解调，供离线分析）")
    }

    // 回放：只把已录 WAV 重新画成频谱/瀑布，不解调；与实时接收互斥。
    var playbackJob by remember { mutableStateOf<Job?>(null) }
    var playing by remember { mutableStateOf(false) }
    var playbackText by remember { mutableStateOf<String?>(null) }

    // 离线 SSTV：录制 IQ8 → NFM → VIS → Robot 36/72；与接收/回放/录制互斥。
    var offlineJob by remember { mutableStateOf<Job?>(null) }
    var offlineText by remember { mutableStateOf<String?>(null) }
    var offlineStartedAtMs by remember { mutableStateOf(0L) }
    var offlineResult by remember { mutableStateOf<RecordedSstvDecoder.Result?>(null) }
    var offlineVersion by remember { mutableStateOf(0) }
    // 离线 APT：录制 IQ8 → NFM ±17 kHz → 2400 Hz AM → A/B 云图。
    var offlineAptJob by remember { mutableStateOf<Job?>(null) }
    var offlineAptText by remember { mutableStateOf<String?>(null) }
    var offlineAptStartedAtMs by remember { mutableStateOf(0L) }
    var offlineAptResult by remember { mutableStateOf<RecordedAptDecoder.Result?>(null) }
    var offlineAptVersion by remember { mutableStateOf(0) }

    // 收听：只做 NFM 实时解调；音频写入非阻塞，缓冲满就丢，不拖住频谱。
    val audioChainRef = remember { AtomicReference<AudioChain?>(null) }
    val audioFailureRef = remember { AtomicReference<String?>(null) }
    var listening by remember { mutableStateOf(false) }
    var audioText by remember { mutableStateOf<String?>(null) }
    var audioGeneration by remember { mutableStateOf(0L) }
    var audioMode by remember { mutableStateOf(DemodMode.NFM) }
    // 链路预选解调：只在尚未收听时切，正在收听不偷偷换（会断掉已开的音频链）。
    // 只在链路明确写了本机支持的解调时才动；SSTV/SSB/未知链路保持用户原选择。
    LaunchedEffect(presetMode) {
        val recommended = LinkModeHint.forMode(presetMode)?.recommended
            ?: return@LaunchedEffect
        if (!listening) audioMode = recommended
    }
    // SSTV VIS：只认「这是哪种模式」的握手；只有 VIS 8（Robot 36）+ NFM 才接灰度图。
    var sstvText by remember { mutableStateOf<String?>(null) }
    val sstvHitRef = remember { AtomicReference<SstvVisDetector.Hit?>(null) }
    // Robot 36 解码器只在 VIS 8 到达时创建；行数与版本用状态驱动预览重建。
    val sstvDecoderRef = remember { AtomicReference<SstvImageDecoder?>(null) }
    var sstvRows by remember { mutableStateOf(0) }
    var sstvVersion by remember { mutableStateOf(0) }
    var sstvMode by remember { mutableStateOf("Robot 36") }
    // APT：只在 NFM 收听时收集；每 4 秒离线解一次，缓冲上限 60 秒。
    var aptActive by remember { mutableStateOf(false) }
    var aptText by remember { mutableStateOf<String?>(null) }
    var aptResult by remember { mutableStateOf<AptDecoder.Result?>(null) }
    var aptVersion by remember { mutableStateOf(0) }
    val aptBufferRef = remember { AtomicReference<AptBuffer?>(null) }
    // APT 专用 NFM：±17 kHz 频偏 + 20 kHz 信道低通（语音档的 5 kHz/4.5 kHz 会削掉边带）。
    val aptDemodRef = remember { AtomicReference<NfmDemodulator?>(null) }
    val aptFailureRef = remember { AtomicReference<String?>(null) }

    // 多普勒跟随：仅在有轨迹/下行频点且此刻在轨迹内时可用；每秒重调一次。
    var dopplerFollow by remember { mutableStateOf(false) }
    var dopplerJob by remember { mutableStateOf<Job?>(null) }
    var dopplerText by remember { mutableStateOf<String?>(null) }
    var showAdvanced by remember { mutableStateOf(!compact) }
    // 链路是图像类（SSTV/APT）时自动展开解码区，省掉「开收后还要找按钮」。
    // 只听窗口（compact）保持折叠，不改变它的精简形态；解调本身仍由人点。
    LaunchedEffect(presetMode) {
        val mode = presetMode?.trim()?.lowercase()
        if (!compact && (mode == "sstv" || mode == "apt")) {
            showAdvanced = true
        }
    }

    fun recordDir(): File =
        File(context.getExternalFilesDir(null) ?: context.filesDir, "iq")

    fun canRecord(): Boolean =
        tunedCenterHz > 0L && (session != null || pendingSession != null) &&
            !stopping && !cleanupFailed

    fun applyBookmark(bookmark: SdrBookmark) {
        freqText = String.format(java.util.Locale.US, "%.3f", bookmark.centerHz / 1_000_000.0)
        gainText = bookmark.gainTenthDb?.let {
            String.format(java.util.Locale.US, "%.1f", it / 10.0)
        } ?: ""
        ppmText = bookmark.ppm.toString()
        status = "已填入「${bookmark.label}」；点「开始接收」才会下发"
    }

    fun persistBookmarks(next: List<SdrBookmark>) {
        bookmarks = next
        bookmarkPrefs.edit().putString("items", SdrBookmarkCodec.encode(next)).apply()
    }

    fun saveCurrentBookmark() {
        val hz = SdrFormat.parseCenterHz(freqText)
        val gain = SdrFormat.parseGainInput(gainText)
        val ppm = SdrFormat.parsePpm(ppmText)
        if (hz == null || gain is SdrFormat.GainInput.Invalid || ppm == null) {
            status = "先填好合法频率/增益/PPM，再存为常用"
            return
        }
        val item = SdrBookmark(
            label = SdrFormat.formatCenterMhz(hz),
            centerHz = hz,
            gainTenthDb = (gain as? SdrFormat.GainInput.Manual)?.tenthDb,
            ppm = ppm,
            createdMs = System.currentTimeMillis(),
        )
        val next = SdrBookmarkCodec.add(bookmarks, item)
        persistBookmarks(next)
        status = "已存常用：${item.label}（共 ${next.size} 条，只存本机）"
    }

    fun clearBookmarks() {
        persistBookmarks(emptyList())
        status = "已清空常用频率"
    }

    fun startRecording() {
        if (recording || recorderRef.get() != null) return
        if (tunedCenterHz <= 0L) {
            recordText = "还不能录制：先开始接收并完成调谐"
            return
        }
        val centerHz = tunedCenterHz
        val sampleRateHz = tunedSampleRateHz
        val target = File(recordDir(), IqWavRecorder.fileName(centerHz, sampleRateHz))
        val generation = ++recordGeneration
        recording = true
        recordBytes = 0L
        recordText = "正在建立录制文件…"
        scope.launch {
            val result = withContext(Dispatchers.IO) {
                runCatching { IqWavRecorder.open(target, sampleRateHz) }
            }
            val recorder = result.getOrNull()
            if (generation != recordGeneration) {
                // 开文件期间已停止：立即收尾，不让“录制中”成为孤儿文件。
                withContext(Dispatchers.IO) { recorder?.let { runCatching { it.close() } } }
                return@launch
            }
            if (recorder == null) {
                recording = false
                recordText = FriendlyError.line(result.exceptionOrNull()?.message, "无法创建录制文件")
                return@launch
            }
            recorderRef.set(recorder)
            recordText = "录制中：${target.name} · IQ8 原始基带（未解调）"
        }
    }

    fun stopRecording() {
        recordGeneration++
        val recorder = recorderRef.getAndSet(null)
        if (!recording && recorder == null) return
        recording = false
        if (recorder == null) {
            recordText = "录制已取消（未写入数据）"
            return
        }
        val name = recorder.file.name
        recordText = "正在收尾录制文件…"
        scope.launch {
            val outcome = withContext(Dispatchers.IO) { runCatching { recorder.close() } }
            val stats = outcome.getOrNull()
            recordBytes = stats?.bytes ?: recordBytes
            recordText = if (stats != null) {
                "已保存 $name · ${SdrFormat.formatDurationSeconds(stats.seconds)}" +
                    " · ${SdrFormat.formatBytes(stats.bytes)}（WAV/IQ8，未解调）"
            } else {
                FriendlyError.line(outcome.exceptionOrNull()?.message, "录制收尾失败")
            }
        }
    }

    /** 销毁时同步收尾：组合作用域已不可用，先回填 WAV 长度再走。 */
    fun closeRecorderNow() {
        recordGeneration++
        val recorder = recorderRef.getAndSet(null) ?: return
        recording = false
        val outcome = runCatching { recorder.close() }
        recordBytes = outcome.getOrNull()?.bytes ?: recordBytes
        recordText = outcome.exceptionOrNull()?.let { "录制收尾失败：${it.message}" }
            ?: "已停止录制"
    }

    fun stopListening(note: String? = null) {
        audioGeneration++
        audioDirectionJob?.cancel()
        audioDirectionJob = null
        val chain = audioChainRef.getAndSet(null)
        listening = false
        chain?.sink?.let { runCatching { it.close() } }
        sstvText = null
        sstvHitRef.set(null)
        sstvDecoderRef.set(null)
        sstvRows = 0
        aptActive = false
        aptBufferRef.set(null)
        aptDemodRef.set(null)
        aptFailureRef.set(null)
        aptText = null
        aptResult = null
        if (note != null) audioText = note
    }

    /** 手动清除 SSTV 结果：VIS 文案与已解出的灰度图一起丢弃。 */
    fun clearSstv() {
        sstvHitRef.set(null)
        sstvDecoderRef.set(null)
        sstvRows = 0
        sstvVersion++
        sstvText = null
    }

    /** 开始 APT 收集：只有 NFM 收听会话才允许（APT 是 2400 Hz 调幅副载波）。 */
    fun startApt() {
        if (aptActive) return
        val current = session
        val chain = audioChainRef.get()
        val nfm = chain?.demod as? NfmDemodulator
        if (current == null || chain == null || nfm == null) {
            aptText = "APT 需要先「收听」且解调模式为 NFM"
            return
        }
        val aptDemod = NfmDemodulator(
            nfm.sampleRateHz, 48_000,
            maxDeviationHz = 17_000.0,
            channelCutoffHz = 20_000.0,
        )
        aptBufferRef.set(AptBuffer(aptDemod.audioRateHz))
        aptDemodRef.set(aptDemod)
        aptActive = true
        aptResult = null
        aptVersion++
        aptText = "APT 收集中：0.0 s（NFM ±17 kHz · 每 4 秒解一次；上限 60 s）"
    }

    fun stopApt(note: String? = null) {
        if (!aptActive && aptBufferRef.get() == null) return
        aptActive = false
        aptBufferRef.set(null)
        aptDemodRef.set(null)
        if (note != null) aptText = note
    }

    fun modeLabel(mode: DemodMode): String = when (mode) {
        DemodMode.NFM -> "NFM"
        DemodMode.AM -> "AM"
        DemodMode.WFM -> "WFM"
    }

    fun startListening() {
        if (listening || audioChainRef.get() != null) return
        val current = session
        if (current == null || tunedSampleRateHz <= 0) {
            audioText = "先开始接收，再点「收听」"
            return
        }
        val rate = tunedSampleRateHz
        val mode = audioMode
        val generation = ++audioGeneration
        audioText = "正在打开音频输出…"
        scope.launch {
            val opened = withContext(Dispatchers.IO) {
                runCatching {
                    val demod: IqAudioDemodulator = when (mode) {
                        DemodMode.NFM -> NfmDemodulator(rate, 48_000)
                        DemodMode.AM -> AmDemodulator(rate, 48_000)
                        DemodMode.WFM -> WfmDemodulator(rate, 48_000)
                    }
                    // SpatialAudioTrackExtension 必须在主线程绑定 Entity；AudioTrack
                    // 的创建/启动也随之放回主线程，解调器构造仍留在 IO。
                    val sink = withContext(Dispatchers.Main.immediate) {
                        LiveAudioSink(demod.audioRateHz, context, audioAnchor).also { it.start() }
                    }
                    AudioChain(demod, sink, SstvVisDetector(demod.audioRateHz))
                }
            }
            val chain = opened.getOrNull()
            if (chain == null) {
                audioText = FriendlyError.line(opened.exceptionOrNull()?.message, "无法打开音频输出")
                return@launch
            }
            if (generation != audioGeneration || session !== current) {
                runCatching { chain.sink.close() }
                return@launch
            }
            audioChainRef.set(chain)
            listening = true
            audioText = "收听中：${modeLabel(mode)} · 音频 ${chain.demod.audioRateHz} Hz" +
                "（NFM 4.5 kHz 信道低通；WFM 有去加重；静噪未做）" +
                (chain.sink.modeNote?.let { "；$it" } ?: "")
            audioDirectionJob?.cancel()
            val anchor = audioAnchor
            audioDirectionJob = if (chain.sink.isSpatial && anchor != null) {
                scope.launch {
                    while (isActive && listening) {
                        val sat = PassTrack.visiblePoint(passTrackNow, System.currentTimeMillis() / 1000)
                        if (sat != null) {
                            anchor.updateDirection(
                                sat.first,
                                sat.second,
                                passNameNow.ifBlank { "过境卫星" } + "（此刻）",
                            )
                        }
                        delay(1_000)
                    }
                }
            } else {
                null
            }
        }
    }

    fun chooseMode(mode: DemodMode) {
        if (mode == audioMode) return
        val wasApt = aptActive || aptBufferRef.get() != null
        audioMode = mode
        if (listening) {
            stopListening()
            startListening()
        } else {
            audioText = "解调模式：${modeLabel(mode)}（开始收听时生效）"
        }
        if (wasApt) aptText = "APT 已停止：解调模式不是 NFM"
    }

    fun stopDopplerFollow(restore: Boolean = true, note: String? = null) {
        val sdr = session
        val base = PassActions.dopplerBaseHz(passDownlinkHz, pickedLinkHz)
        dopplerJob?.cancel()
        dopplerJob = null
        dopplerFollow = false
        if (note != null) dopplerText = note
        if (restore && sdr != null && base != null) {
            tunedCenterHz = Math.round(base)
            scope.launch(Dispatchers.IO) {
                runCatching { sdr.retune(Math.round(base)) }
            }
        }
    }

    fun startDopplerFollow() {
        if (dopplerFollow) return
        val sdr = session
        if (sdr == null) {
            dopplerText = "先开始接收再跟随多普勒"
            return
        }
        val base = PassActions.dopplerBaseHz(passDownlinkHz, pickedLinkHz)
        if (base == null || passTrack.size < 2) {
            dopplerText = "没有可用的过境轨迹/下行频点"
            return
        }
        val now = System.currentTimeMillis() / 1000
        if (now < passTrack.first().unix || now > passTrack.last().unix) {
            dopplerText = "此刻不在轨迹时间范围内，不能跟随"
            return
        }
        val name = passName.ifBlank { "过境" }
        dopplerFollow = true
        dopplerText = "多普勒跟随：$name"
        dopplerJob = scope.launch {
            try {
                while (isActive && session === sdr) {
                    val t = System.currentTimeMillis() / 1000
                    val shift = PassTrack.dopplerHz(passTrack, t, base)
                    if (shift == null || t < passTrack.first().unix ||
                        t > passTrack.last().unix
                    ) {
                        break
                    }
                    val target = Math.round(base + shift)
                    withContext(Dispatchers.IO) {
                        if (session === sdr) sdr.retune(target)
                    }
                    tunedCenterHz = target
                    dopplerText = "多普勒跟随：$name " +
                        String.format(java.util.Locale.US, "%+.1f", shift / 1000.0) +
                        " kHz → " +
                        String.format(java.util.Locale.US, "%.4f", target / 1e6) + " MHz"
                    delay(1_000)
                }
                if (session === sdr) {
                    withContext(Dispatchers.IO) {
                        runCatching { sdr.retune(Math.round(base)) }
                    }
                    tunedCenterHz = Math.round(base)
                    dopplerText = "多普勒跟随结束：已恢复到 " +
                        String.format(java.util.Locale.US, "%.4f", base / 1e6) + " MHz"
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                dopplerText = FriendlyError.line(e.message, "多普勒跟随中断")
            } finally {
                dopplerFollow = false
                dopplerJob = null
            }
        }
    }

    fun stopPlayback(note: String? = null) {
        playbackJob?.cancel()
        playbackJob = null
        playing = false
        if (note != null) playbackText = note
    }

    fun startPlayback() {
        if (playing) return
        if (running || pendingSession != null || stopping || cleanupFailed) {
            playbackText = "先停止接收（并完成授权释放）再回放录制"
            return
        }
        val file = IqWavReader.latest(recordDir())
        if (file == null) {
            playbackText = "还没有可回放的录制：先「开始接收」后点「录制 IQ8」"
            return
        }
        playbackText = "正在打开 ${file.name}…"
        playing = true
        waterfall.clear()
        waterfallTick = 0
        playbackJob = scope.launch {
            val opened = withContext(Dispatchers.IO) { runCatching { IqWavReader.open(file) } }
            val reader = opened.getOrNull()
            if (reader == null) {
                playing = false
                playbackJob = null
                playbackText = FriendlyError.line(opened.exceptionOrNull()?.message, "回放失败")
                return@launch
            }
            playbackText = "回放中：${file.name} · ${iqWavSummary(reader)}（仅频谱，不解调）"
            IqWavReader.parseCenterHz(file.name)?.let { tunedCenterHz = it }
            tunedSampleRateHz = reader.sampleRateHz
            var finishedNormally = false
            try {
                playRecordedSpectrum(
                    reader = reader,
                    onFrame = { frame, position ->
                        spectrum = frame
                        val bars = SdrFormat.normalizedBars(frame)
                        waterfall.push(SdrFormat.downsampleMax(bars, waterfall.columns))
                        waterfallTick++
                        playbackText = "回放中：${file.name} · " +
                            String.format(java.util.Locale.US, "%.1f", position) + "/" +
                            String.format(java.util.Locale.US, "%.1f",
                                reader.durationSeconds) + " 秒（仅频谱，不解调）"
                    },
                )
                finishedNormally = true
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                playbackText = FriendlyError.line(e.message, "回放中断")
            } finally {
                withContext(NonCancellable) { runCatching { reader.close() } }
                playing = false
                playbackJob = null
                if (finishedNormally) {
                    playbackText = "回放结束：${file.name}（仅频谱，不解调）"
                }
            }
        }
    }

    /**
     * 离线解 SSTV：录好的 IQ8 WAV → NFM → VIS → Robot 36/72。
     * 与实时接收/回放/录制互斥（同一份 iq/ 目录，避免读着正在写的文件）。
     */
    fun startOfflineSstv() {
        if (offlineJob != null || offlineAptJob != null) return
        if (running || pendingSession != null || playing || recording ||
            stopping || cleanupFailed
        ) {
            offlineText = "先停止接收/回放/录制，再离线解 SSTV"
            return
        }
        val file = IqWavReader.latest(recordDir())
        if (file == null) {
            offlineText = "还没有可解码的录制：先接收后点「录制 IQ8」"
            return
        }
        offlineStartedAtMs = SystemClock.elapsedRealtime()
        offlineText = "离线解码中：${file.name}（NFM → VIS → Robot 36/72，最多 100 s）"
        offlineResult = null
        offlineJob = scope.launch {
            val result = withContext(Dispatchers.IO) { RecordedSstvDecoder.decode(file) }
            offlineJob = null
            offlineResult = result
            offlineVersion++
            offlineText = when {
                result.error != null -> "离线解码失败：${result.error}"
                result.hit == null ->
                    "离线：未找到 SSTV VIS（处理了 " +
                        String.format(java.util.Locale.US, "%.1f", result.processedSeconds) +
                        " s）"
                result.complete ->
                    "离线：${result.mode} 已解出 " +
                        "${result.decoder?.width}×${result.decoder?.height} 彩色"
                else ->
                    "离线：${result.mode} 解出 ${result.rows} 行" +
                        "（录制不完整或不是整幅，未凑满 240 行）"
            }
        }
    }

    /** 离线解 APT：录制 IQ8 → NFM ±17 kHz / 20 kHz 信道 → 2400 Hz AM。 */
    fun startOfflineApt() {
        if (offlineJob != null || offlineAptJob != null) return
        if (running || pendingSession != null || playing || recording ||
            stopping || cleanupFailed
        ) {
            offlineAptText = "先停止接收/回放/录制，再离线解 APT"
            return
        }
        val file = IqWavReader.latest(recordDir())
        if (file == null) {
            offlineAptText = "还没有可解码的录制：先接收后点「录制 IQ8」"
            return
        }
        offlineAptStartedAtMs = SystemClock.elapsedRealtime()
        offlineAptText = "离线解 APT：${file.name}（NFM ±17 kHz → 2400 Hz AM，最多 120 s）"
        offlineAptResult = null
        offlineAptJob = scope.launch {
            val result = withContext(Dispatchers.IO) { RecordedAptDecoder.decode(file) }
            offlineAptJob = null
            offlineAptResult = result
            offlineAptVersion++
            offlineAptText = when {
                result.error != null -> "离线 APT 失败：${result.error}"
                result.apt?.present == true ->
                    "离线 APT：${result.apt.lines} 行 · 锁率 " +
                        String.format(java.util.Locale.US, "%.2f", result.apt.lockRatio)
                else ->
                    "离线 APT：未找到同步（${result.apt?.reason ?: "未知"}，处理 " +
                        String.format(java.util.Locale.US, "%.1f", result.processedSeconds) +
                        " s）"
            }
        }
    }

    fun onCleanupFinished(result: SdrPanelSessionCoordinator.CleanupResult) {
        if (result.ticket != sessionOperation) return
        val failure = result.failure
        if (failure != null) {
            gateway.handleAuthenticationFailure(failure, sessionGeneration)
        }
        if (failure == null && coordinator.currentState ==
            SdrPanelSessionCoordinator.State.DISPOSED
        ) {
            SdrPanelSessionRegistry.release(gateway, coordinator)
            coordinator = newCoordinator()
        }
        cleanupFailed = failure != null
        stopping = failure != null
        val cleanupText = failure?.let {
            "；" + FriendlyError.line(it.message, "停止未完成")
        } ?: "；连接已关闭，授权已释放"
        status = when {
            gateway.state.authInvalid -> GATEWAY_AUTH_INVALID_MESSAGE + cleanupText
            cleanupContext != null -> cleanupContext + cleanupText
            failure != null -> FriendlyError.line(failure.message, "停止未完成")
            else -> "已停止：连接已关闭，授权已释放"
        }
    }

    fun requestCleanup(onFinished: (SdrPanelSessionCoordinator.CleanupResult) -> Unit): Long? =
        if (coordinator.cleanupFailed) {
            coordinator.retryCleanup(onFinished)
        } else {
            coordinator.beginStop(onFinished)
        }

    fun stop() {
        val operation = requestCleanup { result -> scope.launch { onCleanupFinished(result) } }
            ?: return
        sessionOperation = operation
        stopping = true
        cleanupFailed = false
        cleanupContext = null
        stopRecording()
        stopListening()
        stopDopplerFollow(restore = false)
        job?.cancel()
        job = null
        session = null
        pendingSession = null
        running = false
        receivedFrame = false
        spectrum = FloatArray(0)
        tunedCenterHz = 0L
        waterfall.clear()
        waterfallTick++
        status = "正在关闭连接并释放授权…"
    }

    LaunchedEffect(gateway.state.host, gateway.state.portText) {
        if (session != null || pendingSession != null) stop()
    }

    // APT 离线解码循环：每 4 秒把累积音频在 Default 线程上跑完整 DSP 链，
    // 只把结果搬回 UI；解码期间不阻塞 SDR 读取/频谱。
    LaunchedEffect(aptActive) {
        if (!aptActive) return@LaunchedEffect
        while (aptActive) {
            delay(4_000)
            val buffer = aptBufferRef.get() ?: break
            val snapshot = buffer.snapshot()
            if (snapshot.isEmpty()) continue
            val result = withContext(Dispatchers.Default) {
                AptDecoder(buffer.audioRateHz).decode(snapshot, snapshot.size)
            }
            if (aptBufferRef.get() !== buffer) continue
            val secs = String.format(java.util.Locale.US, "%.1f", buffer.seconds)
            if (result.present) {
                aptResult = result
                aptVersion++
                aptText = "APT：${result.lines} 行 · 锁率 " +
                    String.format(java.util.Locale.US, "%.2f", result.lockRatio) +
                    " · 已收 $secs s"
                if (buffer.isFull) aptText = "$aptText · 已到 60 s 上限"
            } else {
                aptText = when (result.reason) {
                    "no_sync" -> "APT：已收 $secs s，暂无同步（对齐 ${result.lines} 行）"
                    "too_few_lines" -> "APT：同步不足（${result.lines} 行）"
                    else -> "APT：已收 $secs s（${result.reason}）"
                }
                if (buffer.isFull) aptText = "$aptText · 已到 60 s 上限，点「停止 APT」重开"
            }
        }
    }

    // 应用退到后台：把能停的都停掉，回到前台不自动续跑（射频与录制都要人再确认）。
    // 用生命周期回调而不是 LaunchedEffect：Activity STOP 后 Compose 帧时钟会暂停。
    DisposableEffect(Unit) {
        val onBackground = {
            if (playing) stopPlayback("已退到后台，频谱回放已停止")
            offlineJob?.let { job ->
                job.cancel()
                offlineJob = null
                offlineText = "已退到后台，离线解码已取消"
            }
            offlineAptJob?.let { job ->
                job.cancel()
                offlineAptJob = null
                offlineAptText = "已退到后台，离线解码已取消"
            }
            if (recording) stopRecording()
            if (listening) stopListening("已退到后台，已停止收听")
            if (running || pendingSession != null) stop()
        }
        appLifecycle.addBackgroundAction(onBackground)
        onDispose { appLifecycle.removeBackgroundAction(onBackground) }
    }

    DisposableEffect(coordinator) {
        onDispose {
            // The registry retains this coordinator only if disposal cleanup fails.
            closeRecorderNow()
            stopListening()
            stopDopplerFollow(restore = false)
            offlineJob?.cancel()
            offlineAptJob?.cancel()
            playbackJob?.cancel()
            coordinator.dispose()
            job?.cancel()
        }
    }

    fun start() {
        if (!coordinator.canStart) {
            if (coordinator.hasSession) {
                status = "上一会话仍在清理：请先重试释放，不能建立新会话"
            }
            return
        }
        if (localSource) LocalSdrHub.refresh(context)
        val localDevice = if (localSource) LocalSdrHub.device else null
        if (localSource && localDevice == null) {
            status = "本地 SDR 未就绪：先在「工作台 · 系统 · 本地设备」授权 RTL2832U，再点「刷新」"
            return
        }
        val st = gateway.state
        var port = 0
        if (localDevice == null) {
            if (!st.paired || st.token.isBlank()) {
                status = "未配对：先在网关面板完成配对"
                return
            }
            if (st.role != "headset") {
                status = "当前角色 ${st.role} 不能直连 SDR（仅 headset）"
                return
            }
            val parsedPort = st.portText.toIntOrNull()
            if (parsedPort == null || parsedPort !in 1..65535) {
                status = "网关端口不合法：先在上面填 1–65535"
                return
            }
            port = parsedPort
        }
        val requestedHz = SdrFormat.parseCenterHz(freqText) ?: run {
            status = if (localDevice != null) {
                "频率需为 MHz 数值（本地 FC0012：24–948.5），例如 145.800"
            } else {
                "频率需为 MHz 数值（24–1766），例如 145.800"
            }
            return
        }
        if (localDevice != null && requestedHz > UsbSdrSession.MAX_CENTER_HZ) {
            status = "本地 FC0012 上界 948.5 MHz（实测），不能调到 ${SdrFormat.formatCenterMhz(requestedHz)}"
            return
        }
        val gain = SdrFormat.parseGainInput(gainText)
        if (gain is SdrFormat.GainInput.Invalid) {
            status = "增益需为 0–49.6 dB；留空或填 auto 表示自动（AGC）"
            return
        }
        val gainTenthDb = (gain as? SdrFormat.GainInput.Manual)?.tenthDb
        val ppm = SdrFormat.parsePpm(ppmText) ?: run {
            status = "PPM 需为 -1000–1000 的整数（留空按 0）"
            return
        }
        val generation = gateway.currentConnectionGeneration()
        val operation = coordinator.beginStart() ?: return
        sessionOperation = operation
        val sdr: SdrSource = if (localDevice != null) {
            UsbSdrSession(context, localDevice)
        } else {
            SdrSession(
                DeviceGatewaySdrPort(
                    DeviceGatewayClient(st.host.trim(), port)))
        }
        val closingNote = if (sdr is UsbSdrSession) "正在关闭本地 USB 会话…" else "正在关闭连接并释放授权…"
        if (!coordinator.attachStart(operation, sdr)) return
        sessionGeneration = generation
        pendingSession = sdr
        receivedFrame = false
        running = true
        connectStartedAtMs = SystemClock.elapsedRealtime()
        status = "申请授权并连接 rtl_tcp…"
        scope.launch {
            try {
                val info = withContext(Dispatchers.IO) {
                    when (sdr) {
                        is UsbSdrSession -> sdr.start(
                            centerHz = requestedHz,
                            sampleRateHz = SdrSession.DEFAULT_SAMPLE_RATE_HZ,
                            gainTenthDb = gainTenthDb,
                            ppm = ppm,
                        )
                        is SdrSession -> sdr.start(
                            token = st.token,
                            role = st.role,
                            centerHz = requestedHz,
                            sampleRateHz = SdrSession.DEFAULT_SAMPLE_RATE_HZ,
                            gainTenthDb = gainTenthDb,
                            ppm = ppm,
                        )
                        else -> throw IllegalStateException("未知 SDR 源")
                    }
                }
                if (!coordinator.completeStart(operation, sdr) ||
                    pendingSession !== sdr || operation != sessionOperation
                ) {
                    // Stop/dispose already transferred this exact identity to cleanup.
                    return@launch
                }
                pendingSession = null
                session = sdr
                tunedCenterHz = info.centerHz
                tunedSampleRateHz = info.sampleRateHz
                peakToNoiseDb = null
                lastDiagAtMs = 0L
                val connectionText = if (sdr is UsbSdrSession) {
                    "已连接本地 USB · ${sdr.tunerLabel}" +
                        " · 中心 ${SdrFormat.formatCenterMhz(info.centerHz)}" +
                        " · 跨度 ${SdrFormat.formatSpanMhz(info.sampleRateHz / 2.0)}" +
                        " · 增益 ${SdrFormat.formatGainDb(gainTenthDb)}" +
                        " · PPM $ppm"
                } else {
                    "已连接 ${info.endpointHost}:${info.endpointPort}" +
                        " · tuner ${info.tunerType}" +
                        " · 中心 ${SdrFormat.formatCenterMhz(info.centerHz)}" +
                        " · 跨度 ${SdrFormat.formatSpanMhz(info.sampleRateHz / 2.0)}" +
                        " · 增益 ${SdrFormat.formatGainDb(gainTenthDb)}" +
                        " · PPM $ppm"
                }
                status = "$connectionText · 等待频谱首帧"
                job = scope.launch(Dispatchers.IO) {
                    try {
                        readSpectrumLoop(
                            read = sdr::readIq,
                            onFrame = { frame ->
                                withContext(Dispatchers.Main) {
                                    if (session !== sdr) return@withContext
                                    if (!receivedFrame) {
                                        receivedFrame = true
                                        status = connectionText
                                    }
                                    spectrum = frame
                                    val nowMs = System.currentTimeMillis()
                                    if (nowMs - lastDiagAtMs >= 1_000L) {
                                        lastDiagAtMs = nowMs
                                        peakToNoiseDb = SdrFormat.peakToNoiseDb(frame)
                                    }
                                    val bars = SdrFormat.normalizedBars(frame)
                                    waterfall.push(SdrFormat.downsampleMax(
                                        bars, waterfall.columns))
                                    waterfallTick++
                                    val writeError = recordWriteError.getAndSet(null)
                                    if (writeError != null) {
                                        recording = false
                                        recordBytes = recorderRef.get()?.bytesWritten
                                            ?: recordBytes
                                        recordText = "录制已停止：$writeError"
                                    } else if (recording) {
                                        recordBytes = recorderRef.get()?.bytesWritten
                                            ?: recordBytes
                                    }
                                    val audioFailure = audioFailureRef.getAndSet(null)
                                    if (audioFailure != null) {
                                        listening = false
                                        audioText = "收听已停止：$audioFailure"
                                    }
                                    aptFailureRef.getAndSet(null)?.let { failure ->
                                        aptActive = false
                                        aptDemodRef.set(null)
                                        aptText = "APT 已停止：$failure"
                                    }
                                    sstvHitRef.getAndSet(null)?.let { hit ->
                                        sstvRows = 0
                                        sstvVersion++
                                        sstvMode = hit.modeName
                                        sstvText = if (sstvDecoderRef.get() != null) {
                                            "检测到 SSTV ${hit.modeName}（VIS ${hit.code}）：正在找行同步…"
                                        } else {
                                            "检测到 SSTV VIS：${hit.modeName}" +
                                                "（VIS ${hit.code}；只识别模式，尚未出图）"
                                        }
                                    }
                                    // Robot 36/72 行进度：onFrame 与 onIq 在同一 IO 协程里顺序执行，
                                    // 直接读解码器的 rowsDecoded 即可，不需要额外同步。
                                    sstvDecoderRef.get()?.let { decoder ->
                                        val rows = decoder.rowsDecoded
                                        if (rows != sstvRows) {
                                            sstvRows = rows
                                            sstvVersion++
                                            sstvText =
                                                if (decoder.complete) {
                                                    "SSTV $sstvMode：已解出 " +
                                                        "${decoder.width}×${decoder.height} 彩色" +
                                                        "（Cb/Cr 全帧中值对齐后合成）"
                                                } else {
                                                    "SSTV $sstvMode：解码中 $rows" +
                                                        "/${decoder.height} 行" +
                                                        "（先灰度预览，解满后合成彩色）"
                                                }
                                        }
                                    }
                                }
                            },
                            onIq = { buffer, offset, length ->
                                // 写盘失败只停录制，不中断接收；错误交给 UI 帧回执。
                                val recorder = recorderRef.get()
                                if (recorder != null) {
                                    try {
                                        recorder.write(buffer, offset, length)
                                    } catch (e: Exception) {
                                        if (recorderRef.compareAndSet(recorder, null)) {
                                            runCatching { recorder.close() }
                                            recordWriteError.compareAndSet(
                                                null,
                                                FriendlyError.line(e.message, "录制写入失败"),
                                            )
                                        }
                                    }
                                }
                                // NFM 收听：音频失败也只停收听，不中断频谱。
                                val chain = audioChainRef.get()
                                if (chain != null) {
                                    try {
                                        val out = ShortArray(
                                            length / 2 / chain.demod.decimation + 1,
                                        )
                                        val n = chain.demod.processIq8(buffer, offset, length, out)
                                        if (n > 0) {
                                            // VIS 识别在音频域，与出声并行；只存结果，不阻塞解码。
                                            val hit = chain.vis.push(out, n)
                                            if (hit != null) {
                                                sstvHitRef.set(hit)
                                                // 只有 VIS 8/12 且当前是 NFM 才接图：
                                                // 8→Robot 36（隔行 Cb/Cr），12→Robot 72（每行 Y/Cr/Cb）；
                                                // 其它模式/模式码只报握手，不拿解码器硬解出乱图。
                                                sstvDecoderRef.set(
                                                    when {
                                                        chain.demod !is NfmDemodulator -> null
                                                        hit.code == SstvRobot36Decoder.VIS_CODE ->
                                                            SstvRobot36Decoder(chain.demod.audioRateHz)
                                                        hit.code == SstvRobot72Decoder.VIS_CODE ->
                                                            SstvRobot72Decoder(chain.demod.audioRateHz)
                                                        else -> null
                                                    },
                                                )
                                            }
                                            // 图传音频与出声共用同一份解调结果；解满 240 行后不再喂。
                                            sstvDecoderRef.get()?.let { decoder ->
                                                if (!decoder.complete) decoder.push(out, n)
                                            }
                                            // APT 用独立的 ±17 kHz 频偏 / 20 kHz 信道解调：
                                            // 语音档的 5 kHz + 4.5 kHz 会把 APT 边带削掉。
                                            val aptDemod = aptDemodRef.get()
                                            aptBufferRef.get()?.let { aptBuffer ->
                                                if (aptDemod != null) {
                                                    try {
                                                        val aptOut = ShortArray(
                                                            length / 2 / aptDemod.decimation + 1,
                                                        )
                                                        val m = aptDemod.processIq8(
                                                            buffer, offset, length, aptOut,
                                                        )
                                                        if (m > 0) aptBuffer.push(aptOut, m)
                                                    } catch (e: Exception) {
                                                        if (aptBufferRef.compareAndSet(aptBuffer, null)) {
                                                            aptFailureRef.compareAndSet(
                                                                null,
                                                                FriendlyError.line(e.message, "APT 解调失败"),
                                                            )
                                                        }
                                                    }
                                                }
                                            }
                                            val written = chain.sink.write(out, n)
                                            if (written < 0) {
                                                if (audioChainRef.compareAndSet(chain, null)) {
                                                    runCatching { chain.sink.close() }
                                                    audioFailureRef.compareAndSet(
                                                        null,
                                                        "音频输出不可用（code=$written）",
                                                    )
                                                }
                                            }
                                        }
                                    } catch (e: Exception) {
                                        if (audioChainRef.compareAndSet(chain, null)) {
                                            runCatching { chain.sink.close() }
                                            audioFailureRef.compareAndSet(
                                                null,
                                                FriendlyError.line(e.message, "音频处理失败"),
                                            )
                                        }
                                    }
                                }
                            },
                        )
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        val authInvalid = gateway.handleAuthenticationFailure(e, generation)
                        withContext(Dispatchers.Main) {
                            val cleanupTicket = coordinator.failRunning(operation, sdr) { result ->
                                scope.launch { onCleanupFinished(result) }
                            }
                            if (cleanupTicket != null) {
                                sessionOperation = cleanupTicket
                                stopRecording()
                                stopListening()
                                stopDopplerFollow(restore = false)
                                job = null
                                session = null
                                running = false
                                receivedFrame = false
                                spectrum = FloatArray(0)
                                waterfall.clear()
                                waterfallTick = 0
                                tunedCenterHz = 0L
                                cleanupContext = FriendlyError.line(e.message, "接收中断")
                                stopping = true
                                cleanupFailed = false
                                status = if (authInvalid || gateway.state.authInvalid) {
                                    GATEWAY_AUTH_INVALID_MESSAGE + "；正在关闭连接并释放授权…"
                                } else {
                                    "$cleanupContext；$closingNote"
                                }
                            }
                        }
                    }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                val authInvalid = gateway.handleAuthenticationFailure(e, generation)
                val cleanupTicket = coordinator.failStart(operation, sdr) { result ->
                    scope.launch { onCleanupFinished(result) }
                }
                if (cleanupTicket != null) {
                    sessionOperation = cleanupTicket
                    stopRecording()
                    stopListening()
                    stopDopplerFollow(restore = false)
                    pendingSession = null
                    session = null
                    running = false
                    receivedFrame = false
                    spectrum = FloatArray(0)
                    waterfall.clear()
                    waterfallTick = 0
                    tunedCenterHz = 0L
                    cleanupContext = FriendlyError.line(e.message, "启动失败")
                    stopping = true
                    cleanupFailed = false
                    status = if (authInvalid || gateway.state.authInvalid) {
                        GATEWAY_AUTH_INVALID_MESSAGE + "；正在关闭连接并释放授权…"
                    } else {
                        "$cleanupContext；$closingNote"
                    }
                }
            }
        }
    }

    // 跨窗口摘要：只在天球 HUD 里显示实际会话状态，没有会话就清空。
    val runtime = if (session != null && tunedCenterHz > 0L) {
        SdrRuntimeStatus(
            centerHz = tunedCenterHz,
            recording = recording,
            listening = listening,
            demodMode = modeLabel(audioMode),
            dopplerFollow = dopplerFollow,
            peakToNoiseDb = peakToNoiseDb,
        )
    } else {
        null
    }
    LaunchedEffect(runtime) { onStatus(runtime) }
    LaunchedEffect(spectrum) { onSpectrum(spectrum) }
    DisposableEffect(Unit) {
        onDispose {
            onStatus(null)
            onSpectrum(FloatArray(0))
        }
    }

    Column(
        modifier = modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        if (compact) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Column(Modifier.weight(1f)) {
                    Text(
                        text = "只听 SDR",
                        style = UiType.Title,
                        color = UiTokens.TextPrimary,
                    )
                    Text(
                        text = if (running) {
                            "正在接收 · ${SdrFormat.formatCenterMhz(tunedCenterHz)}"
                        } else {
                            "头显直连 · 相对幅度谱（未校准 dBm）"
                        },
                        style = UiType.Body,
                        color = UiTokens.TextSecondary,
                        maxLines = 1,
                    )
                }
                com.mbdsdr.spatial.ui.ActionChip(
                    text = "全部功能",
                    onClick = { onOpenFullControls?.invoke() },
                )
                com.mbdsdr.spatial.ui.ActionChip(
                    text = "返回观测站",
                    on = true,
                    onClick = { onExitCompact?.invoke() },
                )
            }
        }
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = if (compact) "中心频率" else "SDR 接收（头显直连）",
                style = UiType.Caption,
                color = UiTokens.TextSecondary,
            )
            if (compact) {
                com.mbdsdr.spatial.ui.ActionChip(
                    text = "−100k",
                    onClick = {
                        val next = (freqText.toDoubleOrNull() ?: 145.8) - 0.1
                        freqText = String.format(java.util.Locale.US, "%.3f", next.coerceIn(24.0, 1766.0))
                    },
                )
            }
            TextField(
                value = freqText,
                onValueChange = { input ->
                    freqText = input.filter { it.isDigit() || it == '.' }.take(8)
                },
                modifier = Modifier.width(if (compact) 184.dp else 110.dp),
                textStyle = if (compact) UiType.Title else UiType.Caption,
                colors = darkTextFieldColors(),
            )
            if (compact) {
                com.mbdsdr.spatial.ui.ActionChip(
                    text = "+100k",
                    onClick = {
                        val next = (freqText.toDoubleOrNull() ?: 145.8) + 0.1
                        freqText = String.format(java.util.Locale.US, "%.3f", next.coerceIn(24.0, 1766.0))
                    },
                )
            }
            Text(
                text = "MHz",
                style = UiType.Caption,
                color = UiTokens.TextTertiary,
            )
            if (localUsbAvailable || localSource) {
                com.mbdsdr.spatial.ui.ActionChip(
                    text = if (localSource) "源：本地 USB" else "源：网关",
                    on = localSource,
                    enabled = !running && !stopping,
                    onClick = { localSource = !localSource },
                )
            }
            Button(
                onClick = { if (running || cleanupFailed) stop() else start() },
                enabled = (!stopping || cleanupFailed) && !playing,
            ) {
                Text(
                    text = when {
                        cleanupFailed -> "重试释放"
                        stopping -> "正在停止…"
                        running -> "停止"
                        else -> "开始接收"
                    },
                    style = UiType.Caption,
                )
            }
        }
        if (!compact) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = "增益",
                style = UiType.Caption,
                color = UiTokens.TextSecondary,
            )
            TextField(
                value = gainText,
                onValueChange = { input ->
                    // 解析器支持 auto/自动 表示 AGC；输入框也得放行字母，否则打不进去。
                    gainText = input.filter {
                        it.isLetter() || it.isDigit() || it == '.'
                    }.take(5)
                },
                modifier = Modifier.width(70.dp),
                colors = darkTextFieldColors(),
            )
            Text(
                text = "dB（空=自动）",
                style = UiType.Caption,
                color = UiTokens.TextTertiary,
            )
            TextField(
                value = ppmText,
                onValueChange = { input ->
                    ppmText = input.filter { it.isDigit() || it == '-' }.take(5)
                },
                modifier = Modifier.width(60.dp),
                colors = darkTextFieldColors(),
            )
            Text(
                text = "PPM",
                style = UiType.Caption,
                color = UiTokens.TextTertiary,
            )
        }
        Text(
            text = "增益 0–49.6 dB；PPM -1000–1000；都在「开始接收」时下发，运行中改下次生效",
            style = UiType.Body,
            color = UiTokens.TextSecondary,
        )
        }
        if (!compact) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = "常用频率",
                style = UiType.Caption,
                color = UiTokens.TextSecondary,
            )
            Button(onClick = { saveCurrentBookmark() }) {
                Text(text = "存当前", style = UiType.Caption)
            }
            Button(onClick = { clearBookmarks() }, enabled = bookmarks.isNotEmpty()) {
                Text(text = "清空", style = UiType.Caption)
            }
            if (bookmarks.isEmpty()) {
                Text(
                    text = "无：存下当前频率，下次一点即填",
                    style = UiType.Caption,
                    color = UiTokens.TextTertiary,
                )
            }
        }
        bookmarks.chunked(4).forEach { chunk ->
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                chunk.forEach { bookmark ->
                    Button(onClick = { applyBookmark(bookmark) }) {
                        Text(
                            text = bookmark.label,
                            style = UiType.Caption,
                        )
                    }
                }
            }
        }
        }
        if ((running && !receivedFrame) || stopping) {
            IndeterminateProgress(
                label = if (stopping) "正在关闭连接并释放授权…" else "正在连接并等待首帧…",
                startedAtElapsedMs = connectStartedAtMs.takeIf { t -> t > 0L },
            )
        }
        Text(
            text = status,
            style = UiType.Body,
            color = if (SdrStatusTone.toneOf(status) == StatusTone.HONEST) {
                UiTokens.Honest
            } else {
                UiTokens.Status
            },
        )
        linkHint?.let { hint ->
            Text(
                text = "本星链路：${hint.title} · ${hint.action}",
                style = UiType.Body,
                color = UiTokens.Status,
            )
        }
        // 「收听」在两个布局里必须同一口径：没有会话就禁用并写明缺什么，
        // 不能紧凑模式亮着、点下去只回一句「先开始接收」（紧凑模式还看不到那句）。
        val listenBlock = SdrEntryGates.listenBlockReason(
            listening = listening,
            hasSession = session != null,
            stopping = stopping,
        )
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            if (compact) {
                com.mbdsdr.spatial.ui.ActionChip(
                    text = if (listening) {
                        "停止收听"
                    } else if (listenBlock == null) {
                        "收听"
                    } else {
                        "收听（$listenBlock）"
                    },
                    on = listening,
                    enabled = listenBlock == null,
                    onClick = { if (listening) stopListening("已停止收听") else startListening() },
                )
                com.mbdsdr.spatial.ui.ActionChip(
                    text = "NFM",
                    on = audioMode == DemodMode.NFM,
                    onClick = { chooseMode(DemodMode.NFM) },
                )
                com.mbdsdr.spatial.ui.ActionChip(
                    text = "AM",
                    on = audioMode == DemodMode.AM,
                    onClick = { chooseMode(DemodMode.AM) },
                )
                com.mbdsdr.spatial.ui.ActionChip(
                    text = "WFM",
                    on = audioMode == DemodMode.WFM,
                    onClick = { chooseMode(DemodMode.WFM) },
                )
            } else {
            Button(
                onClick = {
                    if (listening) stopListening("已停止收听") else startListening()
                },
                enabled = listenBlock == null,
            ) {
                Text(
                    text = if (listening) "停止收听" else "收听",
                    style = UiType.Caption,
                )
            }
            listenBlock?.let { reason ->
                // 禁用态旁边直接写缺什么，不靠用户点了才知道。
                Text(
                    text = reason,
                    style = UiType.Caption,
                    color = UiTokens.TextTertiary,
                )
            }
            Button(
                onClick = { chooseMode(DemodMode.NFM) },
                enabled = audioMode != DemodMode.NFM,
            ) {
                Text(text = "NFM", style = UiType.Caption)
            }
            Button(
                onClick = { chooseMode(DemodMode.AM) },
                enabled = audioMode != DemodMode.AM,
            ) {
                Text(text = "AM", style = UiType.Caption)
            }
            Button(
                onClick = { chooseMode(DemodMode.WFM) },
                enabled = audioMode != DemodMode.WFM,
            ) {
                Text(text = "WFM", style = UiType.Caption)
            }
            Button(
                onClick = { clearSstv() },
                enabled = sstvText != null,
            ) {
                Text(text = "清除 SSTV", style = UiType.Caption)
            }
            Text(
                text = "单声道 · NFM 4.5 kHz 信道低通 / WFM 去加重 · 无静噪",
                style = UiType.Caption,
                color = UiTokens.TextTertiary,
            )
            }
        }
        if (!compact) {
        Text(
            text = audioText
                ?: "收听：NFM 窄带话音 / AM 航空 / WFM 广播（单声道）；缓冲满会丢段",
            style = UiType.Caption,
            color = UiTokens.TextTertiary,
        )
        sstvText?.let {
            Text(
                text = it,
                style = UiType.Caption,
                color = UiTokens.Status,
            )
        }
        // 灰度预览：只有 VIS 8 + NFM 才会创建解码器；未解到的行透明。
        if (sstvRows > 0) {
            sstvDecoderRef.get()?.let { decoder ->
                SstvImageCanvas(
                    decoder = decoder,
                    version = sstvVersion,
                    modifier = Modifier.width(240.dp).height(180.dp),
                )
            }
        }
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Button(
                onClick = { if (aptActive) stopApt("APT 已停止") else startApt() },
                enabled = aptActive ||
                    (listening && audioMode == DemodMode.NFM && session != null && !stopping),
            ) {
                Text(
                    text = if (aptActive) "停止 APT" else "APT 收集",
                    style = UiType.Caption,
                )
            }
            Text(
                text = "NOAA 137 MHz · 2400 Hz AM · 仅 NFM · ±17 kHz；上限 60 s",
                style = UiType.Caption,
                color = UiTokens.TextTertiary,
            )
        }
        aptText?.let {
            Text(
                text = it,
                style = UiType.Caption,
                color = UiTokens.Status,
            )
        }
        aptResult?.takeIf { it.present }?.let { result ->
            AptImageCanvas(
                result = result,
                version = aptVersion,
                modifier = Modifier.fillMaxWidth().height(160.dp),
            )
        }
        // 「多普勒跟随」只在轨迹覆盖此刻时才有意义：过 AOS 前/过 LOS 后
        // 都按不动。以前按钮一直可点，点下去才回一句「不在轨迹范围内」——
        // 那是假入口；这里按真实阶段禁用，并在同一行说明为什么。
        val passNowUnix = System.currentTimeMillis() / 1000
        val dopplerGate = PassActions.dopplerGate(
            track = passTrack,
            nowUnix = passNowUnix,
            // 多链路星的下行由用户挑：挑过就用那条当基准，别再说「没有频点」。
            hasDownlink = PassActions.dopplerBaseHz(passDownlinkHz, pickedLinkHz) != null,
            receiving = session != null && !stopping,
            following = dopplerFollow,
        )
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Button(
                onClick = {
                    if (dopplerFollow) {
                        stopDopplerFollow(note = "已停止多普勒跟随，并恢复下行频点")
                    } else {
                        startDopplerFollow()
                    }
                },
                enabled = dopplerGate.enabled,
            ) {
                Text(
                    text = if (dopplerFollow) "停止多普勒" else "多普勒跟随",
                    style = UiType.Caption,
                )
            }
            Text(
                text = when {
                    passName.isBlank() -> "无过境数据"
                    dopplerGate.note == null -> "过境：$passName"
                    else -> "过境：$passName（${dopplerGate.note}）"
                },
                style = UiType.Caption,
                color = UiTokens.TextTertiary,
            )
        }
        Text(
            text = dopplerText
                ?: "多普勒跟随：按过境轨迹每秒重调中心频率；需接收中且轨迹覆盖此刻",
            style = UiType.Caption,
            color = UiTokens.TextTertiary,
        )
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Button(
                onClick = {
                    if (recording || recorderRef.get() != null) stopRecording() else startRecording()
                },
                enabled = recording || canRecord(),
            ) {
                Text(
                    text = if (recording) "停止录制" else "录制 IQ8",
                    style = UiType.Caption,
                )
            }
            Text(
                text = "WAV · 原始基带，不解调",
                style = UiType.Caption,
                color = UiTokens.TextTertiary,
            )
        }
        Text(
            text = if (recording) {
                "录制中 · ${SdrFormat.formatDurationSeconds(recordBytes / 2.0 / tunedSampleRateHz)}" +
                    " · ${SdrFormat.formatBytes(recordBytes)}（IQ8，未解调）"
            } else {
                recordText
            },
            style = UiType.Caption,
            color = UiTokens.TextTertiary,
        )
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Button(
                onClick = {
                    if (playing) stopPlayback("回放已停止") else startPlayback()
                },
                enabled = playing ||
                    (!running && !recording && !stopping && !cleanupFailed),
            ) {
                Text(
                    text = if (playing) "停止回放" else "回放最近录制",
                    style = UiType.Caption,
                )
            }
            Text(
                text = "仅频谱，不解调",
                style = UiType.Caption,
                color = UiTokens.TextTertiary,
            )
        }
        Text(
            text = playbackText
                ?: "回放：读取 iq/ 里最新的 WAV，按 5 帧/秒重画频谱与瀑布",
            style = UiType.Caption,
            color = UiTokens.TextTertiary,
        )
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Button(
                onClick = { startOfflineSstv() },
                enabled = offlineJob == null && offlineAptJob == null && !running &&
                    !playing && !recording && !stopping && !cleanupFailed,
            ) {
                Text(text = "离线解 SSTV", style = UiType.Caption)
            }
            Button(
                onClick = { startOfflineApt() },
                enabled = offlineJob == null && offlineAptJob == null && !running &&
                    !playing && !recording && !stopping && !cleanupFailed,
            ) {
                Text(text = "离线解 APT", style = UiType.Caption)
            }
            Text(
                text = "录制 IQ → NFM → Robot 36/72 或 APT（最多 100/120 s）",
                style = UiType.Caption,
                color = UiTokens.TextTertiary,
            )
        }
        offlineText?.let {
            if (offlineJob != null) {
                IndeterminateProgress(
                    label = it,
                    startedAtElapsedMs = offlineStartedAtMs.takeIf { t -> t > 0L },
                )
            } else {
                Text(
                    text = it,
                    style = UiType.Caption,
                    color = UiTokens.Status,
                )
            }
        }
        offlineResult?.decoder?.takeIf { it.rowsDecoded > 0 }?.let { decoder ->
            SstvImageCanvas(
                decoder = decoder,
                version = offlineVersion,
                modifier = Modifier.width(240.dp).height(180.dp),
            )
        }
        offlineAptText?.let {
            if (offlineAptJob != null) {
                IndeterminateProgress(
                    label = it,
                    startedAtElapsedMs = offlineAptStartedAtMs.takeIf { t -> t > 0L },
                )
            } else {
                Text(
                    text = it,
                    style = UiType.Caption,
                    color = UiTokens.Status,
                )
            }
        }
        offlineAptResult?.apt?.takeIf { it.present }?.let { apt ->
            AptImageCanvas(
                result = apt,
                version = offlineAptVersion,
                modifier = Modifier.fillMaxWidth().height(160.dp),
            )
        }
        }
        if (!compact) {
        if (spectrum.isNotEmpty()) {
            Text(
                text = "相对幅度谱（按峰值归一化，不是 dBm；黄线≈局部峰值）",
                style = UiType.Caption,
                color = UiTokens.TextTertiary,
            )
            val peakHz = if (tunedCenterHz > 0L) {
                SdrFormat.peakFrequencyHz(
                    spectrum, tunedCenterHz, tunedSampleRateHz)
            } else {
                null
            }
            if (peakHz != null) {
                Text(
                    text = "估算峰值 ${SdrFormat.formatCenterMhz(Math.round(peakHz))}" +
                        "（按相对幅度，非校准；已忽略中心 DC 尖峰）",
                    style = UiType.Caption,
                    color = UiTokens.TextTertiary,
                )
            }
            peakToNoiseDb?.let {
                Text(
                    text = String.format(
                        java.util.Locale.US,
                        "峰-噪 %.0f dB（本帧最强 bin（不含中心 DC）÷ 中位 bin；相对幅度，非 dBm）",
                        it,
                    ),
                    style = UiType.Caption,
                    color = UiTokens.TextTertiary,
                )
            }
        }
        }
        if (compact) {
            Text(
                text = "点频谱可直接调谐 · 相对幅度，不是校准 dBm",
                style = UiType.Caption,
                color = UiTokens.TextSecondary,
            )
        }
        LiveSpectrumCanvas(
            spectrum = spectrum,
            modifier = Modifier.fillMaxWidth().height(if (compact) 260.dp else 140.dp),
            onTapFraction = { fraction ->
                val hz = SdrFormat.frequencyAtFraction(
                    fraction, tunedCenterHz, tunedSampleRateHz)
                if (hz != null) {
                    freqText = String.format(java.util.Locale.US, "%.3f", hz / 1e6)
                    val sdr = session
                    when {
                        recording -> status =
                            "已选 ${freqText} MHz；录制中不改调谐（先停止录制）"
                        dopplerFollow -> status =
                            "已选 ${freqText} MHz；多普勒跟随中不改调谐（先停止跟随）"
                        sdr == null -> status =
                            "已选 ${freqText} MHz；点「开始接收」下发"
                        else -> {
                            status = "正在重调至 ${freqText} MHz…"
                            scope.launch {
                                try {
                                    withContext(Dispatchers.IO) { sdr.retune(hz) }
                                    if (session === sdr) {
                                        tunedCenterHz = hz
                                        status = "已重调至 " +
                                            SdrFormat.formatCenterMhz(hz) +
                                            "（点「停止」释放授权）"
                                    }
                                } catch (e: CancellationException) {
                                    throw e
                                } catch (e: Exception) {
                                    status = FriendlyError.line(e.message, "重调失败")
                                }
                            }
                        }
                    }
                }
            },
        )
        if (!compact && waterfallTick > 0 && waterfall.count > 0) {
            Text(
                text = "瀑布（相对幅度，最近 ${waterfall.rows} 帧；不是 dBm）",
                style = UiType.Caption,
                color = UiTokens.TextTertiary,
            )
            WaterfallCanvas(
                buffer = waterfall,
                version = waterfallTick,
                modifier = Modifier.fillMaxWidth().height(120.dp),
            )
        }
    }
}

/** 一次收听会话：解调器状态与音频输出成对创建/关闭。 */
private class AudioChain(
    val demod: IqAudioDemodulator,
    val sink: LiveAudioSink,
    val vis: SstvVisDetector,
)

/**
 * APT 累积缓冲：最多 [maxSeconds] 秒，超出即丢。
 * 解码要整段重采样/相关，所以先攒后解；按 48 kHz 算 60 s 约 5.8 MB。
 */
private class AptBuffer(val audioRateHz: Int, private val maxSeconds: Int = 60) {
    private var buf = ShortArray(audioRateHz * 8)
    var size = 0
        private set

    val seconds: Double get() = size.toDouble() / audioRateHz
    val isFull: Boolean get() = seconds >= maxSeconds - 1e-9

    fun push(samples: ShortArray, count: Int) {
        val room = (maxSeconds * audioRateHz - size).coerceAtLeast(0)
        val n = minOf(count, room)
        if (n <= 0) return
        if (size + n > buf.size) {
            var cap = buf.size
            while (cap < size + n) cap = cap shl 1
            buf = buf.copyOf(cap)
        }
        System.arraycopy(samples, 0, buf, size, n)
        size += n
    }

    fun snapshot(): ShortArray = buf.copyOf(size)
}
