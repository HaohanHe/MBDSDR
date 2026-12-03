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
import androidx.compose.foundation.layout.wrapContentHeight
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.mbdsdr.spatial.data.EventRow
import com.pico.spatial.ui.design.Text

/**
 * 回看面板：时间轴事件列表。
 *
 * 空表时区分「还没加载」与「这次观测没有事件」；越界行用灰字并附原因，不隐藏。
 * [jumpNote] 是跨窗跳转的结果提示，为空时给一句操作提示。
 * [relatedIndices] 只包含 detail 里确有同名目标的事件（由
 * [com.mbdsdr.spatial.data.TimelineFormat.relatedIndices] 判定），
 * 用 `◆` 标出；空表时不多说一句，假装有关联。
 */
@Composable
fun ArchivePanel(
    rows: List<EventRow>,
    selectedIndex: Int?,
    onSelect: (EventRow) -> Unit,
    modifier: Modifier = Modifier,
    jumpNote: String? = null,
    loaded: Boolean = true,
    relatedIndices: Set<Int> = emptySet(),
) {
    Box(modifier.fillMaxSize()) {
        NightGlassBackdrop()
        Column(
            modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            PanelHeader(
                title = "回看",
                kicker = "Timeline",
                subtitle = jumpNote ?: "点一条事件可跳到「听见」",
            )
            if (rows.isEmpty()) {
                EmptyHint(if (loaded) "这次观测没有事件。时间轴为空也可以继续看星空。" else "还没有加载观测包。现在可回到工作台选择观测包目录。")
            } else {
                if (relatedIndices.isNotEmpty()) {
                    Text(
                        text = "◆ 与选中目标同名的事件",
                        style = UiType.Caption,
                        color = UiTokens.Selected,
                    )
                }
                for (row in rows) {
                    val related = row.index in relatedIndices
                    val selected = row.index == selectedIndex
                    val color = when {
                        row.outOfRange -> UiTokens.TextMuted
                        selected || related -> UiTokens.TextPrimary
                        else -> UiTokens.TextSecondary
                    }
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(14.dp))
                            .background(
                                when {
                                    selected -> UiTokens.Selected.copy(alpha = 0.16f)
                                    else -> UiTokens.NeutralTrack
                                },
                            )
                            // 48dp 最小热区：手部射线整行可点，文字垂直居中。
                            .defaultMinSize(minHeight = 52.dp)
                            .clickable(role = Role.Button) { onSelect(row) }
                            .padding(horizontal = 14.dp, vertical = 8.dp)
                            .wrapContentHeight(Alignment.CenterVertically),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            text = "#${row.index}",
                            style = UiType.Caption,
                            color = if (selected) UiTokens.Selected else UiTokens.TextMuted,
                        )
                        Column(Modifier.weight(1f)) {
                            Text(
                                text = (if (related) "◆ " else "") + row.label,
                                style = UiType.Body,
                                color = color,
                            )
                            Text(
                                text = row.atText + " · " + row.sampleText +
                                    (row.note?.let { "（$it）" }.orEmpty()),
                                style = UiType.Caption,
                                color = UiTokens.TextTertiary,
                            )
                        }
                    }
                }
            }
        }
    }
}
