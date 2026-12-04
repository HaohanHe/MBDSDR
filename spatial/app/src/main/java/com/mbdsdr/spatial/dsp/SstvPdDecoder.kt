package com.mbdsdr.spatial.dsp

import kotlin.math.roundToInt

/**
 * SSTV PD 系列解码（PD120 / PD180，320/640 宽的两行组）。
 *
 * 每组两行：20 ms 1200 Hz 同步 → 2.08 ms 1500 Hz 门廊 → Y0 → Cr（R-Y）→
 * Cb（B-Y）→ Y1，无通道间隔；两行共享同一组色度。像素时钟按模式标称值
 * （PD120 0.19 ms/px、PD180 0.286 ms/px），每行 640 px；与桌面参考
 * `mbdsdr_ai/sstv_decoder.py::_decode_pd` 同口径（参考按实测组周期反推
 * 像素时钟，这里用标称值，逐组重新锚定所以不累积）。
 *
 * 行首锚定 **1200→1500 跳变**（同步结束→门廊开始），门廊只有 2.08 ms，
 * 所以用 2 ms 窗；解满 496 行后做全帧色差中值对齐 128 + BT.601 合成彩色，
 * 之前 [imageArgb] 只有灰度。
 *
 * 诚实边界：只认 PD120（VIS 95）/ PD180（VIS 96）；黑白电平时基未校准；
 * 只有合成编码验证，未接真实 OTA（ISS SSTV 常用 PD120，但本机没有样本）。
 */
