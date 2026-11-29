package com.mbdsdr.spatial.sky

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mbdsdr.spatial.data.Dso
import com.mbdsdr.spatial.data.DsoHonesty
import com.mbdsdr.spatial.data.DsoSource
import com.mbdsdr.spatial.data.Star
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text

private const val CANVAS_PADDING_PX = 24f

/* 夜色 palette：取自真实夜天球——靛蓝主导、金色连线、玫瑰选中、青蓝深空符号。 */
private val NightTop = Color(0xFF04060F)
private val NightMid = Color(0xFF0A1024)
private val NightLow = Color(0xFF141E3C)
private val StarCore = Color(0xFFEAF2FF)
private val StarGlow = Color(0xFF9FC4FF)
private val LineGold = Color(0xFFF5C76A)
private val PickRose = Color(0xFFFF7A9C)
private val DsoCyan = Color(0xFF59E3FF)
private val PaperDim = Color(0xB8F4EAD8)

internal fun countText(
    shown: Int,
    totalStars: Int,
    truncated: Boolean,
    dsoCount: Int,
    baseCount: Int = 0,
): String = (if (baseCount > 0) "底图 $baseCount 颗 · " else "") +
    "包内标记可见 $shown/$totalStars 颗" +
    (if (truncated) "（已按星等截断）" else "") +
    (if (dsoCount > 0) " · 深空目录 $dsoCount" else "")

private fun dsoHonestyText(honesty: DsoHonesty?): String {
    val altaz = when (honesty?.altazSource) {
        "geometric" -> "几何 alt/az"
        "unavailable" -> "alt/az 不可用"
        else -> "alt/az 口径未知"
    }
    val refraction = when (honesty?.refraction) {
        false -> "无折射"
        true -> "含折射"
        else -> "折射未知"
    }
    val properMotion = when (honesty?.properMotionApplied) {
        false -> "无自行推进"
        true -> "含自行推进"
        else -> "自行未知"
    }
    return "$altaz · $refraction · $properMotion · 仅类型符号，不表示形态/表面亮度"
}

/**
 * 天球画布：夜幕渐变 + 地平圈 + 方位刻度 + 依星等定大小带辉光的星点 +
 * 真实星座连线（金色）+ 中文星名 + DSO 类型符号。
 * DSO 只画目录类型符号；来源与未知量口径随图层显示，不画形态照片或表面亮度。
 *
 * `stars` 为空时只显示空态文案，不画任何星点或示意星——没有观测包就不伪造天空。
 * 内置底图（BaseSky，真实 HYG 子集）由调用方传入 stars，口径文案随底图显示。
 * `emptyHint` 说明「已加载但没星」的具体原因；它为 null 且 `loaded=false` 时
 * 才走未加载文案。
 */
