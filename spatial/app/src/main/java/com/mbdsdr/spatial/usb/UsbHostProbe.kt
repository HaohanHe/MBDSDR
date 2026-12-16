package com.mbdsdr.spatial.usb

import android.content.Context
import android.content.pm.PackageManager
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager

/**
 * 系统层面看到的本地 USB 状态：先看系统是否声明 USB host，再枚举设备。
 *
 * 注意：系统声明了 usb.host 只代表「理论上可以做 host」，不代表 PICO 固件一定把
 * 外设透传给应用；真机开放性由运行时探针与设备枚举结果说话，材料里不得写成已验。
 */
data class LocalUsbSnapshot(
    val hostSupported: Boolean,
    val devices: List<LocalUsbDevice>,
)

/** 诚实文案（纯函数，JVM 单测覆盖；界面与日志共用）。 */
object UsbHostReport {
    const val HEADLINE_NO_HOST =
        "此设备未开放 USB 外设接入（系统未声明 USB host）；既有网关 / 回放路径不受影响"
    const val HEADLINE_NO_DEVICE =
        "系统声明了 USB host，当前未检测到 USB 外设"
    const val HEADLINE_DEVICES_PREFIX = "检测到 USB 外设："

    fun headline(snapshot: LocalUsbSnapshot): String = when {
        !snapshot.hostSupported -> HEADLINE_NO_HOST
        snapshot.devices.isEmpty() -> HEADLINE_NO_DEVICE
        else -> HEADLINE_DEVICES_PREFIX + snapshot.devices.size + " 个"
    }

    fun deviceLine(device: LocalUsbDevice): String {
        val base = "${device.idHex} · ${device.label}"
        return if (device.known) base else "$base · 未在已知目录内"
    }

    /**
     * U0 阶段的能力账：只做了枚举与授权，不假装已经能收数据。
     * 后续批次接入会话层时，同步改这里的说明。
     */
    fun readinessLine(device: LocalUsbDevice): String = when (device.capability) {
        LocalUsbCapability.RTL_SDR -> "SDR 直插：设备已识别；驱动与会话待后续批次接入"
        LocalUsbCapability.GNSS_SERIAL -> "GNSS 直插：串口已识别；授权后可连接（NMEA 只入内存，不落盘）"
        LocalUsbCapability.MASS_STORAGE -> "U 盘：系统文件选择器可见时，也可直接在「选择观测包目录」里选"
        LocalUsbCapability.UNKNOWN -> "未识别设备：不猜测用途"
    }
}

object UsbHostProbe {
    fun hostSupported(context: Context): Boolean =
        context.packageManager.hasSystemFeature(PackageManager.FEATURE_USB_HOST)

    /** 当前挂在系统上的 USB 设备（已按能力类别排序）；无 host 或无权限时如实返回空表。 */
    fun usbDevices(context: Context): List<UsbDevice> {
        if (!hostSupported(context)) return emptyList()
        val manager = context.getSystemService(Context.USB_SERVICE) as? UsbManager
            ?: return emptyList()
        return try {
            manager.deviceList.values.sortedWith(
                compareBy<UsbDevice>(
                    { toLocalDevice(it).capability.ordinal },
                    { it.vendorId },
                    { it.productId },
                    { it.deviceName },
                ),
            )
        } catch (e: SecurityException) {
            emptyList()
        }
    }

    fun snapshot(context: Context): LocalUsbSnapshot = LocalUsbSnapshot(
        hostSupported = hostSupported(context),
        devices = usbDevices(context).map { toLocalDevice(it) },
    )

    fun toLocalDevice(device: UsbDevice): LocalUsbDevice {
        val interfaces = (0 until device.interfaceCount).map {
            device.getInterface(it).interfaceClass
        }
        return UsbDeviceCatalog.classify(
            vendorId = device.vendorId,
            productId = device.productId,
            deviceClass = device.deviceClass,
            interfaceClasses = interfaces,
        ).copy(deviceName = device.deviceName)
    }
}
