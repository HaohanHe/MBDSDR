package com.mbdsdr.spatial.ui

/** SDR 状态行语义色调（由 [SdrStatusTone] 判定）。 */
enum class StatusTone { OK, HONEST }

/**
 * SDR 状态行的色调判定（纯函数，JVM 单测覆盖）。
 *
 * 替代「整句含 失败/无法/中断/未 就变警告色」的子串启发式：
 * 「录制中…（未解调」「未校准」这类说明不是错误，不再被染成警告色；
 * 真正的失败/中断/未连接/未配对/未找到等才走警告色。
 */
object SdrStatusTone {
    private val ERROR_PHRASES = listOf(
        "失败", "无法", "中断", "出错", "错误", "不可用", "拒绝", "超时",
        "连不上", "未连接", "未配对", "未找到", "异常", "停止未完成",
    )
    private val NEUTRAL_PHRASES = listOf("未解调", "未校准")

    fun toneOf(status: String): StatusTone {
        if (status.isBlank()) return StatusTone.OK
        var text = status
        for (p in NEUTRAL_PHRASES) text = text.replace(p, "")
        return if (ERROR_PHRASES.any { text.contains(it) }) StatusTone.HONEST else StatusTone.OK
    }
}
