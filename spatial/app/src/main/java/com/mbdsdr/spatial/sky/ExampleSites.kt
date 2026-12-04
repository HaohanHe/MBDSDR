package com.mbdsdr.spatial.sky

/**
 * PICO 内置站址选择器只使用中性示例坐标。
 *
 * 公开仓库不得携带真实城市/个人位置默认值；真实站址只来自用户加载的 bundle
 * 或已配对权威端。保留多个示例是为了覆盖北/南纬与东/西经的几何分支。
 */
object ExampleSites {
    val all: List<Triple<Double, Double, String>> = listOf(
        Triple(0.0, 0.0, "示例站点 0,0"),
        Triple(10.0, 20.0, "示例站点 A"),
        Triple(-10.0, -20.0, "示例站点 B"),
        Triple(20.0, 40.0, "示例站点 C"),
    )
}
