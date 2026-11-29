package com.mbdsdr.spatial.ui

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
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.mbdsdr.spatial.net.DeviceGatewayClient
import com.mbdsdr.spatial.net.GATEWAY_AUTH_INVALID_MESSAGE
import com.mbdsdr.spatial.net.GatewayController
import com.mbdsdr.spatial.sdr.DeviceGatewaySdrPort
import com.mbdsdr.spatial.sdr.SdrFormat
import com.mbdsdr.spatial.sdr.SdrSession
import com.mbdsdr.spatial.sdr.WaterfallBuffer
import com.mbdsdr.spatial.sdr.readSpectrumLoop
import com.pico.spatial.ui.design.Button
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text
import com.pico.spatial.ui.design.TextField
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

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
    onPresetConsumed: () -> Unit = {},
) {
    var freqText by remember { mutableStateOf("145.800") }
    // 天球「开收」带来的下行频点：只预填，不自动开始（接收仍要人确认）。
    LaunchedEffect(presetMhz) {
        val mhz = presetMhz
        if (mhz != null && mhz.isFinite() && mhz > 0.0) {
            freqText = String.format(java.util.Locale.US, "%.3f", mhz)
            onPresetConsumed()
        }
    }
    var running by remember { mutableStateOf(false) }
    var status by remember {
        mutableStateOf("未连接：先在网关面板配对；点「开始接收」会申请 SDR 授权")
    }
    var spectrum by remember { mutableStateOf(FloatArray(0)) }
    var receivedFrame by remember { mutableStateOf(false) }
    var tunedCenterHz by remember { mutableStateOf(0L) }
    var tunedSampleRateHz by remember {
        mutableStateOf(SdrSession.DEFAULT_SAMPLE_RATE_HZ)
    }
    var session by remember { mutableStateOf<SdrSession?>(null) }
    var pendingSession by remember { mutableStateOf<SdrSession?>(null) }
    var sessionGeneration by remember { mutableStateOf(0L) }
    var sessionOperation by remember { mutableStateOf(0L) }
    var cleanupContext by remember { mutableStateOf<String?>(null) }
    var job by remember { mutableStateOf<Job?>(null) }
    // 瀑布：256 列 × 48 行，够看清滚动趋势又不至于每帧画几万个矩形。
    val waterfall = remember { WaterfallBuffer(columns = 256, rows = 48) }
    var waterfallTick by remember { mutableStateOf(0) }
    val scope = rememberCoroutineScope()

    fun newCoordinator(): SdrPanelSessionCoordinator<SdrSession> {
        lateinit var coordinator: SdrPanelSessionCoordinator<SdrSession>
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
            "；停止未完成：${it.message ?: "连接关闭或授权释放失败"}"
        } ?: "；连接已关闭，授权已释放"
        status = when {
            gateway.state.authInvalid -> GATEWAY_AUTH_INVALID_MESSAGE + cleanupText
            cleanupContext != null -> cleanupContext + cleanupText
            failure != null -> "停止未完成：${failure.message ?: "连接关闭或授权释放失败"}"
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

    DisposableEffect(coordinator) {
        onDispose {
            // The registry retains this coordinator only if disposal cleanup fails.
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
        val st = gateway.state
        if (!st.paired || st.token.isBlank()) {
            status = "未配对：先在网关面板完成配对"
            return
        }
        if (st.role != "headset") {
            status = "当前角色 ${st.role} 不能直连 SDR（仅 headset）"
            return
        }
        val port = st.portText.toIntOrNull()
        if (port == null || port !in 1..65535) {
            status = "网关端口不合法：先在上面填 1–65535"
            return
        }
        val requestedHz = SdrFormat.parseCenterHz(freqText) ?: run {
            status = "频率需为 MHz 数值（24–1766），例如 145.800"
            return
        }
        val generation = gateway.currentConnectionGeneration()
        val operation = coordinator.beginStart() ?: return
        sessionOperation = operation
        val sdr = SdrSession(
            DeviceGatewaySdrPort(
                DeviceGatewayClient(st.host.trim(), port)))
        if (!coordinator.attachStart(operation, sdr)) return
        sessionGeneration = generation
        pendingSession = sdr
        receivedFrame = false
        running = true
        status = "申请授权并连接 rtl_tcp…"
        scope.launch {
            try {
                val info = withContext(Dispatchers.IO) {
                    sdr.start(
                        token = st.token,
                        role = st.role,
                        centerHz = requestedHz,
                        sampleRateHz = SdrSession.DEFAULT_SAMPLE_RATE_HZ,
                    )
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
                val connectionText = "已连接 ${info.endpointHost}:${info.endpointPort}" +
                    " · tuner ${info.tunerType}" +
                    " · 中心 ${SdrFormat.formatCenterMhz(info.centerHz)}" +
                    " · 跨度 ${SdrFormat.formatSpanMhz(info.sampleRateHz / 2.0)}"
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
                                    val bars = SdrFormat.normalizedBars(frame)
                                    waterfall.push(SdrFormat.downsampleMax(
                                        bars, waterfall.columns))
                                    waterfallTick++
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
                                job = null
                                session = null
                                running = false
                                receivedFrame = false
                                spectrum = FloatArray(0)
                                waterfall.clear()
                                waterfallTick = 0
                                tunedCenterHz = 0L
                                cleanupContext = "接收中断：${e.message}"
                                stopping = true
                                cleanupFailed = false
                                status = if (authInvalid || gateway.state.authInvalid) {
                                    GATEWAY_AUTH_INVALID_MESSAGE + "；正在关闭连接并释放授权…"
                                } else {
                                    "$cleanupContext；正在关闭连接并释放授权…"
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
                    pendingSession = null
                    session = null
                    running = false
                    receivedFrame = false
                    spectrum = FloatArray(0)
                    waterfall.clear()
                    waterfallTick = 0
                    tunedCenterHz = 0L
                    cleanupContext = "启动失败：${e.message}"
                    stopping = true
                    cleanupFailed = false
                    status = if (authInvalid || gateway.state.authInvalid) {
                        GATEWAY_AUTH_INVALID_MESSAGE + "；正在关闭连接并释放授权…"
                    } else {
                        "$cleanupContext；正在关闭连接并释放授权…"
                    }
                }
            }
        }
    }

    Column(
        modifier = modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                text = "SDR 接收（头显直连）",
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelSecondaryAlpha,
            )
            TextField(
                value = freqText,
                onValueChange = { input ->
                    freqText = input.filter { it.isDigit() || it == '.' }.take(8)
                },
                modifier = Modifier.width(110.dp),
            )
            Text(
                text = "MHz",
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelTertiaryAlpha,
            )
            Button(
                onClick = { if (running || cleanupFailed) stop() else start() },
                enabled = !stopping || cleanupFailed,
            ) {
                Text(
                    text = when {
                        cleanupFailed -> "重试释放"
                        stopping -> "正在停止…"
                        running -> "停止"
                        else -> "开始接收"
                    },
                    style = PicoTheme.typography.bodySmall,
                )
            }
        }
        Text(
            text = status,
            style = PicoTheme.typography.bodySmall,
            color = PicoTheme.colorTokens.LabelSecondaryAlpha,
        )
        if (spectrum.isNotEmpty()) {
            Text(
                text = "相对幅度谱（按峰值归一化，不是 dBm；黄线≈局部峰值）",
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelTertiaryAlpha,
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
                        "（按相对幅度，非校准）",
                    style = PicoTheme.typography.bodySmall,
                    color = PicoTheme.colorTokens.LabelTertiaryAlpha,
                )
            }
        }
        LiveSpectrumCanvas(
            spectrum = spectrum,
            modifier = Modifier.fillMaxWidth().height(140.dp),
        )
        if (waterfallTick > 0 && waterfall.count > 0) {
            Text(
                text = "瀑布（相对幅度，最近 ${waterfall.rows} 帧；不是 dBm）",
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelTertiaryAlpha,
            )
            WaterfallCanvas(
                buffer = waterfall,
                version = waterfallTick,
                modifier = Modifier.fillMaxWidth().height(120.dp),
            )
        }
    }
}
