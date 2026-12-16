package com.mbdsdr.spatial.gnss

/**
 * 串口字节流 → 文本行：只保留可打印 ASCII，'\n' 断行、去尾部 '\r'。
 *
 * 串口按块读，一行 NMEA 可能跨两次 read，所以半行要留在缓冲里等下一块。
 * 缓冲上限防御：对端一直不发 '\n'（非 NMEA 设备 / 波特率不匹配）时进入
 * 丢弃态直到下一个 '\n'，避免无限增长，也避免垃圾残片污染下一行。
 * 纯 Kotlin，JVM 单测直接覆盖。
 */
class NmeaLineSplitter(private val maxBuffer: Int = 8192) {
    private val sb = StringBuilder()
    private var discarding = false

    fun feed(bytes: ByteArray, length: Int = bytes.size): List<String> {
        val out = ArrayList<String>()
        val n = length.coerceAtMost(bytes.size).coerceAtLeast(0)
        for (i in 0 until n) {
            val b = bytes[i].toInt() and 0xFF
            val ch = when {
                b == '\n'.code -> '\n'
                b == '\r'.code -> '\r'
                b in 0x20..0x7E -> b.toChar()
                else -> '\u0000'
            }
            when {
                ch == '\n' -> {
                    val line = if (discarding) "" else sb.toString().trimEnd('\r')
                    sb.setLength(0)
                    discarding = false
                    if (line.isNotEmpty()) out.add(line)
                }
                ch != '\u0000' && !discarding -> {
                    sb.append(ch)
                    if (sb.length > maxBuffer) {
                        sb.setLength(0)
                        discarding = true
                    }
                }
            }
        }
        return out
    }

    fun reset() {
        sb.setLength(0)
        discarding = false
    }
}
