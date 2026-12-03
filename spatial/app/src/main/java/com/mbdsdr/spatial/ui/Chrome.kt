package com.mbdsdr.spatial.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.pico.spatial.ui.design.Text
import com.pico.spatial.ui.design.TextFieldColors
import com.pico.spatial.ui.design.TextFieldDefaults

/**
 * 空间界面的公共外观件：夜航玻璃、胶囊、读数块。
 *
 * 设计约束：
 * - 面板自己铺不透明夜蓝渐变，不赌系统材质背景是深色；
 * - 正文最小 14sp、可点高度最小 52dp（手部射线/控制器都好命中）；
 * - 语义色只从 [UiTokens] 取，状态永远同时有文字，不靠颜色单独表达。
 */

/**
 * 设计库的 TextField 默认跟随 PicoTheme 的浅色 ColorScheme：放在我们的深色面板上，
 * 输入值会变成近黑色而「隐身」（实测频率 145.800 完全看不见）。这里统一换成
 * 夜航配色；背景保持透明，让面板自己的底色透出来。
 */
@Composable
fun darkTextFieldColors(): TextFieldColors = TextFieldDefaults.textFieldColors(
    textColor = UiTokens.TextPrimary,
    backgroundColor = Color.Transparent,
    focusedColor = UiTokens.Selected,
    placeholderColor = UiTokens.TextMuted,
    errorColor = UiTokens.Danger,
)

/** 安静的深空底：只有近乎不可察的层次，不使用彩色极光装饰。 */
@Composable
fun NightGlassBackdrop(modifier: Modifier = Modifier) {
    Box(modifier.fillMaxSize().background(Brush.verticalGradient(
        listOf(UiTokens.VoidTop, UiTokens.VoidMid, UiTokens.VoidLow),
    ))) {
        Box(
            Modifier
                .align(Alignment.BottomCenter)
                .fillMaxWidth()
                .height(220.dp)
                .background(Brush.verticalGradient(
                    listOf(Color.Transparent, UiTokens.HorizonGlow),
                )),
        )
    }
}

/** 夜航玻璃卡：不透明渐变底 + 顶部一条极细高光，替代白玻璃材质底。 */
@Composable
fun GlassPanel(
    modifier: Modifier = Modifier,
    radius: Int = 22,
    padding: Int = 18,
    content: @Composable ColumnScope.() -> Unit,
) {
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(radius.dp))
            .background(Brush.verticalGradient(
                listOf(UiTokens.PanelTop, UiTokens.PanelBottom),
            ))
            .padding(padding.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
        content = content,
    )
}

/** 大标题块：小字眉题 + 主标题 + 一行解释。 */
@Composable
fun PanelHeader(
    title: String,
    kicker: String? = null,
    subtitle: String? = null,
    modifier: Modifier = Modifier,
) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(3.dp)) {
        kicker?.let {
            Text(
                text = it.uppercase(),
                style = UiType.Micro.copy(letterSpacing = 1.6.sp),
                color = UiTokens.Status.copy(alpha = 0.85f),
            )
        }
        Text(text = title, style = UiType.Title, color = UiTokens.TextPrimary)
        subtitle?.let {
            Text(text = it, style = UiType.Caption, color = UiTokens.TextMuted)
        }
    }
}

/** 小节标题：左侧一条短竖线，右侧可放操作。 */
@Composable
fun SectionTitle(
    text: String,
    modifier: Modifier = Modifier,
    trailing: @Composable RowScope.() -> Unit = {},
) {
    Row(
        modifier = modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Box(
            Modifier
                .width(2.dp)
                .height(12.dp)
                .clip(RoundedCornerShape(2.dp))
                .background(UiTokens.Selected),
        )
        Text(text = text, style = UiType.Value, color = UiTokens.TextPrimary)
        Box(Modifier.weight(1f))
        trailing()
    }
}

/** 一条极细分隔线。 */
@Composable
fun Hairline(modifier: Modifier = Modifier) {
    Box(
        modifier
            .fillMaxWidth()
            .height(1.dp)
            .background(Brush.horizontalGradient(
                listOf(Color.Transparent, UiTokens.HairlineStrong, Color.Transparent),
            )),
    )
}

