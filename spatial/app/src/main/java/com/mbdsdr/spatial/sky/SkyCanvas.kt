package com.mbdsdr.spatial.sky

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PointMode
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.input.pointer.changedToUpIgnoreConsumed
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.positionChange
import androidx.compose.ui.input.pointer.positionChanged
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.mbdsdr.spatial.data.Dso
import com.mbdsdr.spatial.data.DsoHonesty
import com.mbdsdr.spatial.data.DsoSource
import com.mbdsdr.spatial.data.Star
import com.mbdsdr.spatial.ui.UiTokens
import com.mbdsdr.spatial.ui.UiType
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text

private const val CANVAS_PADDING_PX = 24f

/* 夜色 palette：取自真实夜天球——靛蓝主导、金色连线、玫瑰选中、青蓝深空符号。 */
private val NightTop = Color(0xFF04060F)
private val NightMid = Color(0xFF0A1024)
private val NightLow = Color(0xFF141E3C)
private val StarCore = Color(0xFFEAF2FF)
private val StarGlow = Color(0xFF9FC4FF)
private val LineGold = UiTokens.Honest
private val PickRose = UiTokens.Selected
private val DsoCyan = UiTokens.Status
private val PaperDim = UiTokens.TextSecondary

// 画布样式是常量：不再每帧 new 一个 TextStyle。
private val LabelStyle = UiType.Body.copy(color = PaperDim)
private val SymbolStyle = TextStyle(color = DsoCyan.copy(alpha = 0.90f), fontSize = 18.sp)
private val CardStyle = UiType.Value.copy(color = PaperDim)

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
    onPan: ((Float, Float) -> Unit)? = null,
    gestureAllowed: (Float, Float) -> Boolean = { _, _ -> true },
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
    // 一个手势识别器同时处理点击与拖拽：先等 touch slop，超过才平移；
    // 未超过则抬起时算点击。坞/信息卡/指向镜由调用方通过 gestureAllowed 排除。
    val currentTap = rememberUpdatedState(onTap)
    val currentPan = rememberUpdatedState(onPan)
    val currentAllowed = rememberUpdatedState(gestureAllowed)
    val textMeasurer = rememberTextMeasurer()
    // 标签布局/样式只算一次：绘制时不再逐星 measure + new TextStyle。
    val labelLayouts = remember(starNames, textMeasurer) {
        starNames.mapValues { (_, zh) -> textMeasurer.measure(zh, LabelStyle) }
    }
    val symbolLayouts = remember(textMeasurer) {
        DsoSymbol.entries.associate { it.symbol to textMeasurer.measure(it.symbol, SymbolStyle) }
    }
    val cardinalLayouts = remember(textMeasurer) {
        listOf("北", "南", "东", "西").associateWith { textMeasurer.measure(it, CardStyle) }
    }
    var canvasSize by remember { mutableStateOf(IntSize.Zero) }
    // 投影结果按「星表 / 视场 / 画布尺寸」缓存；分钟桶不变就不重算。
    val frame = remember(
        stars, dsos, selected, showLines, showLabels, firstPerson,
        centerAz, centerAlt, fov, canvasSize, constellationLines, starNames,
    ) {
        if (firstPerson) {
            buildFirstPersonFrame(
                stars = stars,
                dsos = dsos,
                selected = selected,
                lines = constellationLines,
                starNames = starNames,
                showLines = showLines,
                showLabels = showLabels,
                centerAz = centerAz,
                centerAlt = centerAlt,
                fov = fov,
                widthPx = canvasSize.width,
                heightPx = canvasSize.height,
                labelLayouts = labelLayouts,
                symbolLayouts = symbolLayouts,
                cardinalLayouts = cardinalLayouts,
            )
        } else {
            emptyFirstPersonFrame()
        }
    }
    // 等距投影（非第一人称）也按星表/尺寸缓存，避免每帧重算 5k 颗。
    val equatorial = remember(stars, dsos, canvasSize, firstPerson) {
        if (!firstPerson) {
            SkyRender.plan(stars, canvasSize.width, canvasSize.height) to
                SkyRender.planDsos(dsos, canvasSize.width, canvasSize.height)
        } else {
            emptyList<StarDot>() to emptyList<DsoDot>()
        }
    }
    val gestureModifier = Modifier.pointerInput(Unit) {
        awaitEachGesture {
            val down = awaitFirstDown(requireUnconsumed = false)
            if (!currentAllowed.value(down.position.x, down.position.y)) {
                return@awaitEachGesture
            }
            var total = Offset.Zero
            var dragging = false
            while (true) {
                val event = awaitPointerEvent()
                val change = event.changes.firstOrNull { it.id == down.id } ?: break
                if (change.changedToUpIgnoreConsumed()) {
                    if (!dragging) {
                        currentTap.value?.invoke(change.position.x, change.position.y)
                    }
                    break
                }
                if (!change.positionChanged()) continue
                total += change.positionChange()
                if (!dragging && total.getDistance() > viewConfiguration.touchSlop) {
                    dragging = true
                }
                if (dragging) {
                    change.consume()
                    currentPan.value?.invoke(
                        change.positionChange().x,
                        change.positionChange().y,
                    )
                }
            }
        }
    }
    Box(modifier = modifier.then(gestureModifier), contentAlignment = Alignment.Center) {
        if (stars.isEmpty() && dsos.isEmpty()) {
            Column(
                verticalArrangement = Arrangement.spacedBy(8.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text(
                    text = emptyHint ?: "还没有加载观测包",
                    style = PicoTheme.typography.bodyLarge,
                    color = UiTokens.TextPrimary,
                )
                if (!loaded && emptyHint == null) {
                    Text(
                        text = "内置回放档案载入后会自动出现；也可以点下方「选择观测包目录」载入自己的观测包。",
                        style = PicoTheme.typography.bodySmall,
                        color = UiTokens.TextSecondary,
                    )
                }
            }
            if (loaded) {
                Text(
                    text = "头顶",
                    modifier = Modifier.align(Alignment.TopStart).padding(16.dp),
                    style = PicoTheme.typography.bodySmall,
                    color = UiTokens.TextSecondary,
                )
                Text(
                    text = countText(stars.size, totalStars, truncated, dsos.size, baseCount),
                    modifier = Modifier.align(Alignment.TopEnd).padding(16.dp),
                    style = PicoTheme.typography.bodySmall,
                    color = UiTokens.TextTertiary,
                )
            }
        } else {
            Canvas(modifier = Modifier.fillMaxSize().onSizeChanged { canvasSize = it }) {
                if (firstPerson) {
                    drawFirstPersonFrame(frame, reveal)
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
                val dots = equatorial.first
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
                    // 全天图也按亮度避让：亮星先放，暗星名撞上就跳过。
                    val candidates = dots.mapNotNull { dot ->
                        val nm = dot.star.name ?: return@mapNotNull null
                        val m = dot.star.mag ?: 6.0
                        if (m > 2.6) return@mapNotNull null
                        val zh = starNames[nm] ?: return@mapNotNull null
                        val layout = labelLayouts[zh] ?: return@mapNotNull null
                        Triple(
                            layout,
                            Offset(dot.x + dot.radiusPx + 4f, dot.y - layout.size.height / 2f),
                            m,
                        )
                    }.sortedBy { it.third }
                    val boxes = ArrayList<Rect>(candidates.size)
                    for ((layout, anchor, _) in candidates) {
                        val w = layout.size.width.toFloat()
                        val h = layout.size.height.toFloat()
                        val x = anchor.x.coerceIn(0f, (size.width - w).coerceAtLeast(0f))
                        val y = anchor.y.coerceIn(0f, (size.height - h).coerceAtLeast(0f))
                        val box = Rect(x - 2f, y - 2f, x + w + 2f, y + h + 2f)
                        if (boxes.any { it.overlaps(box) }) continue
                        boxes.add(box)
                        drawText(textLayoutResult = layout, topLeft = Offset(x, y))
                    }
                }

                for (marker in equatorial.second) {
                    val layout = symbolLayouts[marker.symbol] ?: continue
                    drawText(
                        textLayoutResult = layout,
                        topLeft = Offset(
                            marker.x - layout.size.width / 2f,
                            marker.y - layout.size.height / 2f,
                        ),
                    )
                }
                val picked = selected?.let { star -> dots.firstOrNull { sameStar(it.star, star) } }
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
                    val cards = listOf(
                        "北" to Offset(center.x, center.y - radius - 4f),
                        "南" to Offset(center.x, center.y + radius + 4f),
                        "东" to Offset(center.x + radius + 4f, center.y),
                        "西" to Offset(center.x - radius - 4f, center.y),
                    )
                    for ((t, p) in cards) {
                        val layout = cardinalLayouts[t] ?: continue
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
                        color = UiTokens.TextSecondary,
                    )
                }
                if (dsos.isNotEmpty()) {
                    Text(
                        text = "深空来源：${dsoSource?.source ?: "未知"} · " +
                            (dsoSource?.sourceLicense ?: "许可未知"),
                        style = PicoTheme.typography.bodySmall,
                        color = UiTokens.TextSecondary,
                    )
                    Text(
                        text = dsoHonestyText(dsoHonesty),
                        style = PicoTheme.typography.bodySmall,
                        color = UiTokens.TextTertiary,
                    )
                }
            }
        }
    }
}
private data class BrightDot(
    val x: Float,
    val y: Float,
    val radiusPx: Float,
    val alpha: Float,
)

