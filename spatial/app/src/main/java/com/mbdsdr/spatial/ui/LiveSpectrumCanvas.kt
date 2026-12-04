package com.mbdsdr.spatial.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collect
import com.mbdsdr.spatial.sdr.SdrFormat
import com.mbdsdr.spatial.sky.SpectrumColors
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text

private val BarTop = SpectrumColors.BarTop
private val BarBottom = SpectrumColors.BarBottom
private val CenterLine = SpectrumColors.CenterLine
private val PeakMarker = SpectrumColors.PeakMarker

/**
 * 实时 SDR 幅度谱（PICO 主窗内的小画布）。
 *
 * 只画「按峰值归一化后的相对高度」——不是 dBm，也没有天线/滤波校准；
 * 中心线对应调谐频率。空数组时明说还没数据，不画假噪声底。
 * 传入 [onTapFraction] 时，点击画布会回传横向比例（0=左端、1=右端），
 * 由调用方换算成频率；画布本身不猜调谐目标。
 */
@Composable
fun LiveSpectrumCanvas(
    spectrum: FloatArray,
    modifier: Modifier = Modifier,
    onTapFraction: ((Double) -> Unit)? = null,
) {
    Box(modifier = modifier, contentAlignment = Alignment.Center) {
        // 坐标网格不是频谱数据：无帧时也保留仪器尺度，避免空窗口像一块黑板。
        Canvas(modifier = Modifier.fillMaxSize().padding(8.dp)) {
            val w = size.width
            val h = size.height
            if (w <= 0f || h <= 0f) return@Canvas
            val grid = UiTokens.Edge.copy(alpha = 0.30f)
            for (i in 1 until 8) {
                val x = w * i / 8f
                drawLine(grid, Offset(x, 0f), Offset(x, h), strokeWidth = 1f)
            }
            for (i in 1 until 4) {
                val y = h * i / 4f
                drawLine(grid, Offset(0f, y), Offset(w, y), strokeWidth = 1f)
            }
            drawLine(
                color = CenterLine.copy(alpha = 0.55f),
                start = Offset(w / 2f, 0f),
                end = Offset(w / 2f, h),
                strokeWidth = 1.5f,
            )
        }
        if (spectrum.isEmpty()) {
            Text(
                text = "还没有频谱数据（点「开始接收」）",
                style = PicoTheme.typography.bodyLarge,
                color = UiTokens.TextSecondary,
            )
        } else {
            // 数据可能高于 30 Hz；只把最新一帧按 33ms 节奏送进绘制，
            // 避免每来一帧就重组 Canvas。
            val latest = rememberUpdatedState(spectrum)
            var shown by remember { mutableStateOf(spectrum) }
            LaunchedEffect(Unit) {
                var lastNanos = 0L
                snapshotFlow { latest.value }.collect { incoming ->
                    if (incoming === shown) return@collect
                    val now = System.nanoTime()
                    val waitMs = 33L - (now - lastNanos) / 1_000_000
                    if (waitMs > 0) delay(waitMs)
                    shown = incoming
                    lastNanos = System.nanoTime()
                }
            }
            val bars = remember(shown) { SdrFormat.normalizedBars(shown) }
            val peaks = remember(shown) { SdrFormat.peakBins(shown) }
            // 路径对象缓存复用，绘制时只 reset + 重新填，不每帧新建。
            val barsPath = remember { Path() }
            val peaksPath = remember { Path() }
            val tapModifier = if (onTapFraction == null) {
                Modifier
            } else {
                Modifier.pointerInput(onTapFraction) {
                    detectTapGestures { offset ->
                        val width = size.width
                        if (width > 0) {
                            onTapFraction.invoke(
                                (offset.x / width).toDouble().coerceIn(0.0, 1.0),
                            )
                        }
                    }
                }
            }
            Canvas(
                modifier = Modifier.fillMaxSize().padding(8.dp).then(tapModifier),
            ) {
                val plotWidth = size.width
                val plotHeight = size.height
                if (plotWidth <= 0f || plotHeight <= 0f) return@Canvas
                val slot = plotWidth / bars.size
                val barWidth = (slot * 0.9f).coerceAtLeast(1f)
                barsPath.reset()
                for (i in bars.indices) {
                    val level = bars[i].coerceIn(0f, 1f)
                    if (level <= 0f) continue
                    val h = plotHeight * level
                    val x = slot * i
                    val y = plotHeight - h
                    barsPath.addRect(
                        androidx.compose.ui.geometry.Rect(x, y, x + barWidth, y + h),
                    )
                }
                // 一次 drawPath 画完所有柱，不再每根柱子建一个渐变 Brush。
                if (!barsPath.isEmpty) {
                    drawPath(
                        path = barsPath,
                        brush = Brush.verticalGradient(
                            colors = listOf(BarTop, BarBottom),
                            startY = 0f,
                            endY = plotHeight,
                        ),
                    )
                }
                // 峰值标记：短竖线在柱顶上方；只是视觉提示，不写频率/功率数字。
                peaksPath.reset()
                var peaksStarted = false
                for (i in peaks) {
                    if (i !in bars.indices) continue
                    val level = bars[i].coerceIn(0f, 1f)
                    if (level <= 0f) continue
                    val y = plotHeight * (1f - level)
                    val cx = slot * i + barWidth / 2f
                    peaksPath.moveTo(cx, (y - 2f).coerceAtLeast(0f))
                    peaksPath.lineTo(cx, (y - 14f).coerceAtLeast(0f))
                    peaksStarted = true
                }
                if (peaksStarted) {
                    drawPath(peaksPath, PeakMarker, style = Stroke(2f))
                }
                drawLine(
                    color = CenterLine,
                    start = Offset(plotWidth / 2f, 0f),
                    end = Offset(plotWidth / 2f, plotHeight),
                    strokeWidth = 1.5f,
                )
            }
        }
    }
}
