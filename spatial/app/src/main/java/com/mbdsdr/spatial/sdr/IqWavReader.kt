package com.mbdsdr.spatial.sdr

import java.io.Closeable
import java.io.File
import java.io.RandomAccessFile

/**
 * 读回本应用录制的 IQ8 WAV（8-bit、双声道、I=左 Q=右）。
 *
 * 只认 [IqWavRecorder] 写出的规范 44 字节头；其它 WAV（16-bit、追加 fact/LIST
 * 块、非双声道）直接报错，不猜格式、不静默截断。
 *
 * 崩溃/强行杀进程会留下 data 长度为 0 的文件（见 IqWavRecorder 注释），
 * 这里明确说「没有可回放的数据」，而不是假装能播。
 */
class IqWavReader private constructor(
    val file: File,
    val sampleRateHz: Int,
    val dataBytes: Long,
    private val raf: RandomAccessFile,
) : Closeable {
    private val lock = Any()
    @Volatile private var closed = false
    private var position = 0L

    /** 已读到的位置（秒）：一个复数样本 = I+Q 两个字节。 */
    val positionSeconds: Double get() = position / 2.0 / sampleRateHz

    /** 文件总时长（秒）。 */
    val durationSeconds: Double get() = dataBytes / 2.0 / sampleRateHz

    /** 从当前进度读一段原始 IQ8；读到头返回 0（不是错误）。 */
    fun readIq(buffer: ByteArray, offset: Int, length: Int): Int {
        require(offset >= 0 && length >= 0 && offset + length <= buffer.size) {
            "读取范围越界：offset=$offset length=$length size=${buffer.size}"
        }
        if (length == 0) return 0
        synchronized(lock) {
            if (closed) throw IllegalStateException("回放文件已关闭")
            val remaining = dataBytes - position
            if (remaining <= 0L) return 0
            val want = minOf(length.toLong(), remaining).toInt()
            val n = raf.read(buffer, offset, want)
            if (n > 0) position += n
            return if (n < 0) 0 else n
        }
    }

    override fun close() {
        synchronized(lock) {
            if (closed) return
            closed = true
            raf.close()
        }
    }

    companion object {
        /** 从规范头打开；任何不认识的格式都抛 [IllegalArgumentException]（带原因）。 */
        fun open(file: File): IqWavReader {
            if (!file.isFile) throw IllegalArgumentException("录制文件不存在：${file.name}")
            val raf = RandomAccessFile(file, "r")
            try {
                val length = raf.length()
                if (length < HEADER_BYTES) {
                    throw IllegalArgumentException("WAV 头不完整（${length} 字节）")
                }
                val header = ByteArray(HEADER_BYTES)
                raf.readFully(header)
                raf.seek(HEADER_BYTES.toLong())
                if (ascii(header, 0, 4) != "RIFF" || ascii(header, 8, 4) != "WAVE") {
                    throw IllegalArgumentException("不是 RIFF/WAVE 文件")
                }
                if (ascii(header, 12, 4) != "fmt " || le32(header, 16) != 16L) {
                    throw IllegalArgumentException("只支持标准 16 字节 fmt 块")
                }
                if (le16(header, 20) != 1) throw IllegalArgumentException("只支持 PCM WAV")
                if (le16(header, 22) != 2) {
                    throw IllegalArgumentException("只支持双声道（I/Q）WAV，实际 ${le16(header, 22)} 声道")
                }
                if (le16(header, 34) != 8) {
                    throw IllegalArgumentException("只支持 8-bit IQ8 WAV，实际 ${le16(header, 34)} bit")
                }
                val rate = le32(header, 24)
                if (rate <= 0L || rate > Int.MAX_VALUE) {
                    throw IllegalArgumentException("采样率非法：$rate")
                }
                if (ascii(header, 36, 4) != "data") {
                    throw IllegalArgumentException("只支持 data 紧跟 fmt 的规范布局")
                }
                val dataBytes = le32(header, 40)
                if (dataBytes <= 0L) {
                    throw IllegalArgumentException("没有可回放的数据（录制可能未正常收尾）")
                }
                if (HEADER_BYTES + dataBytes > length) {
                    throw IllegalArgumentException(
                        "文件被截断：头声明 $dataBytes 字节，实际只有 ${length - HEADER_BYTES}",
                    )
                }
                return IqWavReader(
                    file = file,
                    sampleRateHz = rate.toInt(),
                    dataBytes = dataBytes,
                    raf = raf,
                )
            } catch (e: Throwable) {
                runCatching { raf.close() }
                throw e
            }
        }

        /** 目录里最新的可回放录制；没有返回 null（不造空文件）。 */
        fun latest(directory: File): File? =
            directory.listFiles { f -> f.isFile && f.extension.equals("wav", true) }
                ?.filter { it.length() > HEADER_BYTES }
                ?.maxByOrNull { it.lastModified() }

        /**
         * 从录制文件名还原中心频率（Hz）：`iq_145.800MHz_2400ksps_...wav` → 145800000。
         * 不符合命名规则返回 null，不用文件名猜别的含义。
         */
        fun parseCenterHz(fileName: String): Long? {
            val match = CENTER_PATTERN.find(fileName) ?: return null
            val mhz = match.groupValues[1].toDoubleOrNull() ?: return null
            if (!mhz.isFinite() || mhz <= 0.0) return null
            return Math.round(mhz * 1_000_000.0)
        }

        private const val HEADER_BYTES = 44
        private val CENTER_PATTERN = Regex("""^iq_([0-9]+(?:\.[0-9]+)?)MHz_""")

        private fun ascii(bytes: ByteArray, offset: Int, length: Int): String =
            String(bytes, offset, length, Charsets.US_ASCII)

        private fun le16(bytes: ByteArray, offset: Int): Int =
            (bytes[offset].toInt() and 0xFF) or ((bytes[offset + 1].toInt() and 0xFF) shl 8)

        private fun le32(bytes: ByteArray, offset: Int): Long {
            var v = 0L
            for (i in 0 until 4) {
                v = v or ((bytes[offset + i].toLong() and 0xFFL) shl (8 * i))
            }
            return v
        }
    }
}

/** 回放时显示的一行文案：中心频率 + 采样率 + 时长。 */
internal fun iqWavSummary(reader: IqWavReader): String {
    val center = IqWavReader.parseCenterHz(reader.file.name)
    val centerText = center?.let { SdrFormat.formatCenterMhz(it) } ?: "中心未知"
    return "$centerText · ${SdrFormat.formatSpanMhz(reader.sampleRateHz / 2.0)}" +
        " · ${SdrFormat.formatDurationSeconds(reader.durationSeconds)}"
}