private class LabelCandidate(
    val layout: TextLayoutResult,
    val anchor: Offset,
    /** 星等，越小越亮；避让时先放亮星。 */
    val priority: Double,
)

/**
 * 按亮度顺序贪心放标签：每个标签取一个矩形，和已放下的标签相交就跳过。
 * 宁可少一个暗星名，也不让两行字压在一起。
 */
private fun placeLabels(
    candidates: List<LabelCandidate>,
    widthPx: Float,
    heightPx: Float,
): List<Pair<TextLayoutResult, Offset>> {
    if (candidates.isEmpty() || widthPx <= 0f || heightPx <= 0f) return emptyList()
    val placed = ArrayList<Pair<TextLayoutResult, Offset>>(candidates.size)
    val boxes = ArrayList<Rect>(candidates.size)
    for (candidate in candidates.sortedBy { it.priority }) {
        val layout = candidate.layout
        val w = layout.size.width.toFloat()
        val h = layout.size.height.toFloat()
        if (w <= 0f || h <= 0f) continue
        val x = candidate.anchor.x.coerceIn(0f, (widthPx - w).coerceAtLeast(0f))
        val y = candidate.anchor.y.coerceIn(0f, (heightPx - h).coerceAtLeast(0f))
        val box = Rect(x - 2f, y - 2f, x + w + 2f, y + h + 2f)
        if (boxes.any { it.overlaps(box) }) continue
        boxes.add(box)
        placed.add(layout to Offset(x, y))
    }
    return placed
}

