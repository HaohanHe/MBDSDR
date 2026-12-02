package com.mbdsdr.spatial.ui

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

/**
 * 语义色 token：状态=青，选中=玫瑰，诚实提示=金。
 * 只放语义，不按控件命名；新增控件先选语义再取色，避免同一状态三种黄。
 *
 * 这一版把「后室灰玻璃」换成夜航驾驶舱：深空蓝底、暖象牙字、青色读数、
 * 玫瑰选中、金色诚实提示。所有面板自带不透明底，不再依赖系统材质背景，
 * 因此在纯 VR、透视叠加、卧室白墙前都能保持同一对比度。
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
    /** 失败/阻塞：低饱和红，不抢主视觉。 */
    val Danger = Color(0xFFFF7189)
    val DangerDim = Color(0x33FF7189)
    /** 成功/已完成：薄荷绿，和青色可区分。 */
    val Success = Color(0xFF6EE7B7)
    /** 智能体活动：淡紫，只用于「AI 正在替你做事」。 */
    val Agent = Color(0xFFB9A2FF)
    val AgentDim = Color(0x33B9A2FF)
    /** 中性文字层级。 */
    val TextPrimary = Color(0xFFF4EAD8)
    val TextSecondary = Color(0xB8F4EAD8)
    val TextTertiary = Color(0x99F4EAD8)
    val TextMuted = Color(0x6BF4EAD8)
    /** 暗玻璃底。 */
    val Panel = Color(0xF20A1024)
    val PanelSoft = Color(0xE60A1024)
    val PanelDock = Color(0xF70A1024)
    val PanelTop = Color(0xF00E1730)
    val PanelBottom = Color(0xF2080D1B)
    val PanelRaised = Color(0xFF111C36)
    val NeutralTrack = Color(0x1FFFFFFF)
    /** 分隔线/描边：一条极暗的白，不画实线边框。 */
    val Hairline = Color(0x1AFFFFFF)
    val HairlineStrong = Color(0x2EFFFFFF)
    /** 天空背景与极光。 */
    val VoidTop = Color(0xFF05070F)
    val VoidMid = Color(0xFF070C1A)
    val VoidLow = Color(0xFF0A1124)
    val Aurora = Color(0xFF2C5E93)
    val HorizonGlow = Color(0x2E3E6FA8)
}

/**
 * 官方 window-sizing 下限：正文 ≥12dp、CJK 用 Medium、单档不超过 17sp。
 *
 * 头显里文字按「一米外读」设计，比手机大一档：正文 14sp、读数 16sp、
 * 标题 22sp；仍不超 SDK 的单档上限之外太多，避免窗口重排时跳字号。
 */
object UiType {
    val Display = TextStyle(fontSize = 34.sp, lineHeight = 42.sp, fontWeight = FontWeight.Medium)
    val Title = TextStyle(fontSize = 24.sp, lineHeight = 30.sp, fontWeight = FontWeight.Medium)
    val Headline = TextStyle(fontSize = 20.sp, lineHeight = 26.sp, fontWeight = FontWeight.Medium)
    val Body = TextStyle(fontSize = 17.sp, lineHeight = 23.sp, fontWeight = FontWeight.Medium)
    val Value = TextStyle(fontSize = 19.sp, lineHeight = 25.sp, fontWeight = FontWeight.Medium)
    val Caption = TextStyle(fontSize = 14.sp, lineHeight = 19.sp, fontWeight = FontWeight.Medium)
    val Micro = TextStyle(fontSize = 13.sp, lineHeight = 18.sp, fontWeight = FontWeight.Medium)
    val Numeric = TextStyle(fontSize = 30.sp, lineHeight = 34.sp, fontWeight = FontWeight.Medium)
}
