package com.mbdsdr.spatial.dsp

/**
 * SSTV Robot 72 解码（320×240，72 s）：每行一个同步，Y / Cr / Cb 三段全发。
 *
 * 每行 300 ms：9 ms 1200 Hz 同步 → 1 ms 1500 Hz 门廊 → 96.67 ms 亮度
 * （1500=黑 … 2300=白，320 px）→ 96.67 ms Cr（R-Y）→ 96.67 ms Cb（B-Y）。
 * 与 Robot 36 的差别是色度**不隔行共享**，每行都有完整 Y/Cr/Cb；与桌面
 * 参考 `mbdsdr_ai/sstv_decoder.py::_decode_robot72` 同口径，只是段长按
 * 标称 300 ms 行周期固定，不做录音时基反推（每行重新锚定，不累积）。
 *
 * 行首锚定 **1200 Hz 段起点**（前 3 ms 不是 1200 才认），因为 Robot 72
 * 的同步后门廊只有 1 ms，Robot 36 那种「1200→1500 跳变 + 回退 9 ms」
 * 的窗口会跨进亮度段。色差同样做全帧中值对齐 128 后再 BT.601 转 RGB，
 * 未解满 240 行时 [imageArgb] 只有灰度。
 *
 * 诚实边界：只认 Robot 72（VIS 12）；黑/白电平按 1500/2300 Hz 硬映射，
 * 未做斜率校准；未做时基漂移估计；只有合成编码验证，没有真实 OTA 样本。
 */
class SstvRobot72Decoder(private val audioRateHz: Int = 48_000) : SstvImageDecoder {

    companion object {
        /** SSTV VIS 模式码：12 = Robot 72。 */
        const val VIS_CODE = 12

        const val WIDTH = 320
        const val HEIGHT = 240
    }

    private val ms = (audioRateHz / 1000).coerceAtLeast(1)
    private val lineSamples = 300 * ms
    private val yStart = 10 * ms
    /** 三段等长：Y / Cr / Cb。 */
    private val segSamples = (lineSamples - yStart) / 3
    private val crStart = yStart + segSamples
    private val cbStart = yStart + 2 * segSamples

    private var buf = ShortArray(1 shl 16)
    private var size = 0

    override val width: Int get() = WIDTH
    override val height: Int get() = HEIGHT

    override var rowsDecoded = 0
        private set

    override val complete: Boolean get() = rowsDecoded >= HEIGHT

    override val imageArgb = IntArray(WIDTH * HEIGHT)

    private val rowY = Array(HEIGHT) { IntArray(WIDTH) }
    private val rowCr = Array(HEIGHT) { IntArray(WIDTH) }
    private val rowCb = Array(HEIGHT) { IntArray(WIDTH) }

    override fun push(samples: ShortArray, count: Int): Boolean {
        append(samples, count)
        var produced = false
        while (size >= lineSamples) {
            val offset = findLineStart()
            if (offset < 0) {
                val keep = lineSamples - 1
                if (size > keep) drop(size - keep)
                break
            }
            if (offset > 0) drop(offset)
            if (size < lineSamples) break
            if (!complete) {
                decodeRowInto(rowsDecoded)
                rowsDecoded++
                produced = true
                if (rowsDecoded == HEIGHT) finishColor()
            }
            drop(lineSamples)
        }
        return produced
    }

    override fun reset() {
        size = 0
        rowsDecoded = 0
        imageArgb.fill(0)
        for (r in 0 until HEIGHT) {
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
     * 找行首：扫 **1200 Hz 段的起点**，要求前 3 ms 不是 1200（排除锁进
     * 长 1200 中段）且单频功率占窗总功率 20% 以上（挡宽带噪声）。
     * 找不到返回 -1。
     */
    private fun findLineStart(): Int {
        val win = 3 * ms
        var p = 0
        while (p + win <= size) {
            val p1200 = SstvToneDsp.powerAt(buf, p, win, 1_200.0, audioRateHz)
            val p1500 = SstvToneDsp.powerAt(buf, p, win, 1_500.0, audioRateHz)
            val p1900 = SstvToneDsp.powerAt(buf, p, win, 1_900.0, audioRateHz)
            if (p1200 > 3.0 * maxOf(p1500, p1900) &&
                p1200 > 0.2 * SstvToneDsp.meanSquareAt(buf, p, win)
            ) {
                if (p < win) return p
                val before = SstvToneDsp.powerAt(buf, p - win, win, 1_200.0, audioRateHz)
                if (before < 0.5 * p1200) return p
            }
            p += ms
        }
        return -1
    }

    private fun decodeRowInto(row: Int) {
        val yFreq = SstvToneDsp.instantaneousFreq(buf, yStart, segSamples, audioRateHz)
        val y = rowY[row]
        SstvToneDsp.pixelSeries(yFreq, segSamples.toDouble() / WIDTH, WIDTH, y)
        val base = row * WIDTH
        for (p in 0 until WIDTH) {
            val v = y[p]
            imageArgb[base + p] = (0xFF shl 24) or (v shl 16) or (v shl 8) or v
        }
        val crFreq = SstvToneDsp.instantaneousFreq(buf, crStart, segSamples, audioRateHz)
        SstvToneDsp.pixelSeries(crFreq, segSamples.toDouble() / WIDTH, WIDTH, rowCr[row])
        val cbFreq = SstvToneDsp.instantaneousFreq(buf, cbStart, segSamples, audioRateHz)
        SstvToneDsp.pixelSeries(cbFreq, segSamples.toDouble() / WIDTH, WIDTH, rowCb[row])
    }

    /** 全帧色差中值对齐 128，再 BT.601 合成彩色（与 Robot 36 同口径）。 */
    private fun finishColor() {
        val cbDc = median(rowCb) - 128.0
        val crDc = median(rowCr) - 128.0
        for (r in 0 until HEIGHT) {
            val base = r * WIDTH
            for (p in 0 until WIDTH) {
                imageArgb[base + p] = SstvToneDsp.ycbcrToArgb(
                    rowY[r][p], rowCb[r][p] - cbDc, rowCr[r][p] - crDc,
                )
            }
        }
    }

    private fun median(rows: Array<IntArray>): Double {
        val values = IntArray(HEIGHT * WIDTH)
        var at = 0
        for (row in rows) {
            System.arraycopy(row, 0, values, at, WIDTH)
            at += WIDTH
        }
        values.sort()
        val mid = values.size / 2
        return (values[mid - 1] + values[mid]) / 2.0
    }
}
