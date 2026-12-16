package com.mbdsdr.spatial.sdr.usb

/** USB 传输抽取：真机走 UsbDeviceConnection，单测走记录型假传输。 */
interface UsbSdrTransport {
    fun controlWrite(
        requestType: Int,
        request: Int,
        value: Int,
        index: Int,
        data: ByteArray,
        timeoutMs: Int,
    ): Boolean

    fun controlRead(
        requestType: Int,
        request: Int,
        value: Int,
        index: Int,
        length: Int,
        timeoutMs: Int,
    ): ByteArray?

    fun bulkRead(buffer: ByteArray, offset: Int, length: Int, timeoutMs: Int): Int
}

/**
 * RTL2832U 寄存器级设备操作（纯 Kotlin，只经 [UsbSdrTransport] 发控制/批量传输）。
 *
 * 事实来源（寄存器地址、位值与写序列属于功能事实；本实现是自写的 Kotlin 状态机，
 * 未复制上游 C 代码）：
 * - steve-m/librtlsdr（GPL-2.0，osmocom rtl-sdr）librtlsdr.c 的寄存器访问框架与
 *   rtlsdr_init_baseband / rtlsdr_set_sample_rate / rtlsdr_reset_buffer 的公开行为；
 * - 与仓库既有 mbdsdr_ai/rtlsdr_params.py 对 librtlsdr 事实常量的转录口径一致
 *   （GPL 组件口径已登记在 NOTICE.md）。
 *
 * 待另一台电脑手机 OTG 验证；PICO 真机未验证。
 */
class Rtl2832uDevice(private val transport: UsbSdrTransport) {

    var lastError: String? = null
        private set

    private fun writeArray(block: Int, addr: Int, data: ByteArray): Boolean {
        val index = (block shl 8) or 0x10
        val ok = transport.controlWrite(REQ_OUT, 0, addr, index, data, CTRL_TIMEOUT_MS)
        if (!ok) lastError = "寄存器写失败：block=$block addr=0x%04X".format(addr)
        return ok
    }

    private fun readArray(block: Int, addr: Int, len: Int): ByteArray? {
        val index = block shl 8
        val out = transport.controlRead(REQ_IN, 0, addr, index, len, CTRL_TIMEOUT_MS)
        if (out == null) lastError = "寄存器读失败：block=$block addr=0x%04X".format(addr)
        return out
    }

    /** 16 位寄存器写：len=1 发低字节；len=2 先高后低（设备约定）。 */
    fun writeReg(block: Int, addr: Int, value: Int, len: Int): Boolean {
        val data = if (len == 1) {
            byteArrayOf((value and 0xff).toByte())
        } else {
            byteArrayOf(((value ushr 8) and 0xff).toByte(), (value and 0xff).toByte())
        }
        return writeArray(block, addr, data)
    }

    fun readReg(block: Int, addr: Int, len: Int): Int? {
        val data = readArray(block, addr, len) ?: return null
        return if (data.size >= 2) {
            ((data[1].toInt() and 0xff) shl 8) or (data[0].toInt() and 0xff)
        } else {
            data[0].toInt() and 0xff
        }
    }

    /** demod 寄存器写：wValue=(addr<<8)|0x20、wIndex=0x10|page；写后跟一次页 0x0a/地址 0x01 读。 */
    fun demodWrite(page: Int, addr: Int, value: Int, len: Int): Boolean {
        val index = 0x10 or page
        val wValue = (addr shl 8) or 0x20
        val data = if (len == 1) {
            byteArrayOf((value and 0xff).toByte())
        } else {
            byteArrayOf(((value ushr 8) and 0xff).toByte(), (value and 0xff).toByte())
        }
        val ok = transport.controlWrite(REQ_OUT, 0, wValue, index, data, CTRL_TIMEOUT_MS)
        if (!ok) {
            lastError = "demod 写失败：page=$page addr=0x%04X".format(addr)
            return false
        }
        transport.controlRead(REQ_IN, 0, (0x01 shl 8) or 0x20, 0x0a, 1, CTRL_TIMEOUT_MS)
        return true
    }

    fun demodRead(page: Int, addr: Int, len: Int): Int? {
        val wValue = (addr shl 8) or 0x20
        val data = transport.controlRead(REQ_IN, 0, wValue, page, len, CTRL_TIMEOUT_MS)
        if (data == null) {
            lastError = "demod 读失败：page=$page addr=0x%04X".format(addr)
            return null
        }
        return if (data.size >= 2) {
            ((data[1].toInt() and 0xff) shl 8) or (data[0].toInt() and 0xff)
        } else {
            data[0].toInt() and 0xff
        }
    }

