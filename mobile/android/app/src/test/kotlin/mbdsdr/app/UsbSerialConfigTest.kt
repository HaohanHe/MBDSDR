package mbdsdr.app

internal object UsbSerialConfigTest {
    @JvmStatic
    fun main(args: Array<String>) {
        identifiesOnlyKnownSinglePortAdapters()
        cp210xProgramsBaudAndEightNOne()
        ch340ProgramsVersionedDivisorAndEightNOne()
        ft232rProgramsFixedPointDivisorAndEightNOne()
        cdcAcmProgramsStandardLineCodingAndModemControl()
        pl2303DescriptorDetectionAndStartupPlans()
        rejectsInvalidBaud()
        println("PASS UsbSerialConfigTest")
    }

    private fun identifiesOnlyKnownSinglePortAdapters() {
        check(UsbSerialConfigurator.identify(0x10C4, 0xEA60) == UsbSerialChip.CP210X)
        check(UsbSerialConfigurator.identify(0x1A86, 0x7523) == UsbSerialChip.CH340)
        check(UsbSerialConfigurator.identify(0x0403, 0x6001) == UsbSerialChip.FT232R)
        check(UsbSerialConfigurator.identify(0x067B, 0x2303) == UsbSerialChip.PL2303)
        check(UsbSerialConfigurator.identify(0x0403, 0x6010) == null)
        check(UsbSerialConfigurator.identify(0x1234, 0x5678) == null)
        check(UsbSerialConfigurator.isSerialCandidate(0x10C4, 0xEA60, false))
        check(UsbSerialConfigurator.isSerialCandidate(0x1234, 0x5678, true))
        check(!UsbSerialConfigurator.isSerialCandidate(0x1234, 0x5678, false))
    }

    private fun cp210xProgramsBaudAndEightNOne() {
        val plan = UsbSerialConfigurator.configure(UsbSerialChip.CP210X, 9600, 2)
        check(plan.size == 3)
        check(plan[0] == UsbControlTransfer(0x41, 0x00, 0x0001, 2))
        check(plan[1] == UsbControlTransfer(0x41, 0x1E, 0, 2, listOf(0x80.toByte(), 0x25.toByte(), 0, 0)))
        check(plan[2] == UsbControlTransfer(0x41, 0x03, 0x0800, 2))
    }

    private fun ch340ProgramsVersionedDivisorAndEightNOne() {
        val old = UsbSerialConfigurator.configure(UsbSerialChip.CH340, 9600, 0, ch340Version = 0x27)
        check(old.size == 4)
        check(old[0] == UsbControlTransfer(0x40, 0xA1, 0, 0))
        check(old[1] == UsbControlTransfer(0x40, 0x9A, 0x1312, 0xB202))
        check(old[2] == UsbControlTransfer(0x40, 0x9A, 0x2727, 0))
        check(!old.any { it.request == 0x9A && it.value == 0x2518 })

        val modern = UsbSerialConfigurator.configure(UsbSerialChip.CH340, 9600, 0, ch340Version = 0x30)
        check(modern.size == 5)
        check(modern[1].index == 0xB282)
        check(modern.contains(UsbControlTransfer(0x40, 0x9A, 0x2518, 0x00C3)))
    }

    private fun ft232rProgramsFixedPointDivisorAndEightNOne() {
        val plan = UsbSerialConfigurator.configure(UsbSerialChip.FT232R, 9600, 0)
        check(plan.size == 5)
        check(plan[0] == UsbControlTransfer(0x40, 0x00, 0, 0))
        check(plan[1] == UsbControlTransfer(0x40, 0x04, 0x0008, 0))
        check(plan[2] == UsbControlTransfer(0x40, 0x03, 0x4138, 0))
        check(plan[3] == UsbControlTransfer(0x40, 0x02, 0, 0))
        check(plan[4] == UsbControlTransfer(0x40, 0x09, 5, 0))

        val highSpeed = UsbSerialConfigurator.configure(UsbSerialChip.FT232R, 115200, 0)
        check(highSpeed[2].value == 0x001A)
    }