/** 状态胶囊：小圆点 + 文字，永远两者都有。 */
@Composable
fun StatusChip(
    text: String,
    tone: Color = UiTokens.Status,
    modifier: Modifier = Modifier,
) {
    Row(
        modifier = modifier
            .clip(RoundedCornerShape(8.dp))
            .background(tone.copy(alpha = 0.09f))
            .padding(horizontal = 10.dp, vertical = 5.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Box(
            Modifier
                .width(6.dp)
                .height(6.dp)
                .clip(RoundedCornerShape(999.dp))
                .background(tone),
        )
        Text(text = text, style = UiType.Caption, color = tone)
    }
}

/** 紧凑操作：12dp 圆角；选中态使用黄铜色，不使用霓虹渐变。 */
@Composable
fun ActionChip(
    text: String,
    on: Boolean = false,
    enabled: Boolean = true,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
) {
    val interaction = remember { MutableInteractionSource() }
    val pressed by interaction.collectIsPressedAsState()
    val background = when {
        !enabled -> Color(0x0DFFFFFF)
        pressed -> UiTokens.SelectedPressed
        on -> UiTokens.SelectedTrack
        else -> UiTokens.NeutralTrack
    }
    Box(
        modifier = modifier
            .defaultMinSize(minWidth = 56.dp, minHeight = 52.dp)
            .clip(RoundedCornerShape(12.dp))
            .background(background)
            .clickable(
                interactionSource = interaction,
                indication = null,
                enabled = enabled,
                role = Role.Button,
                onClick = onClick,
            )
            .padding(horizontal = 16.dp, vertical = 10.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = text,
            style = UiType.Body,
            color = when {
                !enabled -> UiTokens.TextMuted
                on -> UiTokens.Selected
                else -> UiTokens.TextPrimary
            },
        )
    }
}

/** 主操作：低饱和黄铜实底 + 深色文字，只用于当前最重要的一步。 */
@Composable
fun PrimaryAction(
    text: String,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    onClick: () -> Unit,
) {
    val interaction = remember { MutableInteractionSource() }
    val pressed by interaction.collectIsPressedAsState()
    Box(
        modifier = modifier
            .defaultMinSize(minWidth = 64.dp, minHeight = 56.dp)
            .clip(RoundedCornerShape(12.dp))
            .background(
                when {
                    !enabled -> Color(0x14F3E9D6)
                    pressed -> UiTokens.SelectedPressed
                    else -> UiTokens.Selected
                },
            )
            .clickable(
                interactionSource = interaction,
                indication = null,
                enabled = enabled,
                role = Role.Button,
                onClick = onClick,
            )
            .padding(horizontal = 22.dp, vertical = 12.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = text,
            style = UiType.Value.copy(fontWeight = FontWeight.Medium),
            color = if (enabled) Color(0xFF180C18) else UiTokens.TextMuted,
        )
    }
}

/** 读数块：大数字 + 单位 + 说明。 */
@Composable
fun MetricBlock(
    value: String,
    label: String,
    unit: String? = null,
    tone: Color = UiTokens.Status,
    modifier: Modifier = Modifier,
) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(1.dp)) {
        Row(verticalAlignment = Alignment.Bottom) {
            Text(text = value, style = UiType.Numeric, color = tone)
            unit?.let {
                Text(
                    text = it,
                    modifier = Modifier.padding(start = 3.dp, bottom = 4.dp),
                    style = UiType.Caption,
                    color = tone.copy(alpha = 0.75f),
                )
            }
        }
        Text(text = label, style = UiType.Caption, color = UiTokens.TextMuted)
    }
}

/** 细进度条：轨道白 8%，填充按语义色。 */
@Composable
fun ProgressBar(
    fraction: Float,
    modifier: Modifier = Modifier,
    tone: Color = UiTokens.Status,
    height: Int = 6,
) {
    val f = fraction.coerceIn(0f, 1f)
    Box(
        modifier
            .fillMaxWidth()
            .height(height.dp)
            .clip(RoundedCornerShape(999.dp))
            .background(Color(0x1FFFFFFF)),
    ) {
        Box(
            Modifier
                .fillMaxWidth(f)
                .height(height.dp)
                .clip(RoundedCornerShape(999.dp))
                .background(Brush.horizontalGradient(listOf(tone.copy(alpha = 0.75f), tone))),
        )
    }
}

/** 诚实提示/错误提示：一条左侧色条 + 文字，不铺满整卡。 */
@Composable
fun NoticeLine(
    text: String,
    tone: Color = UiTokens.Honest,
    modifier: Modifier = Modifier,
) {
    Row(
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(tone.copy(alpha = 0.08f))
            .padding(horizontal = 10.dp, vertical = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Box(
            Modifier
                .padding(top = 3.dp)
                .width(2.dp)
                .height(12.dp)
                .clip(RoundedCornerShape(2.dp))
                .background(tone),
        )
        Text(text = text, style = UiType.Caption, color = tone)
    }
}

/** 空态：一句人话说明「现在没有什么、可以做什么」。 */
@Composable
fun EmptyHint(
    text: String,
    modifier: Modifier = Modifier,
) {
    Box(
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(Color(0x0DFFFFFF))
            .padding(horizontal = 14.dp, vertical = 12.dp),
    ) {
        Text(text = text, style = UiType.Caption, color = UiTokens.TextTertiary)
    }
}

/**
 * 演示级状态列：眉题 + 大读数 + 一行事实。
 * 现场投影时，后排先看大字，再决定要不要读说明。
 */
@Composable
fun StatusColumn(
    label: String,
    value: String,
    detail: String,
    tone: Color,
    modifier: Modifier = Modifier,
) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(
            text = label,
            style = UiType.Micro.copy(letterSpacing = 1.4.sp),
            color = UiTokens.TextMuted,
        )
        Text(text = value, style = UiType.Title, color = tone)
        Text(text = detail, style = UiType.Caption, color = UiTokens.TextTertiary)
    }
}

