package com.mbdsdr.spatial.dsp

/**
 * SSTV 图像解码器的最小公共面：行进度、完整标记与 ARGB 预览。
 * Robot 36（逐行 Cb/Cr 隔行共享）与 Robot 72（每行 Y/Cr/Cb 全段）都实现它，
 * 面板据此逐行显示进度，不必关心具体制式。
 */
interface SstvImageDecoder {
    val width: Int
    val height: Int
    val rowsDecoded: Int
    val complete: Boolean
    val imageArgb: IntArray
    fun push(samples: ShortArray, count: Int): Boolean
    fun reset()
}