    private fun cdcAcmProgramsStandardLineCodingAndModemControl() {
        val plan = UsbSerialConfigurator.configure(UsbSerialChip.CDC_ACM, 9600, 3)
        check(plan.size == 2)
        check(plan[0] == UsbControlTransfer(
            0x21,
            0x20,
            0,
            3,
            listOf(0x80.toByte(), 0x25.toByte(), 0, 0, 0, 0, 8),
        ))
        check(plan[1] == UsbControlTransfer(0x21, 0x22, 0x0003, 3))

        val highSpeed = UsbSerialConfigurator.configure(UsbSerialChip.CDC_ACM, 115200, 3)
        check(highSpeed[0].data == listOf(0x00.toByte(), 0xC2.toByte(), 0x01.toByte(), 0, 0, 0, 8))
    }

    private fun pl2303DescriptorDetectionAndStartupPlans() {
        val legacy = UsbSerialConfigurator.parsePl2303Descriptor(
            pl2303Descriptor(deviceClass = 0x02, maxPacket = 0x40, bcdUsb = 0x0200, bcdDevice = 0x0300)
        )!!
        check(UsbSerialConfigurator.detectPl2303Type(legacy, false) == Pl2303Type.H)

        val hx = UsbSerialConfigurator.parsePl2303Descriptor(
            pl2303Descriptor(deviceClass = 0x00, maxPacket = 0x40, bcdUsb = 0x0110, bcdDevice = 0x0300)
        )!!
        check(UsbSerialConfigurator.detectPl2303Type(hx, false) == Pl2303Type.HX)

        val ta = UsbSerialConfigurator.parsePl2303Descriptor(
            pl2303Descriptor(deviceClass = 0x00, maxPacket = 0x40, bcdUsb = 0x0200, bcdDevice = 0x0300)
        )!!
        check(UsbSerialConfigurator.detectPl2303Type(ta, true) == Pl2303Type.TA)
        check(UsbSerialConfigurator.detectPl2303Type(ta, false) == Pl2303Type.HXN)

        val hxn = UsbSerialConfigurator.parsePl2303Descriptor(
            pl2303Descriptor(deviceClass = 0x00, maxPacket = 0x40, bcdUsb = 0x0200, bcdDevice = 0x0105)
        )!!
        check(UsbSerialConfigurator.detectPl2303Type(hxn, false) == Pl2303Type.HXN)

        val legacyPlan = UsbSerialConfigurator.configure(UsbSerialChip.PL2303, 9600, 2, pl2303Type = Pl2303Type.H)
        check(legacyPlan.any { it.requestType == 0xC0 && it.value == 0x8484 && it.expectedLength == 1 })
        check(legacyPlan.contains(UsbControlTransfer(0x40, 0x01, 2, 0x24)))
        check(legacyPlan.contains(UsbControlTransfer(
            0x21,
            0x20,
            0,
            2,
            listOf(0x80.toByte(), 0x25.toByte(), 0, 0, 0, 0, 8),
        )))
        check(legacyPlan.contains(UsbControlTransfer(0x21, 0x22, 0x0003, 2)))

        val hxnPlan = UsbSerialConfigurator.configure(UsbSerialChip.PL2303, 9600, 2, pl2303Type = Pl2303Type.HXN)
        check(hxnPlan.none { it.value == 0x8484 })
        check(hxnPlan.contains(UsbControlTransfer(0x40, 0x80, 0x07, 0x03)))
        check(hxnPlan.contains(UsbControlTransfer(0xC0, 0x81, 0x0A, 0, expectedLength = 1)))
        check(hxnPlan.contains(UsbControlTransfer(0x40, 0x80, 0x0A, 0x1C)))
    }

    private fun pl2303Descriptor(
        deviceClass: Int,
        maxPacket: Int,
        bcdUsb: Int,
        bcdDevice: Int,
    ): ByteArray = byteArrayOf(
        18, 1,
        (bcdUsb and 0xFF).toByte(), ((bcdUsb ushr 8) and 0xFF).toByte(),
        deviceClass.toByte(), 0, 0, maxPacket.toByte(),
        0x7B, 0x06, 0x03, 0x23,
        (bcdDevice and 0xFF).toByte(), ((bcdDevice ushr 8) and 0xFF).toByte(),
        0, 0, 0, 0,
    )

    private fun rejectsInvalidBaud() {
        for (chip in UsbSerialChip.entries) {
            var rejected = false
            try {
                UsbSerialConfigurator.configure(chip, 0, 0)
            } catch (_: IllegalArgumentException) {
                rejected = true
            }
            check(rejected) { "$chip accepted a zero baud rate" }
        }
    }
}
