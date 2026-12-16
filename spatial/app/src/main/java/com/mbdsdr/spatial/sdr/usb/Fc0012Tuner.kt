package com.mbdsdr.spatial.sdr.usb

/** FC0012 一次调谐的寄存器计划：regs 依次是寄存器 1..6 的值，vcoHigh 表示 VCO 高段。 */
data class Fc0012Plan(val regs: List<Int>, val vcoHigh: Boolean)

/**
 * Fitipower FC0012 调谐器：初始化表、PLL 频率计算、5 档增益与 VCO 校准序列。
 *
 * 纯 Kotlin（只经 [Rtl2832uDevice] 发 I2C 写/读），JVM 单测覆盖。
 *
 * 事实来源：steve-m/librtlsdr（GPL-2.0）src/tuner_fc0012.c 与 include/tuner_fc0012.h
 * 里的寄存器常量/公式属于功能事实（与仓库 rtlsdr_params.py 对 FC0012 增益表的转录
 * 口径一致；上游源码不随本仓分发）。频率上界 948.5MHz 取仓库自有的真机实测
 * （mbdsdr_ai/rtlsdr_params.py:216，2026-11-06）。
 */
object Fc0012Tuner {
    const val I2C_ADDR = 0xC6
    const val ID_REG = 0x00
    const val ID_VALUE = 0xA1
    const val GAIN_REG = 0x13
    const val MIN_FREQ_HZ = 22_000_000L
    const val MAX_FREQ_HZ = 948_500_000L
    const val DEFAULT_XTAL_HZ = 28_800_000L

    /** 5 档离散增益（0.1 dB），与仓库 rtlsdr_params.py 的 _FC0012_GAIN_TENTHS 一致。 */
    val GAINS_TENTH_DB: IntArray = intArrayOf(-99, -40, 71, 179, 192)

    /** 初始化寄存器序列（寄存器号 → 值，按序写；reg7=0x20 为 28.8MHz 晶振，reg0x0c=0xfe）。 */
    val INIT_SEQUENCE: List<Pair<Int, Int>> = listOf(
        0x01 to 0x05,
        0x02 to 0x10,
        0x03 to 0x00,
        0x04 to 0x00,
        0x05 to 0x0f,
        0x06 to 0x00,
        0x07 to 0x20,
        0x08 to 0xff,
        0x09 to 0x6e,
        0x0a to 0xb8,
        0x0b to 0x82,
        0x0c to 0xfe,
        0x0d to 0x02,
        0x0e to 0x00,
        0x0f to 0x00,
        0x10 to 0x00,
        0x11 to 0x00,
        0x12 to 0x1f,
        0x13 to 0x00,
        0x14 to 0x00,
        0x15 to 0x04,
    )

    fun init(dev: Rtl2832uDevice): Boolean {
        for ((reg, value) in INIT_SEQUENCE) {
            if (!dev.i2cWriteReg(I2C_ADDR, reg, value)) return false
        }
        return true
    }

    /**
     * 频率 → 寄存器 1..6 计划；没有合法 PLL 组合返回 null（不硬调）。
     * 分频/小数分频公式逐项对应 tuner_fc0012.c 的公开行为。
     */
    fun planForFrequency(
        freqHz: Long,
        xtalHz: Long = DEFAULT_XTAL_HZ,
        bandwidthHz: Int = 6_000_000,
    ): Fc0012Plan? {
        if (freqHz <= 0 || xtalHz <= 0) return null
        val xtalDiv2 = xtalHz / 2
        val multi: Int
        var reg5: Int
        var reg6: Int
        when {
            freqHz < 37_084_000L -> { multi = 96; reg5 = 0x82; reg6 = 0x00 }
            freqHz < 55_625_000L -> { multi = 64; reg5 = 0x82; reg6 = 0x02 }
            freqHz < 74_167_000L -> { multi = 48; reg5 = 0x42; reg6 = 0x00 }
            freqHz < 111_250_000L -> { multi = 32; reg5 = 0x42; reg6 = 0x02 }
            freqHz < 148_334_000L -> { multi = 24; reg5 = 0x22; reg6 = 0x00 }
            freqHz < 222_500_000L -> { multi = 16; reg5 = 0x22; reg6 = 0x02 }
            freqHz < 296_667_000L -> { multi = 12; reg5 = 0x12; reg6 = 0x00 }
            freqHz < 445_000_000L -> { multi = 8; reg5 = 0x12; reg6 = 0x02 }
            freqHz < 593_334_000L -> { multi = 6; reg5 = 0x0a; reg6 = 0x00 }
            else -> { multi = 4; reg5 = 0x0a; reg6 = 0x02 }
        }
        val fVco = freqHz * multi
        var vcoHigh = false
        if (fVco >= 3_060_000_000L) {
            reg6 = reg6 or 0x08
            vcoHigh = true
        }
        var xdiv = (fVco / xtalDiv2).toInt()
        if (fVco - xdiv.toLong() * xtalDiv2 >= xtalDiv2 / 2) xdiv++
        var pm = xdiv / 8
        var am = xdiv - 8 * pm
        if (am < 2) {
            am += 8
            pm -= 1
        }
        val reg1: Int
        val reg2: Int
        if (pm > 31) {
            reg1 = am + 8 * (pm - 31)
            reg2 = 31
        } else {
            reg1 = am
            reg2 = pm
        }
        if (reg1 > 15 || reg2 < 0x0b) return null
        reg6 = reg6 or 0x20
        var xin = ((fVco - (fVco / xtalDiv2) * xtalDiv2) / 1000).toInt()
        xin = (xin shl 15) / (xtalDiv2 / 1000).toInt()
        if (xin >= 16384) xin += 32768
        val reg3 = (xin ushr 8) and 0xff
        val reg4 = xin and 0xff
        reg6 = reg6 and 0x3f
        reg6 = when (bandwidthHz) {
            6_000_000 -> reg6 or 0x80
            7_000_000 -> reg6 or 0x40
            else -> reg6
        }
        reg5 = reg5 or 0x07
        return Fc0012Plan(
            regs = listOf(reg1 and 0xff, reg2 and 0xff, reg3, reg4, reg5 and 0xff, reg6 and 0xff),
            vcoHigh = vcoHigh,
        )
    }

