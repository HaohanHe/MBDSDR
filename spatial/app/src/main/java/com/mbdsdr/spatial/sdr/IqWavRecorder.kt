package com.mbdsdr.spatial.sdr

import java.io.File
import java.io.RandomAccessFile
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/** 录制达到 WAV 32 位长度上限：文件已按当前长度收尾，必须停止再开新文件。 */
class IqRecordingLimitException(message: String) : Exception(message)

/**
 * 把 rtl_tcp 的原始 IQ8 字节流写成标准 8-bit 立体声 WAV（I=左、Q=右）。
 *
 * 口径：
 * * rtl_tcp 的 I/Q 是无符号 8 位、以 127.5 为零点，正好等于 8-bit PCM 的无符号样本，
 *   所以逐字节落盘、不做量化/缩放；任何能读 WAV 的工具都能离线分析。
 * * 文件头先写 0 长度，[close] 时回填 RIFF/data 长度；中途断电/杀进程会留下长度字段
 *   为 0 的文件（数据仍在，但播放器可能读不全）——用「停止录制」收尾。
 * * [write]/[close] 互斥；关闭后写入抛 [IllegalStateException]，不静默丢数据。
 * * WAV 头是 32 位长度，最长约 4 GiB；到上限写满后抛 [IqRecordingLimitException]，
 *   由调用方收尾并另开新文件。
 */
class IqWavRecorder private constructor(
    val file: File,
    private val sampleRateHz: Int,
    private val raf: RandomAccessFile,
    private val maxDataBytes: Long,
) {
    private val lock = Any()
    @Volatile private var closed = false
    @Volatile private var written = 0L

    /** 已写入的 IQ8 字节数（不含文件头与填充）。 */
    val bytesWritten: Long get() = written

    /** 已录制的时长（秒）：一个复数样本 = I+Q 两个字节。 */
    val seconds: Double get() = written / 2.0 / sampleRateHz

    /** 追加一段连续 IQ8；[length] 必须是本次读取实际拿到的字节数。 */
    fun write(buffer: ByteArray, offset: Int, length: Int) {
        if (length == 0) return
        require(offset >= 0 && length > 0 && offset + length <= buffer.size) {
            "IQ 片段越界：offset=$offset length=$length size=${buffer.size}"
        }
        synchronized(lock) {
            if (closed) throw IllegalStateException("录制已停止，不能继续写入")
            val room = maxDataBytes - written
            if (room <= 0L) {
                throw IqRecordingLimitException("录制达到 WAV 4 GiB 上限，请停止并另开新文件")
            }
            val count = minOf(length.toLong(), room).toInt()
            raf.write(buffer, offset, count)
            written += count
            if (count < length) {
                throw IqRecordingLimitException("录制达到 WAV 4 GiB 上限，已写满并停止")
            }
        }
    }

    /** 回填长度并关闭；重复调用返回同一结果，不会二次写头。 */
    fun close(): Stats = synchronized(lock) {
        if (!closed) {
            closed = true
            try {
                val pad = written % 2L
                if (pad == 1L) raf.write(0)
                raf.seek(4)
                raf.write(le32(36L + written + pad))
                raf.seek(40)
                raf.write(le32(written))
            } finally {
                raf.close()
            }
        }
        Stats(file, written, written / 2.0 / sampleRateHz)
    }

    data class Stats(
        val file: File,
        val bytes: Long,
        val seconds: Double,
    )

    companion object {
        /** RIFF 头 44 字节 + 最小可容纳的 32 位长度。 */
        const val MAX_DATA_BYTES: Long = 0xFFFF_FFFFL - 37L

        /** 打开/清空文件并写入占位头；失败时关闭句柄后原样抛出。 */
        fun open(
            file: File,
            sampleRateHz: Int,
            maxDataBytes: Long = MAX_DATA_BYTES,
        ): IqWavRecorder {
            require(sampleRateHz > 0) { "采样率必须为正：$sampleRateHz" }
            require(maxDataBytes > 0L) { "录制上限必须为正：$maxDataBytes" }
            file.parentFile?.mkdirs()
            val raf = RandomAccessFile(file, "rw")
            try {
                raf.setLength(0)
                raf.write(header(sampleRateHz, dataBytes = 0L))
                return IqWavRecorder(file, sampleRateHz, raf, maxDataBytes)
            } catch (e: Throwable) {
                runCatching { raf.close() }
                throw e
            }
        }

        /** 文件名带上中心频率/采样率/UTC 时刻，脱离面板也能知道怎么回放/重调。 */
        fun fileName(
            centerHz: Long,
            sampleRateHz: Int,
            unixMs: Long = System.currentTimeMillis(),
        ): String {
            val mhz = String.format(Locale.US, "%.3f", centerHz / 1_000_000.0)
            val ksps = if (sampleRateHz % 1000 == 0) {
                (sampleRateHz / 1000).toString()
            } else {
                String.format(Locale.US, "%.1f", sampleRateHz / 1000.0)
            }
            val fmt = SimpleDateFormat("yyyyMMdd'T'HHmmss'Z'", Locale.US).apply {
                timeZone = TimeZone.getTimeZone("UTC")
            }
            return "iq_${mhz}MHz_${ksps}ksps_${fmt.format(Date(unixMs))}.wav"
        }

        private fun header(sampleRateHz: Int, dataBytes: Long): ByteArray {
            val out = ByteArray(44)
            "RIFF".toByteArray(Charsets.US_ASCII).copyInto(out, 0)
            le32(36L + dataBytes).copyInto(out, 4)
            "WAVE".toByteArray(Charsets.US_ASCII).copyInto(out, 8)
            "fmt ".toByteArray(Charsets.US_ASCII).copyInto(out, 12)
            le32(16L).copyInto(out, 16)                  // fmt 块长度
            le16(1).copyInto(out, 20)                    // PCM
            le16(2).copyInto(out, 22)                    // I/Q 两声道
            le32(sampleRateHz.toLong()).copyInto(out, 24) // 每秒复数样本数
            le32(sampleRateHz.toLong() * 2L).copyInto(out, 28)
            le16(2).copyInto(out, 32)                    // blockAlign
            le16(8).copyInto(out, 34)                    // 8 bit
            "data".toByteArray(Charsets.US_ASCII).copyInto(out, 36)
            le32(dataBytes).copyInto(out, 40)
            return out
        }

        private fun le32(v: Long): ByteArray = ByteArray(4) {
            ((v ushr (8 * it)) and 0xFF).toByte()
        }

        private fun le16(v: Int): ByteArray = ByteArray(2) {
            ((v ushr (8 * it)) and 0xFF).toByte()
        }
    }
}
