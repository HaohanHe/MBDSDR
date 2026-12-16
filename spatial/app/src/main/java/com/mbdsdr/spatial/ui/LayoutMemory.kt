package com.mbdsdr.spatial.ui

import android.content.Context
import android.content.SharedPreferences
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue

/** 用户布局偏好：每扇伴随窗相对锚点的方位（只存覆盖项，缺省 = [WindowLayout] 默认）。 */
data class LayoutPrefs(val sides: Map<String, LayoutSide> = emptyMap())

/**
 * 布局偏好的纯编解码：`id=LEFT;id2=BELOW`（按 id 排序）。
 * 未知 id、未知方位、畸形片段一律忽略，不引入第二套布局事实源。
 */
object LayoutMemoryCodec {
    private val knownIds: Set<String> get() = WindowLayout.companions.map { it.id }.toSet()

    fun encode(sides: Map<String, LayoutSide>): String {
        val known = knownIds
        return sides.entries
            .filter { it.key in known }
            .sortedBy { it.key }
            .joinToString(";") { "${it.key}=${it.value.name}" }
    }

    fun decode(raw: String?): LayoutPrefs {
        if (raw.isNullOrBlank()) return LayoutPrefs()
        val known = knownIds
        val out = LinkedHashMap<String, LayoutSide>()
        for (part in raw.split(';')) {
            val eq = part.indexOf('=')
            if (eq <= 0) continue
            val id = part.substring(0, eq).trim()
            val name = part.substring(eq + 1).trim()
            val side = LayoutSide.entries.firstOrNull { it.name == name } ?: continue
            if (id in known) out[id] = side
        }
        return LayoutPrefs(out)
    }
}

/**
 * 共享空间多窗口的布局记忆（U4）：把用户为伴随窗选的方位偏好落到私有 prefs，
 * 重启恢复；未设置时完全沿用 [WindowLayout] 的冻结默认值（演示路径不变）。
 *
 * 诚实边界：SpatialNavigator 没有「设置窗口坐标」的 API，6.2.8 上 Stage 相对
 * placement 实测不生效——这里记的是用户意图，真实落位以系统为准，真机未验证。
 * 不做跨应用数据共享。
 */
object LayoutMemory {
    private const val PREFS = "window-layout"
    private const val KEY = "sides"
    private val cycleOrder = listOf(LayoutSide.RIGHT, LayoutSide.BELOW, LayoutSide.LEFT)

    var sides by mutableStateOf<Map<String, LayoutSide>>(emptyMap())
        private set
    private var prefs: SharedPreferences? = null

    /** Application.onCreate 调一次；重复调用无副作用。 */
    fun init(context: Context) {
        if (prefs != null) return
        val p = context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        prefs = p
        sides = LayoutMemoryCodec.decode(p.getString(KEY, null)).sides
    }

    fun sideFor(id: String): LayoutSide? = sides[id]

    fun effectiveSide(id: String): LayoutSide? =
        sides[id] ?: WindowLayout.companion(id)?.side

    fun sideLabel(id: String): String = when (effectiveSide(id)) {
        LayoutSide.LEFT -> "左"
        LayoutSide.RIGHT -> "右"
        LayoutSide.BELOW -> "下"
        null -> "—"
    }

    fun cycleSide(id: String) {
        val spec = WindowLayout.companion(id) ?: return
        val current = sides[id] ?: spec.side
        val idx = cycleOrder.indexOf(current)
        val next = if (idx < 0) cycleOrder[0] else cycleOrder[(idx + 1) % cycleOrder.size]
        sides = sides + (id to next)
        persist()
    }

    fun resetToDefaults() {
        sides = emptyMap()
        persist()
    }

    private fun persist() {
        prefs?.edit()?.putString(KEY, LayoutMemoryCodec.encode(sides))?.apply()
    }

    /** 测试复位（不落盘）。 */
    internal fun resetForTests(snapshot: Map<String, LayoutSide> = emptyMap()) {
        sides = snapshot
        prefs = null
    }
}
