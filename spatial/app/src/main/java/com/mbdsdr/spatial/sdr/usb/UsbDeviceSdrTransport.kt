package com.mbdsdr.spatial.sdr.usb

import android.content.Context
import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbEndpoint
import android.hardware.usb.UsbInterface
import android.hardware.usb.UsbManager

/**
 * Android UsbDeviceConnection 上的 RTL2832U 传输层：
 * - 控制传输：vendor 请求框架（见 [Rtl2832uDevice]）；
 * - 接口 0 + 第一个批量 IN 端点（RTL2832U 为 0x81）；
 * - 不做权限申请（由 UsbPermissionGate 先行完成）；[open] 失败返回诚实原因，不抛。
 */
class UsbDeviceSdrTransport(
    context: Context,
    private val device: UsbDevice,
) : UsbSdrTransport {
    private val manager =
        context.applicationContext.getSystemService(Context.USB_SERVICE) as? UsbManager
    private var connection: UsbDeviceConnection? = null
    private var iface: UsbInterface? = null
    private var bulkIn: UsbEndpoint? = null

    /** 打开设备并占用接口 0；返回 null 表示成功，否则为可显示的失败原因。 */
    fun open(): String? {
        if (connection != null) return null
        val m = manager ?: return "系统没有 USB 服务"
        if (!m.hasPermission(device)) return "未授权：先在「本地设备」卡里授权该 USB 设备"
        val conn = m.openDevice(device) ?: return "无法打开 USB 设备（可能被其他应用占用）"
        if (device.interfaceCount <= 0) {
            conn.close()
            return "USB 设备没有接口"
        }
        val i = device.getInterface(0)
        if (!conn.claimInterface(i, true)) {
            conn.close()
            return "无法占用 USB 接口 0（设备被其他驱动占用）"
        }
        var ep: UsbEndpoint? = null
        for (k in 0 until i.endpointCount) {
            val candidate = i.getEndpoint(k)
            if (candidate.type == UsbConstants.USB_ENDPOINT_XFER_BULK &&
                candidate.direction == UsbConstants.USB_DIR_IN
            ) {
                ep = candidate
                break
            }
        }
        if (ep == null) {
            runCatching { conn.releaseInterface(i) }
            conn.close()
            return "USB 接口 0 上没有批量 IN 端点（不是 RTL2832U 形态）"
        }
        connection = conn
        iface = i
        bulkIn = ep
        return null
    }

    fun close() {
        val conn = connection ?: return
        connection = null
        val i = iface
        iface = null
        bulkIn = null
        runCatching { i?.let { conn.releaseInterface(it) } }
        runCatching { conn.close() }
    }

    override fun controlWrite(
        requestType: Int,
        request: Int,
        value: Int,
        index: Int,
        data: ByteArray,
        timeoutMs: Int,
    ): Boolean {
        val conn = connection ?: return false
        val written = conn.controlTransfer(requestType, request, value, index, data, data.size, timeoutMs)
        return written == data.size
    }

    override fun controlRead(
        requestType: Int,
        request: Int,
        value: Int,
        index: Int,
        length: Int,
        timeoutMs: Int,
    ): ByteArray? {
        val conn = connection ?: return null
        val out = ByteArray(length)
        val read = conn.controlTransfer(requestType, request, value, index, out, length, timeoutMs)
        return if (read == length) out else null
    }

    override fun bulkRead(buffer: ByteArray, offset: Int, length: Int, timeoutMs: Int): Int {
        val conn = connection ?: return -1
        val ep = bulkIn ?: return -1
        return conn.bulkTransfer(ep, buffer, offset, length, timeoutMs)
    }
}
