package com.mbdsdr.spatial.ui

/**
 * SDR 面板里「这个入口能不能点」的判据。
 *
 * 紧凑模式与完整面板共用同一份判断：同一个动作不能在一个布局里禁用、
 * 在另一个布局里亮着点下去才回一句「先开始接收」——那是假入口。
 */
object SdrEntryGates {

    /**
     * 「收听」按钮的阻挡原因：`null` 表示可点。
     *
     * `startListening` 在没有会话时只会写一句「先开始接收，再点收听」，
     * 所以没有会话就必须先禁用；正在停止时也等它停完再点，免得刚释放的
     * 会话和新建的音频链撞在一起。
     */
    fun listenBlockReason(
        listening: Boolean,
        hasSession: Boolean,
        stopping: Boolean,
    ): String? = when {
        listening -> null
        !hasSession -> "先开始接收"
        stopping -> "正在停止…"
        else -> null
    }
}
