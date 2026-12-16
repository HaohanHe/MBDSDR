package com.mbdsdr.spatial.gnss

import android.content.Context
import android.hardware.usb.UsbDevice
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue

/**
 * 本地 GNSS 直插的进程级状态（跨窗口共享，Compose 快照状态）。
 *
 * 诚实边界：
 * - fix 只活在进程内存里：不写盘、不进观测包、不进任何 tracked 默认值；
 * - [useLocalFix] 由用户显式打开才参与站址解析，不静默覆盖包内 site / 网关权威站址；
 * - 没有有效 fix 时 [fix] 的 source 是 "none"、坐标为 null——不拿示例站冒充定位。
 */
object LocalGnssHub {
    var status by mutableStateOf("未连接")
        private set
    var fix by mutableStateOf(GnssFixSnapshot.NONE)
        private set
    var useLocalFix by mutableStateOf(false)
    var deviceIdHex by mutableStateOf<String?>(null)
        private set

    private var session: UsbGnssSession? = null

    val connected: Boolean get() = session != null

    fun connect(context: Context, device: UsbDevice, idHex: String): Boolean {
        disconnect()
        val s = UsbGnssSession(
            context = context.applicationContext,
            onUpdate = { snapshot, text ->
                fix = snapshot
                status = text
                // fix 失效时不用关用户的开关：站址解析的生效条件是
                // useLocalFix && fix.hasFix，失效会自动回落到既有站址来源，
                // fix 恢复后再按用户原意生效。
            },
        )
        status = "正在打开串口…"
        val started = s.start(device)
        if (!started) {
            session = null
            return false
        }
        session = s
        deviceIdHex = idHex
        return true
    }

    fun disconnect() {
        session?.stop()
        session = null
        deviceIdHex = null
        fix = GnssFixSnapshot.NONE
        useLocalFix = false
        status = "未连接"
    }
}
