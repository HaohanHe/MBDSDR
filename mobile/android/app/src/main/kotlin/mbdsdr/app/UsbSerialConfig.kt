package mbdsdr.app

/** USB-serial control-transfer plans, kept independent of Android for JVM tests. */
internal enum class UsbSerialChip { CP210X, CH340, FT232R, CDC_ACM, PL2303 }

internal enum class Pl2303Type { H, HX, HXD, TA, TB, HXN }

internal data class Pl2303Descriptor(
    val deviceClass: Int,
    val maxPacketSize0: Int,
    val bcdUsb: Int,
    val bcdDevice: Int,
)

internal data class UsbControlTransfer(
    val requestType: Int,
    val request: Int,
    val value: Int,
    val index: Int,
    val data: List<Byte>? = null,
    val timeoutMs: Int = 1000,
    val expectedLength: Int = data?.size ?: 0,
)

internal object UsbSerialConfigurator {
    private val cp210xIds = setOf(
        0x10C4 to 0xEA60,
        0x10C4 to 0xEA61,
        0x10C4 to 0xEA63,
        0x10C4 to 0xEA70,
        0x10C4 to 0xEA71,
    )
    private val ch340Ids = setOf(
        0x1A86 to 0x5523,
        0x1A86 to 0x7522,
        0x1A86 to 0x7523,
        0x2184 to 0x0057,
        0x4348 to 0x5523,
        0x9986 to 0x7523,
    )

    fun identify(vendorId: Int, productId: Int): UsbSerialChip? {
        val id = vendorId to productId
        return when {
            id in cp210xIds -> UsbSerialChip.CP210X
            id in ch340Ids -> UsbSerialChip.CH340
            vendorId == 0x0403 && productId == 0x6001 -> UsbSerialChip.FT232R
            vendorId == 0x067B && productId == 0x2303 -> UsbSerialChip.PL2303
            else -> null
        }
    }

    fun isSerialCandidate(vendorId: Int, productId: Int, hasCdcAcm: Boolean): Boolean =
        identify(vendorId, productId) != null || hasCdcAcm

    fun configure(
        chip: UsbSerialChip,
        baud: Int,
        interfaceNumber: Int,
        ch340Version: Int = 0,
        pl2303Type: Pl2303Type? = null,
    ): List<UsbControlTransfer> {
        require(baud > 0) { "Baud must be positive" }
        require(interfaceNumber in 0..255) { "Invalid USB interface number" }
        return when (chip) {
            UsbSerialChip.CP210X -> configureCp210x(baud, interfaceNumber)
            UsbSerialChip.CH340 -> configureCh340(baud, ch340Version)
            UsbSerialChip.FT232R -> configureFt232r(baud)
            UsbSerialChip.CDC_ACM -> configureCdcAcm(baud, interfaceNumber)
            UsbSerialChip.PL2303 -> configurePl2303(baud, interfaceNumber, pl2303Type)
        }
    }

    fun parsePl2303Descriptor(raw: ByteArray): Pl2303Descriptor? {
        if (raw.size < 18 || raw[1].toInt() and 0xFF != 0x01) return null
        fun u16(offset: Int) = (raw[offset].toInt() and 0xFF) or
            ((raw[offset + 1].toInt() and 0xFF) shl 8)
        return Pl2303Descriptor(
            deviceClass = raw[4].toInt() and 0xFF,
            maxPacketSize0 = raw[7].toInt() and 0xFF,
            bcdUsb = u16(2),
            bcdDevice = u16(12),
        )
    }