/**
 * 一帧第一人称投影结果。全部在组合层按「星表/视场/尺寸」缓存，
 * DrawScope 只负责画，不再逐帧投影、建 TextStyle 或 measure 文本。
 */
private class FirstPersonFrame(
    val starPoints: List<Offset>,
    val bright: List<BrightDot>,
    val labels: List<Pair<TextLayoutResult, Offset>>,
    val dsoSymbols: List<Pair<TextLayoutResult, Offset>>,
    val linePath: Path?,
    val selected: Pair<Offset, Float>?,
    val horizonPath: Path?,
    val horizonY: Float,
    val cards: List<Pair<TextLayoutResult, Offset>>,
)

private fun emptyFirstPersonFrame(): FirstPersonFrame = FirstPersonFrame(
    starPoints = emptyList(),
    bright = emptyList(),
    labels = emptyList(),
    dsoSymbols = emptyList(),
    linePath = null,
    selected = null,
    horizonPath = null,
    horizonY = 0f,
    cards = emptyList(),
)

private fun buildFirstPersonFrame(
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
    widthPx: Int,
    heightPx: Int,
    labelLayouts: Map<String, TextLayoutResult>,
    symbolLayouts: Map<String, TextLayoutResult>,
    cardinalLayouts: Map<String, TextLayoutResult>,
): FirstPersonFrame {
    if (widthPx <= 0 || heightPx <= 0) return emptyFirstPersonFrame()
    val W = widthPx.toFloat()
    val H = heightPx.toFloat()
    fun scr(alt: Double, az: Double): Offset? {
        val p = HorizonProjection.project(alt, az, centerAz, centerAlt, fov) ?: return null
        return Offset(((p.first * 0.5 + 0.5) * W).toFloat(), ((0.5 - p.second * 0.5) * H).toFloat())
    }

    val horizonPath = Path()
    var horizonStarted = false
    var firstHorizonY: Float? = null
    var azs = centerAz - 90
    while (azs <= centerAz + 90) {
        val p = scr(0.0, azs)
        if (p != null) {
            if (!horizonStarted) {
                horizonPath.moveTo(p.x, p.y)
                horizonStarted = true
                firstHorizonY = p.y
            } else {
                horizonPath.lineTo(p.x, p.y)
            }
        }
        azs += 3
    }
    val horizonY = (firstHorizonY ?: (H * 0.62f)).coerceIn(H * 0.15f, H * 0.9f)

    val starPoints = ArrayList<Offset>(stars.size)

    val bright = ArrayList<BrightDot>(64)
    val labels = ArrayList<LabelCandidate>(64)
    val byName = HashMap<String, Offset>(stars.size)
    var selectedRing: Pair<Offset, Float>? = null
    for (st in stars) {
        val alt = st.altDeg ?: continue
        val az = st.azDeg ?: continue
        if (!alt.isFinite() || !az.isFinite() || alt < 0.0) continue
        val p = scr(alt, az) ?: continue
        starPoints.add(p)
        st.name?.let { byName[it] = p }
        val m = st.mag ?: 6.0
        val r = (0.9 + (6.5 - m) * 0.5).coerceIn(0.6, 4.2).toFloat()
        val alpha = (1.15 - m * 0.13).coerceIn(0.30, 1.0).toFloat()
        if (m <= 2.6) {
            bright.add(BrightDot(p.x, p.y, r, alpha))
            if (showLabels) {
                val nm = st.name
                val zh = nm?.let { starNames[it] }
                val layout = zh?.let { labelLayouts[it] }
                if (layout != null) {
                    labels.add(
                        LabelCandidate(
                            layout = layout,
                            anchor = Offset(p.x + r + 4f, p.y - layout.size.height / 2f),
                            priority = m,
                        ),
                    )
                }
            }
        }
        if (selected != null && sameStar(selected, st)) {
            selectedRing = p to r
        }
    }
    val linePath = if (showLines && lines.isNotEmpty()) {
        val path = Path()
        for ((a, b) in lines) {
            val pa = byName[a] ?: continue
            val pb = byName[b] ?: continue
            path.moveTo(pa.x, pa.y)
            path.lineTo(pb.x, pb.y)
        }
        path
    } else {
        null
    }

    val dsoSymbols = ArrayList<Pair<TextLayoutResult, Offset>>(dsos.size)
    val symbol = symbolLayouts["◇"]
    if (symbol != null) {
        for (d in dsos) {
            val p = scr(d.altDeg ?: continue, d.azDeg ?: continue) ?: continue
            dsoSymbols.add(symbol to Offset(p.x - symbol.size.width / 2f, p.y - symbol.size.height / 2f))
        }
    }

    val cards = ArrayList<Pair<TextLayoutResult, Offset>>(4)
    for ((t, azc) in listOf("北" to 0.0, "东" to 90.0, "南" to 180.0, "西" to 270.0)) {
        val p = scr(0.6, azc) ?: continue
        val layout = cardinalLayouts[t] ?: continue
        cards.add(layout to Offset(p.x - layout.size.width / 2f, p.y + 6f))
    }

    return FirstPersonFrame(
        starPoints = starPoints,
        bright = bright,
        labels = placeLabels(labels, W, H),
        dsoSymbols = dsoSymbols,
        linePath = linePath,
        selected = selectedRing,
        horizonPath = if (horizonStarted) horizonPath else null,
        horizonY = horizonY,
        cards = cards,
    )
}