class SstvPdDecoder(
    private val audioRateHz: Int = 48_000,
    private val mode: PdMode = PdMode.PD120,
) : SstvImageDecoder {

    enum class PdMode(
        val visCode: Int,
        val label: String,
        val width: Int,
        val height: Int,
        val pixelMs: Double,
    ) {
        PD120(95, "PD120", 640, 496, 0.19),
        PD180(96, "PD180", 640, 496, 0.286),
    }

    companion object {
        const val VIS_PD120 = 95
        const val VIS_PD180 = 96
        private const val SYNC_MS = 20.0
        private const val PORCH_MS = 2.08
    }

    override val width: Int get() = mode.width
    override val height: Int get() = mode.height

    private val ms = (audioRateHz / 1000).coerceAtLeast(1)
    private val syncSamples = (SYNC_MS * ms).roundToInt()
    private val porchEnd = ((SYNC_MS + PORCH_MS) * ms).roundToInt()
    private val segSamples = (mode.width * mode.pixelMs * ms).roundToInt()
    private val groupSamples = porchEnd + 4 * segSamples
    private val crStart = porchEnd + segSamples
    private val cbStart = porchEnd + 2 * segSamples
    private val y1Start = porchEnd + 3 * segSamples

    private var buf = ShortArray(1 shl 16)
    private var size = 0

    override var rowsDecoded = 0
        private set

    override val complete: Boolean get() = rowsDecoded >= height

    override val imageArgb = IntArray(width * height)

    private val rowY = Array(height) { IntArray(width) }
    private val rowCr = Array(height) { IntArray(width) }
    private val rowCb = Array(height) { IntArray(width) }

    override fun push(samples: ShortArray, count: Int): Boolean {
        append(samples, count)
        var produced = false
        while (size >= groupSamples) {
            val offset = findGroupStart()
            if (offset < 0) {
                val keep = groupSamples - 1
                if (size > keep) drop(size - keep)
                break
            }
            if (offset > 0) drop(offset)
            if (size < groupSamples) break
            if (!complete) {
                decodeGroupInto(rowsDecoded)
                rowsDecoded += 2
                produced = true
                if (rowsDecoded >= height) finishColor()
            }
            drop(groupSamples)
        }
        return produced
    }

    override fun reset() {
        size = 0
        rowsDecoded = 0
        imageArgb.fill(0)
        for (r in 0 until height) {
            rowY[r].fill(0)
            rowCr[r].fill(0)
            rowCb[r].fill(0)
        }
    }

    private fun append(samples: ShortArray, count: Int) {
        if (size + count > buf.size) {
            var cap = buf.size
            while (cap < size + count) cap = cap shl 1
            buf = buf.copyOf(cap)
        }
        System.arraycopy(samples, 0, buf, size, count)
        size += count
    }

    private fun drop(n: Int) {
        if (n <= 0) return
        System.arraycopy(buf, n, buf, 0, size - n)
        size -= n
    }

    /**
     * 找组首：锚定 1200→1500 跳变（同步结束→门廊开始），组首 = 跳变点 − 20 ms。
     * 门廊只有 2.08 ms，用 2 ms 窗；两侧都要求单频功率占窗总功率 ≥20%。
     */
    private fun findGroupStart(): Int {
        // 前窗 3 ms（同步有 20 ms，足够）提高 1200/1500 分辨率；
        // 后窗 2 ms 贴住 2.08 ms 门廊，再长就会跨进 Y0。
        val preWin = 3 * ms
        val postWin = 2 * ms
        var p = syncSamples
        while (p + postWin <= size) {
            val pre1200 = SstvToneDsp.powerAt(buf, p - preWin, preWin, 1_200.0, audioRateHz)
            val pre1500 = SstvToneDsp.powerAt(buf, p - preWin, preWin, 1_500.0, audioRateHz)
            if (pre1200 > 3.0 * pre1500 &&
                pre1200 > 0.2 * SstvToneDsp.meanSquareAt(buf, p - preWin, preWin)
            ) {
                val post1500 = SstvToneDsp.powerAt(buf, p, postWin, 1_500.0, audioRateHz)
                val post1200 = SstvToneDsp.powerAt(buf, p, postWin, 1_200.0, audioRateHz)
                if (post1500 > 2.5 * post1200 &&
                    post1500 > 0.2 * SstvToneDsp.meanSquareAt(buf, p, postWin)
                ) {
                    return p - syncSamples
                }
            }
            p += ms
        }
        return -1
    }

    private fun decodeGroupInto(row: Int) {
        val px = segSamples.toDouble() / width
        SstvToneDsp.pixelSeries(
            SstvToneDsp.instantaneousFreq(buf, porchEnd, segSamples, audioRateHz),
            px, width, rowY[row],
        )
        SstvToneDsp.pixelSeries(
            SstvToneDsp.instantaneousFreq(buf, y1Start, segSamples, audioRateHz),
            px, width, rowY[row + 1],
        )
        // PD 组内顺序是 Y0 → Cr → Cb → Y1；两行共享同一组色度。
        SstvToneDsp.pixelSeries(
            SstvToneDsp.instantaneousFreq(buf, crStart, segSamples, audioRateHz),
            px, width, rowCr[row],
        )
        System.arraycopy(rowCr[row], 0, rowCr[row + 1], 0, width)
        SstvToneDsp.pixelSeries(
            SstvToneDsp.instantaneousFreq(buf, cbStart, segSamples, audioRateHz),
            px, width, rowCb[row],
        )
        System.arraycopy(rowCb[row], 0, rowCb[row + 1], 0, width)
        for (r in row..row + 1) {
            val base = r * width
            val y = rowY[r]
            for (p in 0 until width) {
                val v = y[p]
                imageArgb[base + p] = (0xFF shl 24) or (v shl 16) or (v shl 8) or v
            }
        }
    }

    private fun finishColor() {
        val cbDc = median(rowCb) - 128.0
        val crDc = median(rowCr) - 128.0
        for (r in 0 until height) {
            val base = r * width
            for (p in 0 until width) {
                imageArgb[base + p] = SstvToneDsp.ycbcrToArgb(
                    rowY[r][p], rowCb[r][p] - cbDc, rowCr[r][p] - crDc,
                )
            }
        }
    }

    private fun median(rows: Array<IntArray>): Double {
        val values = IntArray(height * width)
        var at = 0
        for (row in rows) {
            System.arraycopy(row, 0, values, at, width)
            at += width
        }
        values.sort()
        val mid = values.size / 2
        return (values[mid - 1] + values[mid]) / 2.0
    }
}
