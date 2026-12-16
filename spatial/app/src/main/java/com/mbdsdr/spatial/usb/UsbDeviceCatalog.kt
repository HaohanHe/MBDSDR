package com.mbdsdr.spatial.usb

/**
 * 本地 USB 外设目录：已知 VID:PID → 能力类别。
 *
 * 纯 Kotlin（不依赖 android.hardware.usb），JVM 单测可直接覆盖。
 * 这里只做「识别与描述」：设备是否真的可用，由各会话层在拿到 UsbManager 授权后
 * 探测并诚实报告；目录不替会话层承诺「插上就能收」。
 */
enum class LocalUsbCapability(val zhLabel: String) {
    RTL_SDR("SDR 接收（RTL2832U）"),
    GNSS_SERIAL("GNSS 串口（NMEA）"),
    MASS_STORAGE("U 盘（观测包导入）"),
    UNKNOWN("未识别的 USB 设备"),
}

/** 目录条目：VID/PID 为 USB-IF 分配的整数标识，不做字符串模糊匹配。 */
data class KnownUsbDevice(
    val vendorId: Int,
    val productId: Int,
    val label: String,
    val capability: LocalUsbCapability,
)

/**
 * 一次枚举得到的外设描述。
 *
 * [known] 为 true 表示「目录命中或按设备类识别出了明确能力」；
 * 为 false 表示「不认识的设备，不猜测用途」。
 */
data class LocalUsbDevice(
    val vendorId: Int,
    val productId: Int,
    val deviceClass: Int,
    val interfaceClasses: List<Int>,
    val deviceName: String = "",
    val label: String,
    val capability: LocalUsbCapability,
    val known: Boolean,
) {
    /** 界面与日志统一的短标识（十六进制 VID:PID）。 */
    val idHex: String get() = "%04X:%04X".format(vendorId, productId)
}

object UsbDeviceCatalog {
    /** USB-IF 设备/接口类码。 */
    const val CLASS_CDC_COMMUNICATION = 0x02
    const val CLASS_MASS_STORAGE = 0x08
    const val CLASS_CDC_DATA = 0x0A

    val known: List<KnownUsbDevice> = listOf(
        KnownUsbDevice(0x0BDA, 0x2838, "RTL2832U（RTL-SDR）", LocalUsbCapability.RTL_SDR),
        KnownUsbDevice(0x0BDA, 0x2832, "RTL2832U（RTL-SDR，通用）", LocalUsbCapability.RTL_SDR),
        KnownUsbDevice(0x1A86, 0x7523, "CH340 USB 串口", LocalUsbCapability.GNSS_SERIAL),
        KnownUsbDevice(0x1A86, 0x5523, "CH341 USB 串口", LocalUsbCapability.GNSS_SERIAL),
        KnownUsbDevice(0x10C4, 0xEA60, "CP2102/CP210x USB 串口", LocalUsbCapability.GNSS_SERIAL),
        KnownUsbDevice(0x0403, 0x6001, "FT232R USB 串口", LocalUsbCapability.GNSS_SERIAL),
        KnownUsbDevice(0x0403, 0x6015, "FT231X USB 串口", LocalUsbCapability.GNSS_SERIAL),
        KnownUsbDevice(0x067B, 0x2303, "PL2303 USB 串口", LocalUsbCapability.GNSS_SERIAL),
    )

    fun classify(
        vendorId: Int,
        productId: Int,
        deviceClass: Int = 0,
        interfaceClasses: List<Int> = emptyList(),
    ): LocalUsbDevice {
        val hit = known.firstOrNull { it.vendorId == vendorId && it.productId == productId }
        if (hit != null) {
            return LocalUsbDevice(
                vendorId = vendorId,
                productId = productId,
                deviceClass = deviceClass,
                interfaceClasses = interfaceClasses,
                label = hit.label,
                capability = hit.capability,
                known = true,
            )
        }
        // 复合设备常常 deviceClass=0，真实类码挂在接口上，所以两类一起看。
        val classes = interfaceClasses + deviceClass
        return when {
            classes.any { it == CLASS_MASS_STORAGE } -> LocalUsbDevice(
                vendorId = vendorId,
                productId = productId,
                deviceClass = deviceClass,
                interfaceClasses = interfaceClasses,
                label = "USB 存储（U 盘）",
                capability = LocalUsbCapability.MASS_STORAGE,
                known = true,
            )
            classes.any { it == CLASS_CDC_COMMUNICATION || it == CLASS_CDC_DATA } ->
                LocalUsbDevice(
                    vendorId = vendorId,
                    productId = productId,
                    deviceClass = deviceClass,
                    interfaceClasses = interfaceClasses,
                    label = "USB CDC 串口",
                    capability = LocalUsbCapability.GNSS_SERIAL,
                    known = true,
                )
            else -> LocalUsbDevice(
                vendorId = vendorId,
                productId = productId,
                deviceClass = deviceClass,
                interfaceClasses = interfaceClasses,
                label = "未识别的 USB 设备（class 0x%02X）".format(deviceClass),
                capability = LocalUsbCapability.UNKNOWN,
                known = false,
            )
        }
    }
}
