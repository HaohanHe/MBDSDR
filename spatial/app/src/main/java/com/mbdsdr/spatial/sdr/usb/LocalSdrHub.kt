package com.mbdsdr.spatial.sdr.usb

import android.content.Context
import android.content.pm.PackageManager
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.mbdsdr.spatial.usb.UsbHostProbe

/**
 * 本地 SDR 直插的进程级状态（U2）：记住「当前已授权、可用的 RTL2832U 设备」。
 *
 * 由「本地设备」卡在刷新/授权成功时调用 [refresh]；SdrPanel 读 [device] 决定
 * 「本地 USB」源是否可用（没授权设备就不出现该选项，能力协商而非向导）。
 * 不持有会话、不落盘。
 */
object LocalSdrHub {
    var device by mutableStateOf<UsbDevice?>(null)
        private set
    var deviceIdHex by mutableStateOf<String?>(null)
        private set

    fun refresh(context: Context) {
        val app = context.applicationContext
        val found = if (app.packageManager.hasSystemFeature(PackageManager.FEATURE_USB_HOST)) {
            val manager = app.getSystemService(Context.USB_SERVICE) as? UsbManager
            if (manager == null) {
                null
            } else {
                try {
                    manager.deviceList.values.firstOrNull { d ->
                        manager.hasPermission(d) &&
                            UsbHostProbe.toLocalDevice(d).capability ==
                            com.mbdsdr.spatial.usb.LocalUsbCapability.RTL_SDR
                    }
                } catch (e: SecurityException) {
                    null
                }
            }
        } else {
            null
        }
        if (found?.deviceName != device?.deviceName) {
            device = found
            deviceIdHex = found?.let { "%04X:%04X".format(it.vendorId, it.productId) }
        }
    }
}
