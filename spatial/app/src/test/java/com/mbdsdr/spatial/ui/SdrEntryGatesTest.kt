package com.mbdsdr.spatial.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** 「收听」入口的门：没有会话/正在停止时禁用并写明缺什么，不留假入口。 */
class SdrEntryGatesTest {

    @Test
    fun noSessionBlocksListenWithReason() {
        // 没有会话时 `startListening` 只会写一句「先开始接收」，所以必须禁用。
        assertEquals(
            "先开始接收",
            SdrEntryGates.listenBlockReason(
                listening = false, hasSession = false, stopping = false,
            ),
        )
    }

    @Test
    fun stoppingBlocksListenEvenWithSession() {
        // 正在停止时等它停完，避免刚释放的会话与新建音频链撞车。
        assertEquals(
            "正在停止…",
            SdrEntryGates.listenBlockReason(
                listening = false, hasSession = true, stopping = true,
            ),
        )
    }

    @Test
    fun activeSessionAllowsListen() {
        assertNull(
            SdrEntryGates.listenBlockReason(
                listening = false, hasSession = true, stopping = false,
            ),
        )
    }

    @Test
    fun listeningStaysActionableToStop() {
        // 收听中即使会话已空也要能点（点的是「停止收听」），不能反过来锁死。
        assertNull(
            SdrEntryGates.listenBlockReason(
                listening = true, hasSession = false, stopping = false,
            ),
        )
        assertNull(
            SdrEntryGates.listenBlockReason(
                listening = true, hasSession = true, stopping = true,
            ),
        )
    }
}
