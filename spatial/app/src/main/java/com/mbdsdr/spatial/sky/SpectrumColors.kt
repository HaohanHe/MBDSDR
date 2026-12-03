package com.mbdsdr.spatial.sky

import androidx.compose.ui.graphics.Color

/**
 * 频谱配色（实时与回放共用）。
 *
 * 夜航语义：用月岩蓝到深空的纵向渐变表示幅度，峰值用黄铜标记；
 * 不再使用高饱和青蓝，避免整块频谱变成霓虹灯管。
 */
internal object SpectrumColors {
    val BarTop = Color(0xFFC9D8E6)
    val BarBottom = Color(0xFF12203A)
    val CenterLine = Color(0x33F3E9D6)
    val PeakMarker = Color(0xFFD8A25E)
}
