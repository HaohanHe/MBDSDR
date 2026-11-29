package com.mbdsdr.spatial.ui

import android.graphics.Bitmap
import androidx.compose.foundation.Canvas
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.unit.IntSize
import com.mbdsdr.spatial.dsp.SstvRobot36Decoder

/**
 * Robot 36 预览：把 [SstvRobot36Decoder.imageArgb] 画成位图。
 *
 * 解满前是逐行灰度（色度要先收齐全帧）；解满后同一数组变成彩色。
 * 未解到的行 alpha=0（透出面板背景）。
 * [version] 每解出一行变化一次，Compose 只在这时重建位图；
 * 解码器本身是普通对象，内部写入 Compose 不感知。
 */
@Composable
fun SstvImageCanvas(
    decoder: SstvRobot36Decoder,
    version: Int,
    modifier: Modifier = Modifier,
) {
    val image = remember(version) {
        val pixels = decoder.imageArgb.copyOf()
        val bitmap = Bitmap.createBitmap(
            SstvRobot36Decoder.WIDTH,
            SstvRobot36Decoder.HEIGHT,
            Bitmap.Config.ARGB_8888,
        )
        bitmap.setPixels(
            pixels,
            0,
            SstvRobot36Decoder.WIDTH,
            0,
            0,
            SstvRobot36Decoder.WIDTH,
            SstvRobot36Decoder.HEIGHT,
        )
        bitmap.asImageBitmap()
    }
    Canvas(modifier = modifier) {
        if (size.width <= 0f || size.height <= 0f) return@Canvas
        drawImage(
            image = image,
            dstSize = IntSize(size.width.toInt(), size.height.toInt()),
        )
    }
}
