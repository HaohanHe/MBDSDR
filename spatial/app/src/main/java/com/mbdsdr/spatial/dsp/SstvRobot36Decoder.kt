package com.mbdsdr.spatial.dsp

/**
 * SSTV Robot 36 解码：亮度 Y 逐行输出 + 解满 240 行后按 Cb/Cr 合成彩色。
 *
 * 每行 150 ms：9 ms 1200 Hz 同步 → 3 ms 1500 Hz 门廊 → 88 ms 亮度
 * （1500=黑 … 2300=白，320 px）→ 4.5 ms 分隔 → 1.5 ms 门廊 → 44 ms 色度
 * （320 px，奇数行 Cb、偶数行 Cr）。与桌面参考实现
 * `mbdsdr_ai/sstv_decoder.py` 的 `_decode_robot36(per_line)` 同口径：
 *
 * * 逐样点过零插值估瞬时频率，再按像素时钟取 ±40% 像素窗均值；
 * * 偶数行用本行 Cb、下一行 Cr；奇数行用本行 Cr、上一行 Cb；
 * * 全帧色差中值对齐 128（真实录音常带频偏/削波，整幅偏色），再做
 *   BT.601 全范围 YCbCr→RGB。
 *
 * 未解满 240 行时 [imageArgb] 只有灰度（色度配对与全帧直流要先收齐），
 * 解满那一次才把整幅替换成彩色。找行首锚定 1200→1500 跳变，详见
 * [findLineStart]。
 *
 * 诚实边界：只认 Robot 36（VIS 8）逐行式；黑/白电平按 1500/2300 Hz
 * 硬映射，未做斜率校准；色度 4.5 ms 分隔/1.5 ms 门廊按标准时序，未做
 * 时基漂移估计；只有合成编码验证，未接真实 SSTV 空中信号。
 */
class SstvRobot36Decoder(private val audioRateHz: Int = 48_000) : SstvImageDecoder {

    companion object {
        /** SSTV VIS 模式码：8 = Robot 36。 */
        const val VIS_CODE = 8

        const val WIDTH = 320
        const val HEIGHT = 240
        /** 色度前分隔 4.5 ms + 门廊 1.5 ms。 */
        private const val CHROMA_GAP_MS = 6
    }

    private val ms = (audioRateHz / 1000).coerceAtLeast(1)
    private val lineSamples = 150 * ms
    private val syncEnd = 9 * ms
    private val porchEnd = 12 * ms
    private val yEnd = 100 * ms
    private val uvStart = yEnd + CHROMA_GAP_MS * ms
    private val uvEnd = 150 * ms

    private var buf = ShortArray(1 shl 16)
    private var size = 0

    override val width: Int get() = WIDTH
    override val height: Int get() = HEIGHT

    /** 已解出的行数（0..240）。 */
    override var rowsDecoded = 0
        private set

    /** 240 行全部解完；之后 [imageArgb] 是彩色。 */
    override val complete: Boolean get() = rowsDecoded >= HEIGHT

    /** 320×240 ARGB：解满前是灰度，解满后是彩色；未解到的行为 0（透明）。 */
    override val imageArgb = IntArray(WIDTH * HEIGHT)

    // 逐行缓存亮度与色度原始值（0..255），供解满后统一做色度直流恢复。
    private val rowY = Array(HEIGHT) { IntArray(WIDTH) }
    private val rowUv = Array(HEIGHT) { IntArray(WIDTH) }