@Composable
fun SkyCanvas(
    stars: List<Star>,
    modifier: Modifier = Modifier,
    totalStars: Int = stars.size,
    truncated: Boolean = false,
    selected: Star? = null,
    onTap: ((Float, Float) -> Unit)? = null,
    loaded: Boolean = false,
    emptyHint: String? = null,
    dsos: List<Dso> = emptyList(),
    dsoSource: DsoSource? = null,
    dsoHonesty: DsoHonesty? = null,
    baseCount: Int = 0,
    constellationLines: List<Pair<String, String>> = emptyList(),
    starNames: Map<String, String> = emptyMap(),
    showLines: Boolean = true,
    showLabels: Boolean = true,
    baseNote: String? = null,
    reveal: Float = 1f,
    firstPerson: Boolean = false,
    centerAz: Double = 180.0,
    centerAlt: Double = 18.0,
    fov: Double = 90.0,
) {
    // pointerInput(Unit) 只装一次手势；用最新 lambda 避免闭包里留着旧星表。
    val currentTap = rememberUpdatedState(onTap)
    val textMeasurer = rememberTextMeasurer()
    val tapModifier = Modifier.pointerInput(Unit) {
        detectTapGestures { offset -> currentTap.value?.invoke(offset.x, offset.y) }
    }
    Box(modifier = modifier.then(tapModifier), contentAlignment = Alignment.Center) {
        if (stars.isEmpty() && dsos.isEmpty()) {
            Column(
                verticalArrangement = Arrangement.spacedBy(8.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text(
                    text = emptyHint ?: "还没有加载观测包",
                    style = PicoTheme.typography.bodyLarge,
                )
                if (!loaded && emptyHint == null) {
                    Text(
                        text = "下一步：spatial bundle（spec: spatial-observation-app S4）",
                        style = PicoTheme.typography.bodySmall,
                        color = PicoTheme.colorTokens.LabelTertiaryAlpha,
                    )
                }
            }
            if (loaded) {
                Text(
                    text = "头顶",
                    modifier = Modifier.align(Alignment.TopStart).padding(16.dp),
                    style = PicoTheme.typography.bodySmall,
                    color = PicoTheme.colorTokens.LabelSecondaryAlpha,
                )
                Text(
                    text = countText(stars.size, totalStars, truncated, dsos.size, baseCount),
                    modifier = Modifier.align(Alignment.TopEnd).padding(16.dp),
                    style = PicoTheme.typography.bodySmall,
                    color = PicoTheme.colorTokens.LabelTertiaryAlpha,
                )
            }
        } else {
            Canvas(modifier = Modifier.fillMaxSize()) {
                if (firstPerson) {
                    drawFirstPersonScene(
                        stars, dsos, selected, constellationLines, starNames,
                        showLines, showLabels, centerAz, centerAlt, fov, reveal, textMeasurer,
                    )
                    return@Canvas
                }
                /* 夜幕：三段靛蓝渐变，让窗口本身就是一片夜天而不是灰板 */
                drawRect(
                    brush = Brush.verticalGradient(
                        0f to NightTop, 0.55f to NightMid, 1f to NightLow,
                    ),
                )
                val radius = size.minDimension / 2f - CANVAS_PADDING_PX
                if (radius > 0f) {
                    /* 天顶微光：中心一点冷辉，制造纵深 */
                    drawCircle(
                        brush = Brush.radialGradient(
                            0f to Color(0x14203A66), 1f to Color(0x00000000),
                            center = center, radius = radius,
                        ),
                        radius = radius,
                        center = center,
                    )
                    drawCircle(
                        color = LineGold.copy(alpha = 0.30f),
                        radius = radius,
                        center = center,
                        style = Stroke(width = 1.dp.toPx()),
                    )
                    val crosshair = Color.White.copy(alpha = 0.07f)
                    drawLine(
                        color = crosshair,
                        start = Offset(center.x, center.y - radius),
                        end = Offset(center.x, center.y + radius),
                        strokeWidth = 1.dp.toPx(),
                    )
                    drawLine(
                        color = crosshair,
                        start = Offset(center.x - radius, center.y),
                        end = Offset(center.x + radius, center.y),
                        strokeWidth = 1.dp.toPx(),
                    )
                }
                val dots = SkyRender.plan(stars, size.width.toInt(), size.height.toInt())
                val byName = HashMap<String, StarDot>()
                for (dot in dots) dot.star.name?.let { byName[it] = dot }

                /* 真实星座连线：金色细线，先画线再画星 */
                if (showLines && radius > 0f) {
                    for ((a, b) in constellationLines) {
                        val da = byName[a] ?: continue
                        val db = byName[b] ?: continue
                        drawLine(
                            color = LineGold.copy(alpha = 0.34f),
                            start = Offset(da.x, da.y),
                            end = Offset(db.x, db.y),
                            strokeWidth = 1.dp.toPx(),
                        )
                    }
                }

                /* 星点：外辉光 + 内核，亮度随星等衰减 */
                for (dot in dots) {
                    val m = dot.star.mag ?: 6.0
                    val alpha = ((1.15 - m * 0.13).coerceIn(0.30, 1.0) * reveal).toFloat()
                    drawCircle(
                        color = StarGlow.copy(alpha = 0.16f * alpha * reveal),
                        radius = dot.radiusPx * 3.2f,
                        center = Offset(dot.x, dot.y),
                    )
                    drawCircle(
                        color = StarCore.copy(alpha = alpha),
                        radius = dot.radiusPx,
                        center = Offset(dot.x, dot.y),
                    )
                }

                /* 中文星名：只标亮星，避免满屏字 */
                if (showLabels) {
                    val labelStyle = TextStyle(color = PaperDim, fontSize = 12.sp)
                    for (dot in dots) {
                        val nm = dot.star.name ?: continue
                        val m = dot.star.mag ?: 6.0
                        if (m > 2.6) continue
                        val zh = starNames[nm] ?: continue
                        val layout = textMeasurer.measure(zh, labelStyle)
                        drawText(
                            textLayoutResult = layout,
                            topLeft = Offset(dot.x + dot.radiusPx + 4f, dot.y - layout.size.height / 2f),
                        )
                    }
                }

                val dsoDots = SkyRender.planDsos(
                    dsos, size.width.toInt(), size.height.toInt())
                val symbolStyle = TextStyle(
                    color = DsoCyan.copy(alpha = 0.90f),
                    fontSize = 18.sp,
                )
                for (marker in dsoDots) {
                    val layout = textMeasurer.measure(marker.symbol, symbolStyle)
                    drawText(
                        textLayoutResult = layout,
                        topLeft = Offset(
                            marker.x - layout.size.width / 2f,
                            marker.y - layout.size.height / 2f,
                        ),
                    )
                }
                val picked = selected?.let { star -> dots.firstOrNull { it.star === star } }
                if (picked != null) {
                    drawCircle(
                        color = PickRose.copy(alpha = 0.9f),
                        radius = picked.radiusPx + 6.dp.toPx(),
                        center = Offset(picked.x, picked.y),
                        style = Stroke(width = 1.5.dp.toPx()),
                    )
                }
                /* 方位刻度：北在上，与 SkyProjection 约定一致 */
                if (radius > 0f) {
                    val cardStyle = TextStyle(color = PaperDim, fontSize = 12.sp)
                    val cards = listOf(
                        "北" to Offset(center.x, center.y - radius - 4f),
                        "南" to Offset(center.x, center.y + radius + 4f),
                        "东" to Offset(center.x + radius + 4f, center.y),
                        "西" to Offset(center.x - radius - 4f, center.y),
                    )
                    for ((t, p) in cards) {
                        val layout = textMeasurer.measure(t, cardStyle)
                        drawText(
                            textLayoutResult = layout,
                            topLeft = Offset(
                                p.x - layout.size.width / 2f,
                                p.y - layout.size.height / 2f,
                            ),
                        )
                    }
                }
            }
            Text(
                text = "头顶",
                modifier = Modifier.align(Alignment.TopStart).padding(16.dp),
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelSecondaryAlpha,
            )
            Text(
                text = countText(stars.size, totalStars, truncated, dsos.size, baseCount),
                modifier = Modifier.align(Alignment.TopEnd).padding(16.dp),
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorTokens.LabelTertiaryAlpha,
            )
            Column(
                modifier = Modifier.align(Alignment.BottomStart).padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                if (baseNote != null) {
                    Text(
                        text = baseNote,
                        style = PicoTheme.typography.bodySmall,
                        color = PicoTheme.colorTokens.LabelTertiaryAlpha,
                    )
                }
                if (dsos.isNotEmpty()) {
                    Text(
                        text = "深空来源：${dsoSource?.source ?: "未知"} · " +
                            (dsoSource?.sourceLicense ?: "许可未知"),
                        style = PicoTheme.typography.bodySmall,
                        color = PicoTheme.colorTokens.LabelSecondaryAlpha,
                    )
                    Text(
                        text = dsoHonestyText(dsoHonesty),
                        style = PicoTheme.typography.bodySmall,
                        color = PicoTheme.colorTokens.LabelTertiaryAlpha,
                    )
                }
            }
        }
    }
}
/** 第一人称：站在地平线下抬头看星。地平线横在眼前，星在头顶，地在下。 */
private fun DrawScope.drawFirstPersonScene(
    stars: List<Star>,
    dsos: List<Dso>,
    selected: Star?,
    lines: List<Pair<String, String>>,
    starNames: Map<String, String>,
    showLines: Boolean,
    showLabels: Boolean,
    centerAz: Double,
    centerAlt: Double,
    fov: Double,
    reveal: Float,
    textMeasurer: androidx.compose.ui.text.TextMeasurer,
) {
    val W = size.width; val H = size.height
    fun scr(alt: Double, az: Double): Offset? {
        val p = HorizonProjection.project(alt, az, centerAz, centerAlt, fov) ?: return null
        return Offset(((p.first * 0.5 + 0.5) * W).toFloat(), ((0.5 - p.second * 0.5) * H).toFloat())
    }
    val hor = ArrayList<Offset>()
    var azs = centerAz - 90
    while (azs <= centerAz + 90) {
        scr(0.0, azs)?.let { hor.add(it) }
        azs += 3
    }
    val hy = (hor.firstOrNull()?.y ?: (H * 0.62f)).coerceIn(H * 0.15f, H * 0.9f)
    drawRect(
        brush = Brush.verticalGradient(0f to NightTop, 0.6f to NightMid, 1f to NightLow),
        topLeft = Offset.Zero, size = Size(W, hy),
    )
    drawRect(
        brush = Brush.verticalGradient(0f to Color(0xFF0A0C11), 1f to Color(0xFF161C26)),
        topLeft = Offset(0f, hy), size = Size(W, H - hy),
    )
    if (hor.size > 1) {
        for (i in 0 until hor.size - 1) {
            drawLine(LineGold.copy(alpha = 0.45f), hor[i], hor[i + 1], 1.2.dp.toPx())
        }
    }
    val byName = HashMap<String, Star>()
    for (st in stars) st.name?.let { byName[it] = st }
    if (showLines) {
        for ((a, b) in lines) {
            val sa = byName[a] ?: continue
            val sb = byName[b] ?: continue
            val pa = scr(sa.altDeg ?: continue, sa.azDeg ?: continue) ?: continue
            val pb = scr(sb.altDeg ?: continue, sb.azDeg ?: continue) ?: continue
            drawLine(LineGold.copy(alpha = 0.34f), pa, pb, 1.dp.toPx())
        }
    }
    for (st in stars) {
        val alt = st.altDeg ?: continue
        val az = st.azDeg ?: continue
        if (alt < 0.0) continue
        val p = scr(alt, az) ?: continue
        val m = st.mag ?: 6.0
        val r = (0.9 + (6.5 - m) * 0.5).coerceIn(0.6, 4.2).toFloat()
        val alpha = ((1.15 - m * 0.13).coerceIn(0.30, 1.0) * reveal).toFloat()
        drawCircle(StarGlow.copy(alpha = 0.16f * alpha), r * 3.2f, p)
        drawCircle(StarCore.copy(alpha = alpha), r, p)
        if (showLabels && m <= 2.6) {
            val zh = starNames[st.name] ?: continue
            val layout = textMeasurer.measure(zh, TextStyle(color = PaperDim, fontSize = 12.sp))
            drawText(layout, topLeft = Offset(p.x + r + 4f, p.y - layout.size.height / 2f))
        }
        if (selected === st) {
            drawCircle(PickRose.copy(alpha = 0.9f), r + 6.dp.toPx(), p, style = Stroke(1.5.dp.toPx()))
        }
    }
    for (d in dsos) {
        val p = scr(d.altDeg ?: continue, d.azDeg ?: continue) ?: continue
        val layout = textMeasurer.measure("◇", TextStyle(color = DsoCyan.copy(alpha = 0.9f), fontSize = 16.sp))
        drawText(layout, topLeft = Offset(p.x - layout.size.width / 2f, p.y - layout.size.height / 2f))
    }
    val cardStyle = TextStyle(color = PaperDim, fontSize = 13.sp)
    for ((t, azc) in listOf("北" to 0.0, "东" to 90.0, "南" to 180.0, "西" to 270.0)) {
        val p = scr(0.6, azc) ?: continue
        val layout = textMeasurer.measure(t, cardStyle)
        drawText(layout, topLeft = Offset(p.x - layout.size.width / 2f, p.y + 6f))
    }
}
