package com.mbdsdr.spatial.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import com.mbdsdr.spatial.data.PassRow
import com.pico.spatial.ui.design.Text

/** 最多显示的行数；超出部分明确告知条数，不静默截断。 */
private const val MAX_ROWS = 8

/**
 * 过境面板：名称 / 开始时刻 / 历时 / 最高仰角。
 *
 * 可疑过境用金色（诚实提示）并在下一行给出原因；空表说明缺的是 TLE 或计算，
 * 而不是画一张空列表。
 */
@Composable
fun PassesPanel(rows: List<PassRow>, modifier: Modifier = Modifier) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        SectionTitle("过境（${rows.size}）")
        if (rows.isEmpty()) {
            EmptyHint("没有过境数据：缺少 TLE 或尚未计算。离线时先看已缓存的过境。")
        } else {
            for (row in rows.take(MAX_ROWS)) {
                val color = if (row.suspect) UiTokens.Honest else UiTokens.TextPrimary
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(12.dp))
                        .background(UiTokens.NeutralTrack)
                        .padding(horizontal = 12.dp, vertical = 8.dp),
                    verticalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            text = row.name,
                            modifier = Modifier.weight(1f),
                            style = UiType.Body,
                            color = color,
                        )
                        Text(
                            text = row.startText,
                            style = UiType.Caption,
                            color = UiTokens.TextSecondary,
                        )
                    }
                    Text(
                        text = "历时 ${row.durText} · 最高 ${row.altText}",
                        style = UiType.Caption,
                        color = UiTokens.TextTertiary,
                    )
                    if (row.suspect) {
                        row.suspectText?.let {
                            Text(text = it, style = UiType.Caption, color = color)
                        }
                    }
                }
            }
            if (rows.size > MAX_ROWS) {
                Text(
                    text = "还有 ${rows.size - MAX_ROWS} 条未显示",
                    style = UiType.Caption,
                    color = UiTokens.TextMuted,
                )
            }
        }
    }
}
