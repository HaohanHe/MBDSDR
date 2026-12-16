package com.mbdsdr.spatial

import com.mbdsdr.spatial.usb.LocalUsbCapability
import com.mbdsdr.spatial.usb.UsbDeviceCatalog
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class UsbDeviceCatalogTest {
    @Test
    fun recognizesRtl2832uAsLocalSdr() {
        val device = UsbDeviceCatalog.classify(
            vendorId = 0x0BDA,
            productId = 0x2838,
            deviceClass = 0,
            interfaceClasses = listOf(0xFF),
        )
        assertEquals(LocalUsbCapability.RTL_SDR, device.capability)
        assertTrue(device.known)
        assertEquals("0BDA:2838", device.idHex)
    }

    @Test
    fun recognizesUsbSerialChipsAsGnssSerial() {
        val ids = listOf(
            0x1A86 to 0x7523,
            0x10C4 to 0xEA60,
            0x0403 to 0x6001,
        )
        for ((vendorId, productId) in ids) {
            val device = UsbDeviceCatalog.classify(vendorId = vendorId, productId = productId)
            assertEquals(LocalUsbCapability.GNSS_SERIAL, device.capability)
            assertTrue(device.known)
        }
    }

    @Test
    fun recognizesMassStorageByInterfaceClassWhenDeviceClassIsZero() {
        val device = UsbDeviceCatalog.classify(
            vendorId = 0x1234,
            productId = 0x5678,
            deviceClass = 0,
            interfaceClasses = listOf(UsbDeviceCatalog.CLASS_MASS_STORAGE),
        )
        assertEquals(LocalUsbCapability.MASS_STORAGE, device.capability)
        assertTrue(device.known)
    }

    @Test
    fun recognizesCdcSerialByClass() {
        val device = UsbDeviceCatalog.classify(
            vendorId = 0x1234,
            productId = 0x5678,
            deviceClass = 0,
            interfaceClasses = listOf(
                UsbDeviceCatalog.CLASS_CDC_COMMUNICATION,
                UsbDeviceCatalog.CLASS_CDC_DATA,
            ),
        )
        assertEquals(LocalUsbCapability.GNSS_SERIAL, device.capability)
        assertTrue(device.known)
    }

    @Test
    fun unknownDeviceStaysUnknownAndIsNotGuessed() {
        val device = UsbDeviceCatalog.classify(
            vendorId = 0xDEAD,
            productId = 0xBEEF,
            deviceClass = 0xFF,
            interfaceClasses = listOf(0xFF),
        )
        assertEquals(LocalUsbCapability.UNKNOWN, device.capability)
        assertFalse(device.known)
        assertEquals("DEAD:BEEF", device.idHex)
    }
}
