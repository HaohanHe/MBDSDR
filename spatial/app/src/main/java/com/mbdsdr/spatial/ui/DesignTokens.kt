package com.mbdsdr.spatial.ui

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

/**
 * “夜航 / Nocturne”视觉语义：深夜蓝黑底、暖象牙正文、低饱和黄铜色作为
 * 唯一强调。状态色只承担状态，不再用青、粉、紫、薄荷同时装饰界面。
 *
 * 面板保持足够不透明度，以兼容 Stage 星空、透视卧室和明亮白墙；
 * 次要文字也保持可读对比度，不能用半透明小字制造“精致”的假象。
 */
object UiTokens {
    const val ARGB_VOID = 0xFF05070C
    const val ARGB_ABYSS = 0xFF090E16
    const val ARGB_HORIZON = 0xFF101722
    const val ARGB_VEIL = 0xFF182231
    const val ARGB_EDGE = 0xFF2A3648
    const val ARGB_STARLIGHT = 0xFFF3E9D6
    const val ARGB_MOON = 0xFFC7D0DD
    const val ARGB_DUST = 0xFF98A2B2
    const val ARGB_SOLAR = 0xFFD8A25E
    const val ARGB_LUNAR = 0xFF8FA9BF
    const val ARGB_LIFE = 0xFF93AA86
    const val ARGB_WARNING = 0xFFC99768
    const val ARGB_DANGER = 0xFFD07A70

    val Void = Color(ARGB_VOID)
    val Abyss = Color(ARGB_ABYSS)
    val Horizon = Color(ARGB_HORIZON)
    val Veil = Color(ARGB_VEIL)
    val Edge = Color(ARGB_EDGE)

    /** 在线、读数、可依据的数据：克制的月岩蓝。 */
    val Status = Color(ARGB_LUNAR)
    val StatusSoft = Color(0xFFB7CBD8)
    /** 选中、瞄准、当前目标：暖黄铜，不再使用玫瑰粉。 */
    val Selected = Color(ARGB_SOLAR)
    val SelectedPressed = Color(0x40D8A25E)
    val SelectedTrack = Color(0x24D8A25E)
    /** 诚实提示、缺测和演示标记：暖琥珀。 */
    val Honest = Color(ARGB_WARNING)
    val HonestDim = Color(0x40C99768)
    val Danger = Color(ARGB_DANGER)
    val DangerDim = Color(0x33D07A70)
    val Success = Color(ARGB_LIFE)
    /** 保留旧语义名；智能体活动不再单独使用紫色霓虹。 */
    val Agent = Color(0xFFA9B7C6)
    val AgentDim = Color(0x26A9B7C6)

    val TextPrimary = Color(ARGB_STARLIGHT)
    val TextSecondary = Color(ARGB_MOON)
    val TextTertiary = Color(0xFFA6B0BE)
    val TextMuted = Color(ARGB_DUST)

    val Panel = Color(0xF2090E16)
    val PanelSoft = Color(0xE6090E16)
    val PanelDock = Color(0xF2090E16)
    val PanelTop = Color(0xF20C131D)
    val PanelBottom = Color(0xF2080D14)
    val PanelRaised = Color(0xFF111A24)
    val NeutralTrack = Color(0x14F3E9D6)
    val NeutralHover = Color(0x24F3E9D6)
    val Hairline = Color(0x1AF3E9D6)
    val HairlineStrong = Color(0x30F3E9D6)

    val VoidTop = Color(0xFF04060B)
    val VoidMid = Color(0xFF070C14)
    val VoidLow = Color(0xFF0B111B)
    /** 仅保留极弱的地平线大气，不画装饰性极光。 */
    val Aurora = Color(0xFF182231)
    val HorizonGlow = Color(0x18263445)
}

/** 四档主要排版，保留 Display/Numeric 兼容别名；正文使用常规字重。 */
object UiType {
    val Display = TextStyle(
        fontSize = 32.sp, lineHeight = 40.sp, fontWeight = FontWeight.Normal,
    )
    val Title = TextStyle(
        fontSize = 24.sp, lineHeight = 31.sp, fontWeight = FontWeight.Normal,
    )
    val Headline = TextStyle(
        fontSize = 20.sp, lineHeight = 27.sp, fontWeight = FontWeight.Medium,
    )
    val Body = TextStyle(
        fontSize = 16.sp, lineHeight = 23.sp, fontWeight = FontWeight.Normal,
    )
    val Value = TextStyle(
        fontSize = 19.sp, lineHeight = 25.sp, fontWeight = FontWeight.Medium,
    )
    // PICO 文字规范：CJK 小字号（≤17sp）推荐 Medium，避免细笔画在头显里发虚、闪烁。
    // 这两档只用于读数、提示等小字，恰好是最需要这条规则的地方。
    val Caption = TextStyle(
        fontSize = 14.sp, lineHeight = 20.sp, fontWeight = FontWeight.Medium,
    )
    val Micro = TextStyle(
        fontSize = 13.sp, lineHeight = 18.sp, fontWeight = FontWeight.Medium,
    )
    val Numeric = TextStyle(
        fontSize = 28.sp, lineHeight = 33.sp, fontWeight = FontWeight.Normal,
    )
}
