package com.mbdsdr.spatial

import com.mbdsdr.spatial.usb.LocalUsbCapability
import com.mbdsdr.spatial.usb.LocalUsbDevice
import com.mbdsdr.spatial.usb.LocalUsbSnapshot
import com.mbdsdr.spatial.usb.UsbHostReport
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class UsbHostReportTest {
    @Test
    fun noHostFeatureIsHonestAndDoesNotClaimSupport() {
        val snapshot = LocalUsbSnapshot(hostSupported = false, devices = emptyList())
        val headline = UsbHostReport.headline(snapshot)
        assertEquals(UsbHostReport.HEADLINE_NO_HOST, headline)
        assertTrue(headline.contains("未开放"))
    }

    @Test
    fun hostWithoutDevicesSaysNoDevice() {
        val snapshot = LocalUsbSnapshot(hostSupported = true, devices = emptyList())
        assertEquals(UsbHostReport.HEADLINE_NO_DEVICE, UsbHostReport.headline(snapshot))
    }

    @Test
    fun headlineCountsDetectedDevicesAndDeviceLineShowsId() {
        val device = LocalUsbDevice(
            vendorId = 0x0BDA,
            productId = 0x2838,
            deviceClass = 0,
            interfaceClasses = emptyList(),
            label = "RTL2832U（RTL-SDR）",
            capability = LocalUsbCapability.RTL_SDR,
            known = true,
        )
        val snapshot = LocalUsbSnapshot(hostSupported = true, devices = listOf(device))
        assertEquals("检测到 USB 外设：1 个", UsbHostReport.headline(snapshot))
        assertEquals("0BDA:2838 · RTL2832U（RTL-SDR）", UsbHostReport.deviceLine(device))
    }

    @Test
    fun unknownDeviceIsMarkedAsNotInCatalogAndNotGuessed() {
        val device = LocalUsbDevice(
            vendorId = 0xDEAD,
            productId = 0xBEEF,
            deviceClass = 0xFF,
            interfaceClasses = emptyList(),
            label = "未识别的 USB 设备（class 0xFF）",
            capability = LocalUsbCapability.UNKNOWN,
            known = false,
        )
        assertTrue(UsbHostReport.deviceLine(device).endsWith("未在已知目录内"))
        assertEquals("未识别设备：不猜测用途", UsbHostReport.readinessLine(device))
    }
}
