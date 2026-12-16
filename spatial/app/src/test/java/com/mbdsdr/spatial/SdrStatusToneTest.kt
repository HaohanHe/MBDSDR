package com.mbdsdr.spatial

import com.mbdsdr.spatial.ui.SdrStatusTone
import com.mbdsdr.spatial.ui.StatusTone
import org.junit.Assert.assertEquals
import org.junit.Test

class SdrStatusToneTest {
    @Test
    fun undemodulatedRecordingIsNotAWarning() {
        assertEquals(
            StatusTone.OK,
            SdrStatusTone.toneOf("录制中：iq-20261216.wav · IQ8 原始基带（未解调）"),
        )
        assertEquals(StatusTone.OK, SdrStatusTone.toneOf("回放中：a.wav · 仅频谱，不解调"))
        assertEquals(StatusTone.OK, SdrStatusTone.toneOf("未校准读数 12 dB"))
    }

    @Test
    fun neutralAndBusyStatusesStayNormal() {
        assertEquals(StatusTone.OK, SdrStatusTone.toneOf("申请授权并连接 rtl_tcp…"))
        assertEquals(StatusTone.OK, SdrStatusTone.toneOf("正在连接并等待首帧…"))
        assertEquals(StatusTone.OK, SdrStatusTone.toneOf("已停止：连接已关闭，授权已释放"))
        assertEquals(StatusTone.OK, SdrStatusTone.toneOf(""))
    }

    @Test
    fun realFailuresStillGetHonestTone() {
        assertEquals(StatusTone.HONEST, SdrStatusTone.toneOf("录制收尾失败：磁盘已满"))
        assertEquals(StatusTone.HONEST, SdrStatusTone.toneOf("接收中断：连接被重置"))
        assertEquals(StatusTone.HONEST, SdrStatusTone.toneOf("启动失败：授权被拒绝"))
        assertEquals(StatusTone.HONEST, SdrStatusTone.toneOf("未连接：先在网关面板配对；点「开始接收」会申请 SDR 授权"))
        assertEquals(StatusTone.HONEST, SdrStatusTone.toneOf("离线：未找到 SSTV VIS（处理了 12.0 s）"))
        assertEquals(StatusTone.HONEST, SdrStatusTone.toneOf("停止未完成：授权释放失败"))
    }
}
