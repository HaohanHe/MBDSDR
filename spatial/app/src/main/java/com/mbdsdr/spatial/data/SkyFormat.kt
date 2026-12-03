package com.mbdsdr.spatial.data

/** 通过天空窗门控、可实际绘制与拾取的天体。 */
data class SkyContent(
    val stars: List<Star>,
    val dsos: List<Dso>,
)

/**
 * 天空窗口的空态提示：只说缺了什么，不补坐标、不补时刻。
 *
 * 返回 null 有两种含义：还没加载观测包（UI 显示默认文案），
 * 或已有可见星（无需提示）。
 */
object SkyFormat {
    /** 站址与观测时刻齐备才允许渲染；不把包里的 visible 标记当可信授权。 */
    fun canRenderSky(bundle: SpatialBundle?): Boolean =
        bundle != null && StationFormat.hasKnownSite(bundle) && !bundle.time.utc.isNullOrBlank()

    fun renderableContent(bundle: SpatialBundle?): SkyContent {
        if (bundle == null || !canRenderSky(bundle)) return SkyContent(emptyList(), emptyList())
        return SkyContent(bundle.visibleStars(), bundle.visibleDsos())
    }

    fun emptyHint(bundle: SpatialBundle?): String? {
        if (bundle == null) return null
        if (bundle.sky.stars.isEmpty() && bundle.sky.dso.isEmpty()) {
            return "包里没有星表（导出时可能跳过了星星）"
        }
        if (!StationFormat.hasKnownSite(bundle)) return "不知道你在哪，无法把星放到头顶"
        if (bundle.time.utc.isNullOrBlank()) return "不知道观测时刻，无法把星放到头顶"
        if (bundle.visibleStars().isEmpty() && bundle.visibleDsos().isEmpty()) {
            return if (bundle.sky.dso.isEmpty()) {
                "这次没有可见的星（都在地平线下）"
            } else {
                "这次没有可见的深空天体（都在地平线下）"
            }
        }
        return null
    }
}