    fun detectPl2303Type(
        descriptor: Pl2303Descriptor,
        supportsHxStatus: Boolean,
    ): Pl2303Type? {
        if (descriptor.deviceClass == 0x02) return Pl2303Type.H
        if (descriptor.maxPacketSize0 != 0x40) return Pl2303Type.H
        return when (descriptor.bcdUsb) {
            0x101, 0x110 -> when (descriptor.bcdDevice) {
                0x300 -> Pl2303Type.HX
                0x400 -> Pl2303Type.HXD
                else -> Pl2303Type.HX
            }
            0x200 -> when (descriptor.bcdDevice) {
                0x100, 0x105 -> Pl2303Type.HXN
                0x300 -> if (supportsHxStatus) Pl2303Type.TA else Pl2303Type.HXN
                0x305, 0x400, 0x405 -> Pl2303Type.HXN
                0x500 -> if (supportsHxStatus) Pl2303Type.TB else Pl2303Type.HXN
                0x505, 0x600, 0x605, 0x700, 0x705, 0x905, 0x1005 -> Pl2303Type.HXN
                else -> null
            }
            else -> null
        }
    }

    private fun configurePl2303(
        baud: Int,
        iface: Int,
        type: Pl2303Type?,
    ): List<UsbControlTransfer> {
        requireNotNull(type) { "PL2303 type detection required" }
        val supported = setOf(
            75, 150, 300, 600, 1200, 1800, 2400, 3600, 4800, 7200, 9600,
            14400, 19200, 28800, 38400, 57600, 115200, 230400, 460800,
            614400, 921600, 1228800, 2457600, 3000000, 6000000,
        )
        require(baud in supported) { "Unsupported PL2303 direct baud rate: $baud" }
        val transfers = mutableListOf<UsbControlTransfer>()
        if (type != Pl2303Type.HXN) {
            transfers += pl2303VendorRead(type, 0x8484)
            transfers += pl2303VendorWrite(type, 0x0404, 0)
            transfers += pl2303VendorRead(type, 0x8484)
            transfers += pl2303VendorRead(type, 0x8383)
            transfers += pl2303VendorRead(type, 0x8484)
            transfers += pl2303VendorWrite(type, 0x0404, 1)
            transfers += pl2303VendorRead(type, 0x8484)
            transfers += pl2303VendorRead(type, 0x8383)
            transfers += pl2303VendorWrite(type, 0, 1)
            transfers += pl2303VendorWrite(type, 1, 0)
            transfers += pl2303VendorWrite(type, 2, if (type == Pl2303Type.H) 0x24 else 0x44)
        }
        if (type == Pl2303Type.HXN) {
            transfers += pl2303VendorWrite(type, 0x07, 0x03)
        } else {
            transfers += pl2303VendorWrite(type, 8, 0)
            transfers += pl2303VendorWrite(type, 9, 0)
        }
        transfers += UsbControlTransfer(
            0x21,
            0x20,
            0,
            iface,
            listOf(
                (baud and 0xFF).toByte(),
                ((baud ushr 8) and 0xFF).toByte(),
                ((baud ushr 16) and 0xFF).toByte(),
                ((baud ushr 24) and 0xFF).toByte(),
                0,
                0,
                8,
            ),
        )
        transfers += UsbControlTransfer(0x21, 0x22, 0x0003, iface)
        if (type == Pl2303Type.HXN) {
            transfers += pl2303VendorRead(type, 0x0A)
            transfers += pl2303VendorWrite(type, 0x0A, 0x1C)
        } else {
            transfers += pl2303VendorRead(type, 0x80)
            transfers += pl2303VendorWrite(type, 0, 0)
        }
        return transfers
    }

    private fun pl2303VendorRead(type: Pl2303Type, value: Int) = UsbControlTransfer(
        requestType = 0xC0,
        request = if (type == Pl2303Type.HXN) 0x81 else 0x01,
        value = value,
        index = 0,
        expectedLength = 1,
    )

    private fun pl2303VendorWrite(type: Pl2303Type, value: Int, index: Int) = UsbControlTransfer(
        requestType = 0x40,
        request = if (type == Pl2303Type.HXN) 0x80 else 0x01,
        value = value,
        index = index,
    )

