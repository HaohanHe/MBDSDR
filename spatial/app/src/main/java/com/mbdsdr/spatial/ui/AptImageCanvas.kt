package com.mbdsdr.spatial.ui

import android.graphics.Bitmap
import androidx.compose.foundation.Canvas
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import com.mbdsdr.spatial.dsp.AptDecoder
import kotlin.math.min

/**
 * APT 预览：把解码结果的 A | 分隔 | B 灰度位图等比缩放后居中画出。
 *
 * APT 一行 2 个通道共 2080 像素、只有 2 行/秒，图幅又宽又扁，所以这里
 * 做 letterbox 而不是拉伸；[version] 变化时重建位图（结果对象内部是数组，
 * Compose 不感知其内容变化）。
 */
@Composable
fun AptImageCanvas(
    result: AptDecoder.Result,
    version: Int,
    modifier: Modifier = Modifier,
) {
    if (!result.present || result.width <= 0 || result.height <= 0) return
    val image = remember(version) {
        val bitmap = Bitmap.createBitmap(result.width, result.height, Bitmap.Config.ARGB_8888)
        bitmap.setPixels(
            result.pixels,
            0,
            result.width,
            0,
            0,
            result.width,
            result.height,
        )
        bitmap.asImageBitmap()
    }
    Canvas(modifier = modifier) {
        if (size.width <= 0f || size.height <= 0f) return@Canvas
        val scale = min(size.width / result.width, size.height / result.height)
        val w = (result.width * scale).toInt().coerceAtLeast(1)
        val h = (result.height * scale).toInt().coerceAtLeast(1)
        drawImage(
            image = image,
            dstOffset = IntOffset(
                ((size.width - w) / 2f).toInt(),
                ((size.height - h) / 2f).toInt(),
            ),
            dstSize = IntSize(w, h),
        )
    }
}