    /** 写寄存器 1..6，做 VCO 校准并按回读电压决定是否切 VCO 段重校。 */
    fun writeTuning(dev: Rtl2832uDevice, plan: Fc0012Plan): Boolean {
        for (i in 1..6) {
            if (!dev.i2cWriteReg(I2C_ADDR, i, plan.regs[i - 1])) return false
        }
        if (!dev.i2cWriteReg(I2C_ADDR, 0x0e, 0x80)) return false
        if (!dev.i2cWriteReg(I2C_ADDR, 0x0e, 0x00)) return false
        if (!dev.i2cWriteReg(I2C_ADDR, 0x0e, 0x00)) return false
        val tmp = dev.i2cReadReg(I2C_ADDR, 0x0e) ?: return false
        val vcoValue = tmp and 0x3f
        var reg6 = plan.regs[5]
        if (plan.vcoHigh) {
            if (vcoValue > 0x3c) {
                reg6 = reg6 and 0x08.inv()
                if (!dev.i2cWriteReg(I2C_ADDR, 0x06, reg6)) return false
                if (!dev.i2cWriteReg(I2C_ADDR, 0x0e, 0x80)) return false
                if (!dev.i2cWriteReg(I2C_ADDR, 0x0e, 0x00)) return false
            }
        } else {
            if (vcoValue < 0x02) {
                reg6 = reg6 or 0x08
                if (!dev.i2cWriteReg(I2C_ADDR, 0x06, reg6)) return false
                if (!dev.i2cWriteReg(I2C_ADDR, 0x0e, 0x80)) return false
                if (!dev.i2cWriteReg(I2C_ADDR, 0x0e, 0x00)) return false
            }
        }
        return true
    }

    /** 调谐到 freqHz：先切 V/U 波段滤波器（GPIO6：>300MHz 置 1），再写 PLL。 */
    fun setFrequency(dev: Rtl2832uDevice, freqHz: Long): Boolean {
        if (freqHz < MIN_FREQ_HZ || freqHz > MAX_FREQ_HZ) return false
        if (!dev.setGpioBit(6, freqHz > 300_000_000L)) return false
        val plan = planForFrequency(freqHz) ?: return false
        return writeTuning(dev, plan)
    }

    /** 增益档映射（保留 reg 0x13 高位，只改低 5 位）；null=自动按 0 档（-4.0 dB，与库默认一致）。 */
    fun gainRegisterValue(currentReg13: Int, gainTenthDb: Int?): Int {
        val gain = gainTenthDb ?: 0
        val low = when {
            gain < -40 -> 0x02
            gain < 71 -> 0x00
            gain < 179 -> 0x08
            gain < 192 -> 0x17
            else -> 0x10
        }
        return (currentReg13 and 0xe0) or low
    }

    fun setGain(dev: Rtl2832uDevice, gainTenthDb: Int?): Boolean {
        val current = dev.i2cReadReg(I2C_ADDR, GAIN_REG) ?: return false
        return dev.i2cWriteReg(I2C_ADDR, GAIN_REG, gainRegisterValue(current, gainTenthDb))
    }
}
