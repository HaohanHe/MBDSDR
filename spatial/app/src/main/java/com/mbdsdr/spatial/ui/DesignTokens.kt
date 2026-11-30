package com.mbdsdr.spatial.ui

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

/**
 * 语义色 token：状态=青，选中=玫瑰，诚实提示=金。
 * 只放语义，不按控件命名；新增控件先选语义再取色，避免同一状态三种黄。
 */
object UiTokens {
    /** 正常状态、在线读数、可依据的数值。 */
    val Status = Color(0xFF59E3FF)
    val StatusSoft = Color(0xFF9BE9FF)
    /** 选中、瞄准、当前项。 */
    val Selected = Color(0xFFFF8FB1)
    val SelectedPressed = Color(0x40FF8FB1)
    val SelectedTrack = Color(0x33FF8FB1)
    /** 诚实提示：缺测、示例值、口径限制、未完成。 */
    val Honest = Color(0xFFF5C76A)
    val HonestDim = Color(0x40F5C76A)
    /** 中性文字层级。 */
    val TextPrimary = Color(0xFFF4EAD8)
    val TextSecondary = Color(0xB8F4EAD8)
    val TextTertiary = Color(0x99F4EAD8)
    /** 暗玻璃底。 */
    val Panel = Color(0xE60A1024)
    val PanelSoft = Color(0xCC0A1024)
    val PanelDock = Color(0xD90A1024)
    val NeutralTrack = Color(0x1FFFFFFF)
}

/**
 * 官方 window-sizing 下限：正文 ≥12dp、CJK 用 Medium、单档不超过 17sp。
 * 这里只给 HUD/按钮用的三档，避免把 SDK 的整套 typography 抄一遍。
 */
object UiType {
    val Body = TextStyle(fontSize = 12.sp, lineHeight = 17.sp, fontWeight = FontWeight.Medium)
    val Value = TextStyle(fontSize = 15.sp, lineHeight = 20.sp, fontWeight = FontWeight.Medium)
    val Title = TextStyle(fontSize = 17.sp, lineHeight = 22.sp, fontWeight = FontWeight.Medium)
}
