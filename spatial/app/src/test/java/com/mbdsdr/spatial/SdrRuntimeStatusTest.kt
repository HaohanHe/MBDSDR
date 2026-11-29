package com.mbdsdr.spatial

import com.mbdsdr.spatial.sdr.SdrRuntimeFormat
import com.mbdsdr.spatial.sdr.SdrRuntimeStatus
import org.junit.Assert.assertEquals
import org.junit.Test

/** HUD 的 SDR 摘要：只按实际状态拼一行，不推断信号质量。 */
class SdrRuntimeStatusTest {

    private fun status(
        recording: Boolean = false,
        listening: Boolean = false,
        demod: String = "NFM",
        doppler: Boolean = false,
    ) = SdrRuntimeStatus(
        centerHz = 145_800_000L,
        recording = recording,
        listening = listening,
        demodMode = demod,
        dopplerFollow = doppler,
    )

    @Test
    fun noSessionSaysNotConnected() {
        assertEquals("未连接（在「工作台」开始接收）", SdrRuntimeFormat.line(null))
    }

    @Test
    fun buildsLineInStableOrder() {
        assertEquals("145.800 MHz · 接收中", SdrRuntimeFormat.line(status()))
        assertEquals("145.800 MHz · 接收中 · 收听 AM",
            SdrRuntimeFormat.line(status(listening = true, demod = "AM")))
        assertEquals("145.800 MHz · 接收中 · 录制中",
            SdrRuntimeFormat.line(status(recording = true)))
        assertEquals(
            "145.800 MHz · 接收中 · 收听 NFM · 录制中 · 多普勒跟随",
            SdrRuntimeFormat.line(
                status(recording = true, listening = true, doppler = true),
            ),
        )
    }
}