    /**
     * 追加 PCM；返回本次是否新解出至少一行。跨块状态保留，允许任意分块。
     * 识别不到同步时丢弃多余历史，只保留不到一行的尾部继续等。
     */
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
            rowUv[r].fill(0)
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
     * 找行首：**锚定 1200 Hz → 1500 Hz 的跳变**（同步结束→门廊开始），
     * 行首 = 跳变点 − 9 ms。
     *
     * 不找「一段 1200 的开头」，是因为 VIS 停止位也是 1200：若从长 1200
     * 段的中间起算，会锁早几毫秒、把第一行的亮度采样整体前移。
     * 跳变是唯一的，锁点误差不超过 1 ms。
     *
     * 三重条件，缺一不可：
     * 1. 跳变前 3 ms 里 1200 压过 1500；
     * 2. 跳变后 3 ms 里 1500 压过 1200；
     * 3. 两个窗里的单频功率都占该窗总功率 20% 以上（纯单音约 50%）。
     * 第 3 条是给宽带噪声兜底的：白噪里某个 bin 偶然是另一个的 3 倍很常见，
     * 但它只占总功率的万分之几，冒充不了 SSTV 的连续单音。
     */
    private fun findLineStart(): Int {
        val win = 3 * ms
        var p = syncEnd
        while (p + win <= size) {
            val pre1200 = SstvToneDsp.powerAt(buf, p - win, win, 1_200.0, audioRateHz)
            val pre1500 = SstvToneDsp.powerAt(buf, p - win, win, 1_500.0, audioRateHz)
            if (pre1200 > 3.0 * pre1500 &&
                pre1200 > 0.2 * SstvToneDsp.meanSquareAt(buf, p - win, win)
            ) {
                val post1500 = SstvToneDsp.powerAt(buf, p, win, 1_500.0, audioRateHz)
                val post1200 = SstvToneDsp.powerAt(buf, p, win, 1_200.0, audioRateHz)
                if (post1500 > 2.5 * post1200 &&
                    post1500 > 0.2 * SstvToneDsp.meanSquareAt(buf, p, win)
                ) {
                    return p - syncEnd
                }
            }
            p += ms
        }
        return -1
    }

    /** 解一行：亮度写 [imageArgb]（灰度，先给预览），亮度/色度存行缓存。 */
    private fun decodeRowInto(row: Int) {
        val yFreq = SstvToneDsp.instantaneousFreq(
            buf, porchEnd, yEnd - porchEnd, audioRateHz,
        )
        val y = rowY[row]
        SstvToneDsp.pixelSeries(yFreq, (yEnd - porchEnd).toDouble() / WIDTH, WIDTH, y)
        val base = row * WIDTH
        for (p in 0 until WIDTH) {
            val v = y[p]
            imageArgb[base + p] = (0xFF shl 24) or (v shl 16) or (v shl 8) or v
        }
        val uvFreq = SstvToneDsp.instantaneousFreq(
            buf, uvStart, uvEnd - uvStart, audioRateHz,
        )
        SstvToneDsp.pixelSeries(uvFreq, (uvEnd - uvStart).toDouble() / WIDTH, WIDTH, rowUv[row])
    }

    /**
     * 全帧色度直流恢复 + 彩色合成（与桌面参考实现同口径）：
     * 偶数行是 Cb、奇数行是 Cr；每行缺的那一路取相邻行。先按全帧中值
     * 把 Cb/Cr 对齐到 128（自然图像色差中值本应近中性），再 BT.601 转 RGB。
     */
    private fun finishColor() {
        val cbDc = medianEven() - 128.0
        val crDc = medianOdd() - 128.0
        for (r in 0 until HEIGHT) {
            val cbRow = if (r % 2 == 0) rowUv[r] else rowUv[(r - 1).coerceAtLeast(0)]
            val crRow = if (r % 2 == 0) rowUv[(r + 1).coerceAtMost(HEIGHT - 1)] else rowUv[r]
            val base = r * WIDTH
            for (p in 0 until WIDTH) {
                imageArgb[base + p] = SstvToneDsp.ycbcrToArgb(
                    rowY[r][p], cbRow[p] - cbDc, crRow[p] - crDc,
                )
            }
        }
    }

    private fun medianEven(): Double = medianOfEvenOdd(even = true)

    private fun medianOdd(): Double = medianOfEvenOdd(even = false)

    private fun medianOfEvenOdd(even: Boolean): Double {
        var count = 0
        for (r in 0 until HEIGHT) if ((r % 2 == 0) == even) count += WIDTH
        val values = IntArray(count)
        var at = 0
        for (r in 0 until HEIGHT) {
            if ((r % 2 == 0) != even) continue
            System.arraycopy(rowUv[r], 0, values, at, WIDTH)
            at += WIDTH
        }
        values.sort()
        val mid = values.size / 2
        return (values[mid - 1] + values[mid]) / 2.0
    }
}
