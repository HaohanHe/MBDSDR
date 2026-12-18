package com.mbdsdr.spatial.ui

import android.os.SystemClock
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.produceState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import com.mbdsdr.spatial.net.GatewayController
import com.mbdsdr.spatial.net.GatewayFormat
import com.mbdsdr.spatial.net.GatewayUiState
import com.pico.spatial.ui.design.Button
import com.pico.spatial.ui.design.Text
import com.pico.spatial.ui.design.TextField
import com.mbdsdr.spatial.ui.UiTokens
import com.mbdsdr.spatial.ui.UiType
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.withContext

/**
 * 头显侧「多设备网关」只读面板（M4.1 UI）。
 *
 * 桌面状态由进程级轮询保持新鲜（面板关闭时也跑），面板只负责展示与手动
 * 读取其它只读端点（后台线程）。未配对/未接线时状态行显示具体原因，不冒充
 * 已连接。token 只在本进程内存里。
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

    Column(
        modifier = modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        // 网关表单：标题 + 三个输入占一行，两个按钮另起一行。
        // 真机截图（2026-12-18）显示原单行布局把端口挤成「87」、配对码与
        // 「发现电脑（局域网）」按钮相互重叠；拆两行后各控件都有足够宽度。
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(12.dp))
                .background(UiTokens.NeutralTrack)
                .padding(10.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = "多设备网关（只读）",
                    style = UiType.Caption,
                    color = UiTokens.TextSecondary,
                )
                Spacer(Modifier.weight(1f))
                Text(
                    text = "桌面地址 · 端口 · 配对码",
                    style = UiType.Micro,
                    color = UiTokens.TextMuted,
                )
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.Bottom,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Column(
                    modifier = Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(3.dp),
                ) {
                    Text("桌面地址", style = UiType.Micro, color = UiTokens.TextMuted)
                    TextField(
                        value = state.host,
                        onValueChange = {
                            controller.updateHost(it)
                            publish()
                        },
                        modifier = Modifier.fillMaxWidth(),
                        colors = darkTextFieldColors(),
                    )
                }
                Column(
                    modifier = Modifier.width(104.dp),
                    verticalArrangement = Arrangement.spacedBy(3.dp),
                ) {
                    Text("端口", style = UiType.Micro, color = UiTokens.TextMuted)
                    TextField(
                        value = state.portText,
                        onValueChange = {
                            controller.updatePortText(it)
                            publish()
                        },
                        modifier = Modifier.fillMaxWidth(),
                        colors = darkTextFieldColors(),
                    )
                }
                Column(
                    modifier = Modifier.width(128.dp),
                    verticalArrangement = Arrangement.spacedBy(3.dp),
                ) {
                    Text("配对码", style = UiType.Micro, color = UiTokens.TextMuted)
                    TextField(
                        value = state.code,
                        onValueChange = {
                            controller.updateCode(it)
                            publish()
                        },
                        modifier = Modifier.fillMaxWidth(),
                        colors = darkTextFieldColors(),
                    )
                }
                Button(
                    onClick = { run { controller.pair() } },
                    enabled = !state.busy,
                ) {
                    Text(
                        text = if (state.paired) "重新配对" else "配对",
                        style = UiType.Body,
                    )
                }
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Button(
                    onClick = { run { controller.discoverDesktop() } },
                    enabled = !state.busy && !state.discovering,
                ) {
                    Text(
                        text = if (state.discovering) "发现中…" else "发现电脑（局域网）",
                        style = UiType.Body,
                    )
                }
                Text(
                    text = "同一 Wi-Fi 自动填地址与端口；配对码仍在电脑端读入",
                    style = UiType.Micro,
                    color = UiTokens.TextMuted,
                )
            }
        }
        // 11 个按钮原来挤一行，窄窗必溢出：拆成两行（刷新类 / 状态与租约类）。
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Button(
                onClick = { run { controller.refreshPanorama() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "刷新全景", style = UiType.Body)
            }
            Button(
                onClick = { run { controller.refreshSky() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "天空快照", style = UiType.Body)
            }
            Button(
                onClick = { run { controller.refreshPasses() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "刷新过境", style = UiType.Body)
            }
            Button(
                onClick = { run { controller.refreshRoster() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "刷新名册", style = UiType.Body)
            }
            Button(
                onClick = { run { controller.refreshPoses() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "刷新位姿", style = UiType.Body)
            }
            Button(
                onClick = { run { controller.refreshFuse() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "刷新融合", style = UiType.Body)
            }
        }
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Button(
                onClick = { run { controller.refreshSdrStatus() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "SDR 状态", style = UiType.Body)
            }
            Button(
                onClick = { run { controller.refreshSpectrum() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "频谱快照", style = UiType.Body)
            }
            Button(
                onClick = { run { controller.refreshStatus() } },
                enabled = state.paired && !state.busy,
            ) {
                Text(text = "桌面状态", style = UiType.Body)
            }
            Button(
                onClick = { run { controller.requestSdrLease() } },
                enabled = state.paired && !state.busy && state.role == "headset",
            ) {
                Text(text = "申请 SDR", style = UiType.Body)
            }
            Button(
                onClick = { run { controller.releaseSdrLease() } },
                enabled = state.paired && !state.busy &&
                    state.sdrHeld && state.sdrLeaseId.isNotBlank(),
            ) {
                Text(text = "释放 SDR", style = UiType.Body)
            }
        }
        }
        if (state.busy) {
            val busySince = remember { SystemClock.elapsedRealtime() }
            IndeterminateProgress(label = state.status, startedAtElapsedMs = busySince)
        } else {
            Text(
                text = state.status,
                style = UiType.Body,
                color = when {
                    state.authInvalid || state.statusStale || !state.paired -> UiTokens.Honest
                    else -> UiTokens.Status
                },
            )
        }
        // 按钮变灰也要说清「为什么不可用」和「现在能做什么」，不让人靠猜。
        disabledHint(state)?.let { hint ->
            Text(
                text = hint,
                style = UiType.Body,
                color = UiTokens.Honest,
            )
        }
        if (state.panoramaText.isNotBlank()) {
            Text(
                text = staleTag(state.panoramaStale) + state.panoramaText,
                style = UiType.Body,
                color = UiTokens.TextSecondary,
            )
        }
        if (state.skyText.isNotBlank()) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                Text(
                    text = staleTag(state.skyStale) + state.skyText,
                    style = UiType.Body,
                    color = UiTokens.TextSecondary,
                )
                if (state.skyUpdatedUnix > 0L) {
                    FreshnessLabel(
                        updatedUnix = state.skyUpdatedUnix,
                        ttlSec = GatewayController.SKY_TTL_SEC,
                        stale = state.skyStale,
                    )
                }
            }
        }
        if (state.passesText.isNotBlank()) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                Text(
                    text = staleTag(state.passesStale) + state.passesText,
                    style = UiType.Body,
                    color = UiTokens.TextSecondary,
                )
                FreshnessLabel(
                    updatedUnix = state.passesUpdatedUnix,
                    ttlSec = GatewayController.PASSES_TTL_SEC,
                    stale = state.passesStale,
                )
            }
        }
        if (state.rosterText.isNotBlank()) {
            Text(
                text = state.rosterText,
                style = UiType.Body,
                color = UiTokens.TextSecondary,
            )
        }
        if (state.posesText.isNotBlank()) {
            Text(
                text = state.posesText,
                style = UiType.Body,
                color = UiTokens.TextSecondary,
            )
        }
        if (state.fuseText.isNotBlank()) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                Text(
                    text = state.fuseText,
                    style = UiType.Body,
                    color = UiTokens.TextSecondary,
                )
                // 与 HUD/全景/过境共用同一套「数据年龄 + 陈旧标签」。
                if (state.fuseUpdatedUnix > 0L || state.fuseStale) {
                    FreshnessLabel(
                        updatedUnix = state.fuseUpdatedUnix,
                        ttlSec = GatewayController.FUSE_TTL_SEC,
                        stale = state.fuseStale,
                    )
                }
            }
        }
        GatewayFormat.statusLine(state, statusNow.first, statusNow.second)?.let { line ->
            Text(
                text = line,
                style = UiType.Body,
                color = UiTokens.TextSecondary,
            )
        }
        if (state.spectrumText.isNotBlank()) {
            Text(
                text = state.spectrumText,
                style = UiType.Body,
                color = UiTokens.TextSecondary,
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
                style = UiType.Body,
                color = UiTokens.TextSecondary,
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
    if (stale) GatewayFormat.STALE_OFFLINE_TAG else ""

/** 数据年龄/陈旧标签；只让这一个叶子每秒重组，不带动整块面板。 */
@Composable
private fun FreshnessLabel(updatedUnix: Long, ttlSec: Long, stale: Boolean) {
    val now by produceState(
        initialValue = System.currentTimeMillis() / 1000,
        key1 = updatedUnix,
        key2 = stale,
    ) {
        while (true) {
            value = System.currentTimeMillis() / 1000
            delay(1_000)
        }
    }
    val overTtl = updatedUnix > 0L && now - updatedUnix > ttlSec
    Text(
        text = GatewayFormat.freshnessSuffix(now, updatedUnix, ttlSec, stale),
        style = UiType.Body,
        color = if (stale || overTtl) UiTokens.Honest else UiTokens.TextSecondary,
    )
}

/**
 * 灰掉按钮的原因 + 现在能做什么；只在有按钮确实不可用时给一行，
 * 不把正常状态也写成警告。
 */
private fun disabledHint(state: GatewayUiState): String? = when {
    state.busy -> "请求进行中：刷新/授权按钮暂时不可用，完成后自动恢复。"
    state.authInvalid -> "鉴权失效：刷新/授权按钮不可用。现在可重新填写配对码并点「配对」。"
    !state.paired -> "未配对：刷新/授权按钮不可用。现在可填桌面地址与配对码，点「配对」后再刷新。"
    state.role != "headset" -> "「申请 SDR」不可用：当前角色是 ${state.role}。" +
        "现在可用 headset 角色重新配对，或改在桌面端申请。"
    !state.sdrHeld || state.sdrLeaseId.isBlank() -> "「释放 SDR」不可用：本机当前没有 SDR 租约。" +
        "现在可先点「申请 SDR」，或刷新 SDR 状态确认持有者。"
    else -> null
}