/** 第一人称：站在地平线下抬头看星。只做绘制，不在这里分配投影/文本对象。 */
private fun DrawScope.drawFirstPersonFrame(frame: FirstPersonFrame, reveal: Float) {
    val W = size.width
    val H = size.height
    if (W <= 0f || H <= 0f) return
    val hy = frame.horizonY
    drawRect(
        brush = Brush.verticalGradient(0f to NightTop, 0.6f to NightMid, 1f to NightLow),
        topLeft = Offset.Zero, size = Size(W, hy),
    )
    drawRect(
        brush = Brush.verticalGradient(0f to Color(0xFF0A0C11), 1f to Color(0xFF161C26)),
        topLeft = Offset(0f, hy), size = Size(W, H - hy),
    )
    frame.horizonPath?.let {
        drawPath(it, LineGold.copy(alpha = 0.45f), style = Stroke(1.2.dp.toPx()))
    }
    // 地平雾：沿地平线压一条冷色渐隐带，柔化「天上星海 / 脚下黑地」的硬切边。
    if (hy > 0f && hy < H) {
        val band = (H * 0.18f).coerceAtMost(H)
        drawRect(
            brush = Brush.verticalGradient(
                0f to Color(0x00324A72),
                0.5f to Color(0x3A324A72),
                1f to Color(0x00324A72),
            ),
            topLeft = Offset(0f, (hy - band / 2f).coerceIn(0f, H - band)),
            size = Size(W, band),
        )
    }
    frame.linePath?.let {
        drawPath(it, LineGold.copy(alpha = 0.34f), style = Stroke(1.dp.toPx()))
    }
    if (frame.starPoints.isNotEmpty()) {
        // 可见星点一次 drawPoints：辉光一层、内核一层，不再逐星 drawCircle ×2。
        drawPoints(
            points = frame.starPoints,
            pointMode = PointMode.Points,
            color = StarGlow.copy(alpha = 0.16f * reveal),
            strokeWidth = 4.6.dp.toPx(),
            cap = StrokeCap.Round,
        )
        drawPoints(
            points = frame.starPoints,
            pointMode = PointMode.Points,
            color = StarCore.copy(alpha = 0.90f * reveal),
            strokeWidth = 1.6.dp.toPx(),
            cap = StrokeCap.Round,
        )
    }
    for (b in frame.bright) {
        drawCircle(
            color = StarCore.copy(alpha = b.alpha * reveal),
            radius = b.radiusPx,
            center = Offset(b.x, b.y),
        )
    }
    for ((layout, topLeft) in frame.labels) {
        drawText(layout, topLeft = topLeft)
    }
    for ((layout, topLeft) in frame.dsoSymbols) {
        drawText(layout, topLeft = topLeft)
    }
    frame.selected?.let { (p, r) ->
        drawCircle(
            color = PickRose.copy(alpha = 0.9f),
            radius = r + 6.dp.toPx(),
            center = p,
            style = Stroke(1.5.dp.toPx()),
        )
    }
    for ((layout, topLeft) in frame.cards) {
        drawText(layout, topLeft = topLeft)
    }
}