    private fun configureCp210x(baud: Int, iface: Int): List<UsbControlTransfer> {
        val baudBytes = listOf(
            (baud and 0xFF).toByte(),
            ((baud ushr 8) and 0xFF).toByte(),
            ((baud ushr 16) and 0xFF).toByte(),
            ((baud ushr 24) and 0xFF).toByte(),
        )
        return listOf(
            UsbControlTransfer(0x41, 0x00, 0x0001, iface),
            UsbControlTransfer(0x41, 0x1E, 0, iface, baudBytes),
            UsbControlTransfer(0x41, 0x03, 0x0800, iface),
        )
    }

    private fun configureCh340(baud: Int, version: Int): List<UsbControlTransfer> {
        var divisor = ch340Divisor(baud)
        if (version > 0x27) divisor = divisor or 0x80
        val transfers = mutableListOf(
            UsbControlTransfer(0x40, 0xA1, 0, 0),
            UsbControlTransfer(0x40, 0x9A, 0x1312, divisor),
            UsbControlTransfer(0x40, 0x9A, 0x2727, 0),
        )
        if (version >= 0x30) {
            transfers += UsbControlTransfer(0x40, 0x9A, 0x2518, 0x00C3)
        }
        transfers += UsbControlTransfer(0x40, 0xA4, 0xFFFF, 0)
        return transfers
    }

    private fun ch340Divisor(baud: Int): Int {
        val speed = baud.coerceIn(46, 3_000_000)
        val minRates = intArrayOf(46, 367, 2_930, 23_438)
        var ps = 3
        while (ps >= 0 && speed <= minRates[ps]) ps--
        require(ps >= 0) { "Unsupported CH340 baud rate" }

        var fact = 1
        var clockDiv = 1 shl (12 - 3 * ps - fact)
        var div = 48_000_000 / (clockDiv * speed)
        if (div < 9 || div > 255) {
            div /= 2
            clockDiv *= 2
            fact = 0
        }
        require(div >= 2) { "Unsupported CH340 divisor" }

        val currentError = 16 * 48_000_000 / (clockDiv * div) - 16 * speed
        val nextError = 16 * speed - 16 * 48_000_000 / (clockDiv * (div + 1))
        if (currentError >= nextError) div++
        if (fact == 1 && div % 2 == 0) {
            div /= 2
            fact = 0
        }
        return ((0x100 - div) shl 8) or (fact shl 2) or ps
    }

    private fun configureCdcAcm(baud: Int, communicationInterface: Int): List<UsbControlTransfer> {
        require(baud in 300..0x7FFFFFFF) { "Unsupported CDC ACM baud rate" }
        val lineCoding = listOf(
            (baud and 0xFF).toByte(),
            ((baud ushr 8) and 0xFF).toByte(),
            ((baud ushr 16) and 0xFF).toByte(),
            ((baud ushr 24) and 0xFF).toByte(),
            0,
            0,
            8,
        )
        return listOf(
            UsbControlTransfer(0x21, 0x20, 0, communicationInterface, lineCoding),
            UsbControlTransfer(0x21, 0x22, 0x0003, communicationInterface),
        )
    }

    private fun configureFt232r(baud: Int): List<UsbControlTransfer> {
        require(baud in 300..3_000_000) { "Unsupported FT232R baud rate" }
        val integerDivisor = (48_000_000 / 16) / baud
        val fractionalSource = (48_000_000 / 2) / baud
        val fraction = when {
            fractionalSource and 0x04 != 0 -> 0x4000
            fractionalSource and 0x02 != 0 -> 0x8000
            fractionalSource and 0x01 != 0 -> 0xC000
            else -> 0
        }
        var divisor = integerDivisor or fraction
        if (divisor == 0x0001) divisor = 0
        if (divisor == 0x4001) divisor = 0x0001
        require(divisor in 0..0xFFFF) { "FT232R divisor does not fit wValue" }
        return listOf(
            UsbControlTransfer(0x40, 0x00, 0, 0),
            UsbControlTransfer(0x40, 0x04, 0x0008, 0),
            UsbControlTransfer(0x40, 0x03, divisor, 0),
            UsbControlTransfer(0x40, 0x02, 0, 0),
            UsbControlTransfer(0x40, 0x09, 5, 0),
        )
    }
}