    fun setI2cRepeater(on: Boolean): Boolean = demodWrite(1, 0x01, if (on) 0x18 else 0x10, 1)

    fun i2cWrite(addr: Int, data: ByteArray): Boolean = writeArray(BLOCK_IICB, addr, data)

    fun i2cRead(addr: Int, len: Int): ByteArray? = readArray(BLOCK_IICB, addr, len)

    fun i2cWriteReg(addr: Int, reg: Int, value: Int): Boolean =
        i2cWrite(addr, byteArrayOf((reg and 0xff).toByte(), (value and 0xff).toByte()))

    /** I2C 读寄存器：先写 1 字节寄存器号，再读 1 字节。 */
    fun i2cReadReg(addr: Int, reg: Int): Int? {
        if (!i2cWrite(addr, byteArrayOf((reg and 0xff).toByte()))) return null
        val d = i2cRead(addr, 1) ?: return null
        return d[0].toInt() and 0xff
    }

    fun setGpioOutput(gpio: Int): Boolean {
        val mask = 1 shl gpio
        val gpd = readReg(BLOCK_SYSB, SYS_GPD, 1) ?: return false
        if (!writeReg(BLOCK_SYSB, SYS_GPD, gpd and mask.inv(), 1)) return false
        val gpoe = readReg(BLOCK_SYSB, SYS_GPOE, 1) ?: return false
        return writeReg(BLOCK_SYSB, SYS_GPOE, gpoe or mask, 1)
    }

    fun setGpioBit(gpio: Int, value: Boolean): Boolean {
        val mask = 1 shl gpio
        val gpo = readReg(BLOCK_SYSB, SYS_GPO, 1) ?: return false
        return writeReg(BLOCK_SYSB, SYS_GPO, if (value) gpo or mask else gpo and mask.inv(), 1)
    }

    /** 写 16 抽头默认 FIR：int8[8] + int12[8] 打包成 20 字节写 demod page1 0x1c..0x2f。 */
    fun writeDefaultFir(): Boolean {
        val packed = packFir(DEFAULT_FIR)
        for (i in packed.indices) {
            if (!demodWrite(1, 0x1c + i, packed[i].toInt() and 0xff, 1)) return false
        }
        return true
    }

    fun initBaseband(): Boolean {
        var ok = writeReg(BLOCK_USBB, USB_SYSCTL, 0x09, 1)
        ok = ok && writeReg(BLOCK_USBB, USB_EPA_MAXPKT, 0x0002, 2)
        ok = ok && writeReg(BLOCK_USBB, USB_EPA_CTL, 0x1002, 2)
        ok = ok && writeReg(BLOCK_SYSB, SYS_DEMOD_CTL_1, 0x22, 1)
        ok = ok && writeReg(BLOCK_SYSB, SYS_DEMOD_CTL, 0xe8, 1)
        ok = ok && demodWrite(1, 0x01, 0x14, 1)
        ok = ok && demodWrite(1, 0x01, 0x10, 1)
        ok = ok && demodWrite(1, 0x15, 0x00, 1)
        ok = ok && demodWrite(1, 0x16, 0x0000, 2)
        for (i in 0 until 6) ok = ok && demodWrite(1, 0x16 + i, 0x00, 1)
        ok = ok && writeDefaultFir()
        ok = ok && demodWrite(0, 0x19, 0x05, 1)
        ok = ok && demodWrite(1, 0x93, 0xf0, 1)
        ok = ok && demodWrite(1, 0x94, 0x0f, 1)
        ok = ok && demodWrite(1, 0x11, 0x00, 1)
        ok = ok && demodWrite(1, 0x04, 0x00, 1)
        ok = ok && demodWrite(0, 0x61, 0x60, 1)
        ok = ok && demodWrite(0, 0x06, 0x80, 1)
        ok = ok && demodWrite(1, 0xb1, 0x1b, 1)
        ok = ok && demodWrite(0, 0x0d, 0x83, 1)
        return ok
    }

