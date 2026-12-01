package com.mbdsdr.spatial.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import com.mbdsdr.spatial.data.PassRow
import com.mbdsdr.spatial.ui.UiTokens
import com.mbdsdr.spatial.ui.UiType
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text

/** 最多显示的行数；超出部分明确告知条数，不静默截断。 */
private const val MAX_ROWS = 8

/**
 * 过境面板：名称 / 开始时刻 / 历时 / 最高仰角。
 *
 * 可疑过境用低饱和红字，并在下一行附 bundle 给出的原因；
 * 空表时说明缺的是 TLE 或计算，而不是画一张空列表。
 *
 * [onSelect] 非空时每行可点：选中一行即让调用方推进任务（「查过境」→ 下一步）。
 * [selectedIndex] 只用于高亮，面板本身不改任务状态。
 */
@Composable
fun PassesPanel(
    rows: List<PassRow>,
    modifier: Modifier = Modifier,
    selectedIndex: Int? = null,
    onSelect: ((Int) -> Unit)? = null,
) {
    Column(modifier = modifier, verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(text = "过境（${rows.size}）", style = PicoTheme.typography.bodyLarge)
        if (rows.isEmpty()) {
            Text(
                text = "没有过境数据（缺少 TLE 或未计算）",
                style = UiType.Body,
                color = UiTokens.Honest,
            )
        } else {
            for ((index, row) in rows.take(MAX_ROWS).withIndex()) {
                val color = if (row.suspect) {
                    PicoTheme.colorTokens.SubRed60
                } else {
                    UiTokens.TextSecondary
                }
                val selected = selectedIndex == index
                Text(
                    text = "${row.name}  ${row.startText}  ${row.durText}  最高 ${row.altText}",
                    modifier = Modifier
                        .fillMaxWidth()
                        .then(
                            if (onSelect != null) {
                                Modifier
                                    .clip(RoundedCornerShape(6.dp))
                                    .background(if (selected) UiTokens.SelectedTrack else UiTokens.NeutralTrack)
                                    .clickable { onSelect(index) }
                                    .padding(horizontal = 6.dp, vertical = 4.dp)
                            } else {
                                Modifier
                            }
                        ),
                    style = PicoTheme.typography.bodySmall,
                    color = color,
                )
                if (row.suspect) {
                    row.suspectText?.let {
                        Text(
                            text = it,
                            modifier = Modifier.fillMaxWidth().padding(start = 12.dp),
                            style = PicoTheme.typography.bodySmall,
                            color = color,
                        )
                    }
                }
            }
            if (rows.size > MAX_ROWS) {
                Text(
                    text = "还有 ${rows.size - MAX_ROWS} 条未显示",
                    style = PicoTheme.typography.bodySmall,
                    color = PicoTheme.colorTokens.LabelTertiaryAlpha,
                )
            }
            if (onSelect != null) {
                Text(
                    text = "点一条过境即选中并进入下一步",
                    style = PicoTheme.typography.bodySmall,
                    color = PicoTheme.colorTokens.LabelTertiaryAlpha,
                )
            }
        }
    }
}
