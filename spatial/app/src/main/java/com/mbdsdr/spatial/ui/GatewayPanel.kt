package com.mbdsdr.spatial.ui

import android.os.SystemClock
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.produceState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.mbdsdr.spatial.net.GatewayController
import com.mbdsdr.spatial.net.GatewayFormat
import com.mbdsdr.spatial.net.GatewayUiState
import com.pico.spatial.ui.design.Button
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text
import com.pico.spatial.ui.design.TextField
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.withContext

/**
 * 头显侧「多设备网关」只读面板（M4.1 UI）。
 *
 * 配对后每约 2 秒自动刷新桌面状态，也可手动读取其它只读端点（后台线程）。
 * 未配对/未接线时状态行显示具体原因，不冒充已连接。token 只在本进程内存里。
 * [onChanged] 把最新状态交给进程级共享，供「此刻」窗口只读转述（M4.1 收尾）。
 */
@Composable
fun GatewayPanel(
    controller: GatewayController,
    modifier: Modifier = Modifier,
    onChanged: (GatewayUiState) -> Unit = {},
) {
    val state by controller.stateFlow.collectAsState()
    val scope = rememberCoroutineScope()
    val requestMutex = remember { Mutex() }
    val statusNow = rememberGatewayStatusClock(state)

    fun publish() {
        onChanged(controller.state)
    }

    fun run(block: () -> Unit) {
        if (state.busy) return
        scope.launch {
            if (!requestMutex.tryLock()) return@launch
            try {
                withContext(Dispatchers.IO) { block() }
                publish()
            } finally {
                requestMutex.unlock()
            }
        }
    }

    LaunchedEffect(state) {
        onChanged(state)
    }

    LaunchedEffect(state.host, state.portText, state.paired) {
        if (!state.paired) return@LaunchedEffect
        while (isActive) {
            delay(2_000)
            if (controller.state.busy || !requestMutex.tryLock()) continue
            try {
                withContext(Dispatchers.IO) { controller.refreshStatus() }
                publish()
            } finally {
                requestMutex.unlock()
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
                text = "多设备网关（只读）",
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelSecondaryAlpha,
            )
            TextField(
                value = state.host,
                onValueChange = {
                    controller.updateHost(it)
                    publish()
                },
                modifier = Modifier.width(170.dp),
            )
            TextField(
                value = state.portText,
                onValueChange = {
                    controller.updatePortText(it)
                    publish()
                },
                modifier = Modifier.width(80.dp),
            )
            TextField(
                value = state.code,
                onValueChange = {
                    controller.updateCode(it)
                    publish()
                },
                modifier = Modifier.width(120.dp),
            )
            Button(
                onClick = { run { controller.pair() } },
                enabled = !state.busy,
            ) {
                Text(
                    text = if (state.paired) "重新配对" else "配对",
                    style = PicoTheme.typography.bodySmall,
                )
            }
        }
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Button(
                onClick = { run { controller.refreshPanorama() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "刷新全景", style = PicoTheme.typography.bodySmall)
            }
            Button(
                onClick = { run { controller.refreshPasses() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "刷新过境", style = PicoTheme.typography.bodySmall)
            }
            Button(
                onClick = { run { controller.refreshRoster() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "刷新名册", style = PicoTheme.typography.bodySmall)
            }
            Button(
                onClick = { run { controller.refreshPoses() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "刷新位姿", style = PicoTheme.typography.bodySmall)
            }
            Button(
                onClick = { run { controller.refreshFuse() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "刷新融合", style = PicoTheme.typography.bodySmall)
            }
            Button(
                onClick = { run { controller.refreshSdrStatus() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "SDR 状态", style = PicoTheme.typography.bodySmall)
            }
            Button(
                onClick = { run { controller.refreshSpectrum() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "频谱快照", style = PicoTheme.typography.bodySmall)
            }
            Button(
                onClick = { run { controller.refreshStatus() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "桌面状态", style = PicoTheme.typography.bodySmall)
            }
            Button(
                onClick = { run { controller.requestSdrLease() } },
                enabled = state.paired && !state.busy && state.role == "headset",
            ) {
                Text(text = "申请 SDR", style = PicoTheme.typography.bodySmall)
            }
            Button(
                onClick = { run { controller.releaseSdrLease() } },
                enabled = state.paired && !state.busy &&
                    state.sdrHeld && state.sdrLeaseId.isNotBlank(),
            ) {
                Text(text = "释放 SDR", style = PicoTheme.typography.bodySmall)
            }
        }
        Text(
            text = state.status,
            style = PicoTheme.typography.bodySmall,
            color = PicoTheme.colorTokens.LabelSecondaryAlpha,
        )
        if (state.panoramaText.isNotBlank()) {
            Text(
                text = staleTag(state.panoramaStale) + state.panoramaText,
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelSecondaryAlpha,
            )
        }
        if (state.passesText.isNotBlank()) {
            Text(
                text = staleTag(state.passesStale) + state.passesText,
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelSecondaryAlpha,
            )
        }
        if (state.rosterText.isNotBlank()) {
            Text(
                text = state.rosterText,
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelSecondaryAlpha,
            )
        }
        if (state.posesText.isNotBlank()) {
            Text(
                text = state.posesText,
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelSecondaryAlpha,
            )
        }
        if (state.fuseText.isNotBlank()) {
            Text(
                text = state.fuseText,
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelSecondaryAlpha,
            )
        }
        GatewayFormat.statusLine(state, statusNow.first, statusNow.second)?.let { line ->
            Text(
                text = line,
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelSecondaryAlpha,
            )
        }
        if (state.spectrumText.isNotBlank()) {
            Text(
                text = state.spectrumText,
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelSecondaryAlpha,
            )
        }
        if (state.spectrumLevels.isNotEmpty()) {
            // 复用实时谱画布：只画桌面快照一帧，不随时间滚动/刷新。
            LiveSpectrumCanvas(
                spectrum = state.spectrumLevels.toFloatArray(),
                modifier = Modifier.fillMaxWidth().height(96.dp),
            )
        }
        if (state.sdrText.isNotBlank()) {
            Text(
                text = state.sdrText,
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelSecondaryAlpha,
            )
        }
    }
}

/**
 * 共享的桌面状态时钟：正常每秒复查，并在严格 TTL 边界后的 1ms 唤醒；
 * 单调时钟回拨时保留 1s 回拨复查，绝不退回墙钟冒充新鲜。
 */
@Composable
internal fun rememberGatewayStatusClock(state: GatewayUiState): Pair<Long, Long> {
    val statusClockEnabled = state.statusText.isNotBlank() &&
        !state.authInvalid && !state.statusStale
    return produceState(
        initialValue = System.currentTimeMillis() to SystemClock.elapsedRealtime(),
        key1 = statusClockEnabled,
        key2 = state.statusUpdatedAtMs,
        key3 = state.statusUpdatedElapsedMs,
    ) {
        if (!statusClockEnabled) return@produceState
        val updatedAtMs = state.statusUpdatedAtMs
        val updatedElapsedMs = state.statusUpdatedElapsedMs
        if (updatedAtMs == null && updatedElapsedMs == null) return@produceState
        while (isActive) {
            val now = System.currentTimeMillis() to SystemClock.elapsedRealtime()
            value = now
            val ageMs = if (updatedElapsedMs != null) {
                now.second - updatedElapsedMs
            } else {
                now.first - (updatedAtMs ?: return@produceState)
            }
            if (ageMs > GatewayController.STATUS_TTL_MS) return@produceState
            // 回拨后仍每秒复查；正常按严格 TTL 边界唤醒最后一次。
            val delayMs = if (ageMs < 0) {
                1_000L
            } else {
                (GatewayController.STATUS_TTL_MS - ageMs + 1).coerceAtMost(1_000L)
            }
            delay(delayMs)
        }
    }.value
}

/** 旧摘要前缀：断网时如实标注，不让人误以为是刚取的。 */
private fun staleTag(stale: Boolean): String =
    if (stale) "（未联网·上次结果）" else ""
