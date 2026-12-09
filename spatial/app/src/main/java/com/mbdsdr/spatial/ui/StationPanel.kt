package com.mbdsdr.spatial.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import com.mbdsdr.spatial.data.StationLines
import com.pico.spatial.ui.design.Text

/**
 * 此刻面板：站址 / 时间 / 证据 / 阻塞。
 *
 * 阻塞为空时不显示该行；站址未知时由 [StationLines.site] 直接给出人话。
 * [gatewayLine] 是桌面网关的全景转述（M4.1 收尾）：只多一行、不改 bundle 的
 * 站址/时刻，明确标「网关」，避免与包内数据混成一份。
 * [hardwareLine] 转述桌面实时 SDR/GNSS 状态；为空时不显示硬件行。
 * [skyLine] 转述权威端 `/sky` 当前视图摘要；与网关全景分开一行，不覆盖包内数据。
 */
@Composable
fun StationPanel(
    lines: StationLines,
    modifier: Modifier = Modifier,
    gatewayLine: String? = null,
    skyLine: String? = null,
    hardwareLine: String? = null,
) {
    Box(modifier.fillMaxSize()) {
        NightGlassBackdrop()
        Column(
            modifier = Modifier.fillMaxSize().padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            PanelHeader(
                title = "此刻",
                kicker = "This moment",
                subtitle = "站址、时间与证据都按实际来源标注",
            )
            StationLine("站址", lines.site, UiTokens.Status)
            StationLine("时间", lines.time, UiTokens.Status)
            StationLine("证据", lines.evidence, UiTokens.TextPrimary)
            if (lines.blockers.isNotEmpty()) {
                StationLine("阻塞", lines.blockers.joinToString("；"), UiTokens.Honest)
            }
            if (!gatewayLine.isNullOrBlank()) {
                StationLine("网关", gatewayLine, UiTokens.TextSecondary)
            }
            if (!skyLine.isNullOrBlank()) {
                StationLine("天空", skyLine, UiTokens.TextSecondary)
            }
            if (!hardwareLine.isNullOrBlank()) {
                StationLine("硬件", hardwareLine, UiTokens.TextSecondary)
            }
        }
    }
}

@Composable
private fun StationLine(label: String, value: String, tone: androidx.compose.ui.graphics.Color) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(UiTokens.NeutralTrack)
            .padding(horizontal = 14.dp, vertical = 12.dp),
        horizontalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Text(
            text = label,
            modifier = Modifier.width(52.dp),
            style = UiType.Caption,
            color = UiTokens.TextMuted,
        )
        Text(
            text = value,
            modifier = Modifier.weight(1f),
            style = UiType.Body,
            color = tone,
        )
    }
}