    /** 写采样率（含 ppm 校正与软复位），返回实际生效采样率；不支持或写失败返回 null。 */
    fun setSampleRate(rateHz: Int, ppm: Int = 0): Int? {
        if (!isSupportedSampleRate(rateHz)) {
            lastError = "重采样器不支持该采样率：$rateHz Hz（需 >225k、≤3.2M，避开 300k–900k 死区）"
            return null
        }
        val ratio = ((RTL_XTAL_HZ shl 22) / rateHz) and 0x0ffffffcL
        val realRatio = ratio or ((ratio and 0x08000000L) shl 1)
        val realRate = ((RTL_XTAL_HZ shl 22) / realRatio).toInt()
        var ok = demodWrite(1, 0x9f, ((ratio ushr 16) and 0xffffL).toInt(), 2)
        ok = ok && demodWrite(1, 0xa1, (ratio and 0xffffL).toInt(), 2)
        ok = ok && setSampleFreqCorrection(ppm)
        ok = ok && demodWrite(1, 0x01, 0x14, 1)
        ok = ok && demodWrite(1, 0x01, 0x10, 1)
        return if (ok) realRate else null
    }

    fun setSampleFreqCorrection(ppm: Int): Boolean {
        val offs = ((ppm.toLong() * -1L * (1L shl 24)) / 1_000_000L).toInt()
        var ok = demodWrite(1, 0x3f, offs and 0xff, 1)
        ok = ok && demodWrite(1, 0x3e, (offs shr 8) and 0x3f, 1)
        return ok
    }

    /** 清批量端点 FIFO（开流前调用）。 */
    fun resetBuffer(): Boolean =
        writeReg(BLOCK_USBB, USB_EPA_CTL, 0x1002, 2) && writeReg(BLOCK_USBB, USB_EPA_CTL, 0x0000, 2)

    fun powerOff(): Boolean = writeReg(BLOCK_SYSB, SYS_DEMOD_CTL, 0x20, 1)

    /** I2C 探测调谐器：只认 FC0012（ID 0xA1）；命中后把 GPIO6 配成输出。 */
    fun probeTuner(): Int {
        if (!setI2cRepeater(true)) return TUNER_UNKNOWN
        val id = i2cReadReg(Fc0012Tuner.I2C_ADDR, Fc0012Tuner.ID_REG)
        var kind = TUNER_UNKNOWN
        if (id == Fc0012Tuner.ID_VALUE) {
            setGpioOutput(6)
            kind = TUNER_FC0012
        }
        setI2cRepeater(false)
        return kind
    }

    companion object {
        const val REQ_OUT = 0x40
        const val REQ_IN = 0xC0
        const val CTRL_TIMEOUT_MS = 300
        const val RTL_XTAL_HZ = 28_800_000L

        const val BLOCK_DEMODB = 0
        const val BLOCK_USBB = 1
        const val BLOCK_SYSB = 2
        const val BLOCK_IICB = 6

        const val USB_SYSCTL = 0x2000
        const val USB_EPA_CTL = 0x2148
        const val USB_EPA_MAXPKT = 0x2158

        const val SYS_DEMOD_CTL = 0x3000
        const val SYS_GPO = 0x3001
        const val SYS_GPOE = 0x3003
        const val SYS_GPD = 0x3004
        const val SYS_DEMOD_CTL_1 = 0x300b

        const val TUNER_UNKNOWN = 0
        const val TUNER_FC0012 = 2

        /** librtlsdr 的默认 FIR（DAB/FM 口径）；前 8 个 int8，后 8 个 int12。 */
        val DEFAULT_FIR: IntArray = intArrayOf(
            -54, -36, -41, -40, -32, -14, 14, 53,
            101, 156, 215, 273, 327, 372, 404, 421,
        )

        fun isSupportedSampleRate(rateHz: Int): Boolean =
            rateHz > 225_000 && rateHz <= 3_200_000 && !(rateHz > 300_000 && rateHz <= 900_000)

        fun packFir(coeffs: IntArray): ByteArray {
            require(coeffs.size == 16) { "FIR 必须是 16 抽头" }
            val packed = ByteArray(20)
            for (i in 0 until 8) packed[i] = (coeffs[i] and 0xff).toByte()
            for (i in 0 until 8 step 2) {
                val v0 = coeffs[8 + i]
                val v1 = coeffs[8 + i + 1]
                packed[8 + i * 3 / 2] = ((v0 shr 4) and 0xff).toByte()
                packed[8 + i * 3 / 2 + 1] =
                    (((v0 shl 4) or ((v1 shr 8) and 0x0f)) and 0xff).toByte()
                packed[8 + i * 3 / 2 + 2] = (v1 and 0xff).toByte()
            }
            return packed
        }
    }
}
