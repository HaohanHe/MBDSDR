package com.mbdsdr.spatial.gesture

/**
 * 手势状态机专用的三维向量。
 *
 * 刻意不依赖 PICO Spatial SDK 的 Vector3：识别器是纯 Kotlin（无 Android import、
 * 无系统时钟、无随机数），挥手只看 palm.x 的相对变化，因此整套逻辑可以在 JVM
 * 单测里用构造的采样序列完整回放。
 */
data class Vec3(val x: Float, val y: Float, val z: Float)

/** spec §8.3 手势语义表；[NONE] 只作为内部「没有手势」的中间值，不会进事件。 */
enum class Gesture { NONE, POINT, PINCH, OPEN_PALM, SWIPE_LEFT, SWIPE_RIGHT, PRAYER }

/**
 * 一帧手部采样（输入下限按 30 Hz 设计）。
 *
 * - 手在视野的唯一判据是 [palm] 非空；[indexTip]/[thumbTip] 缺失不影响判定。
 * - [pointing]/[pinchingRaw]/[palmFacingCamera]/[bothPalmsClose] 是上游检测器的
 *   原始结论，允许抖动和误报；抗抖动一律由本状态机负责，采样端不需要预处理。
 */
data class HandSample(
    val tMs: Long,
    val indexTip: Vec3?,
    val thumbTip: Vec3?,
    val palm: Vec3?,
    val pointing: Boolean,
    val pinchingRaw: Boolean,
    val palmFacingCamera: Boolean,
    val bothPalmsClose: Boolean = false,
)

/** 一次手势事件；[tMs] 是触发帧的采样时间，不是系统时钟。 */
data class GestureEvent(val gesture: Gesture, val tMs: Long)

/**
 * 手势状态机（M7.3，对应 spec §8.3 手势语义表与判据 23）。
 *
 * 硬规则：
 * - 手在视野 = `palm != null`。手不在视野超过 [lostGraceMs] 才清空全部持续态
 *   （指向停留、捧合停留、滑动历史、边沿基线）；不足 [lostGraceMs] 的短暂中断
 *   只暂停累计，不清空——对应「手势丢失 1 s 内不得清空已锁定目标」。
 * - [Gesture.POINT]：pointing 连续为 true 且手在视野的累计时长达 [pointHoldMs]
 *   才触发一次；持续 pointing 不重复触发。重新武装需要 pointing 连续为 false
 *   达 100 ms，或手丢失超过 [lostGraceMs]。
 * - [Gesture.PINCH]：视 pinchingRaw 的上升沿，且距上一次 PINCH ≥ [pinchDebounceMs]。
 *   200 ms 内的 true→false→true 视为同一次抖动，不产生新的上升沿。
 * - [Gesture.OPEN_PALM]：palmFacingCamera 上升沿且 palm 非空；同一帧 pinchingRaw
 *   为 true 时 PINCH 优先，掌面上升沿被消费掉（不会延后补发）。
 * - [Gesture.SWIPE_LEFT]/[Gesture.SWIPE_RIGHT]：只看 palm.x，在 [swipeWindowMs]
 *   内方向反转 ≥2 次且跨度 > 0.15 才触发，方向取最后一次移动；触发后清空历史。
 * - [Gesture.PRAYER]：bothPalmsClose 连续 true 达 [prayerHoldMs] 触发一次，
 *   释放（false）后重新武装。
 *
 * 实现约束：所有状态推进只依赖传入的 [HandSample.tMs]；每帧最多返回一个事件
 * （优先级 PINCH > OPEN_PALM > SWIPE > PRAYER > POINT）；热路径不分配对象
 * （滑动历史用预分配环形缓冲），负担与窗口内样本数成正比、上界为固定容量。
 */
class GestureRecognizer(
    val pointHoldMs: Long = 400,
    val pinchDebounceMs: Long = 500,
    val swipeWindowMs: Long = 1000,
    val lostGraceMs: Long = 1000,
    val prayerHoldMs: Long = 300,
) {
    // ---- 视野与时间基准 ----
    /** 最近一次手在视野的采样时刻；null 表示还没见过手。 */
    private var lastSeenMs: Long? = null
    /** 上一帧采样时刻，用来算帧间隔（只用于累计停留时长）。 */
    private var lastSampleMs: Long? = null
    private var prevInView = false
    private var prevPointing = false
    /** 首帧或丢失超时后需要重建边沿基线，避免「手回来瞬间」被当成新手势。 */
    private var needsBaseline = true

    // ---- POINT ----
    /** 在视野内且 pointing 为 true 的累计时长。 */
    private var pointHeldMs = 0L
    private var pointLatched = false
    /** pointing 开始连续为 false 的时刻；重新武装的计时锚点。 */
    private var pointReleaseSinceMs: Long? = null

    // ---- PINCH ----
    private var prevPinching = false
    /** 上一次 pinchingRaw 下降沿的时刻，用于识别 200 ms 内的抖动重按。 */
    private var pinchReleaseMs: Long? = null
    private var lastPinchEventMs: Long? = null

    // ---- OPEN_PALM ----
    private var prevPalmFacing = false

    // ---- SWIPE（环形缓冲：预分配，无每帧分配）----
    private val swipeTs = LongArray(SWIPE_CAPACITY)
    private val swipeXs = FloatArray(SWIPE_CAPACITY)
    private var swipeHead = 0
    private var swipeSize = 0

    // ---- PRAYER ----
    private var prevBothClose = false
    private var prayerHeldMs = 0L
    private var prayerLatched = false

    /** 喂入一帧采样；返回本帧产生的至多一个事件（没有则 null）。 */
    fun onSample(s: HandSample): GestureEvent? {
        val now = s.tMs
        val palm = s.palm

        if (palm == null) {
            // 手不在视野：宽限期内只是暂停累计；超时才把持续态全部清零。
            val seen = lastSeenMs
            if (seen == null || now - seen > lostGraceMs) clearPersistentState()
            lastSampleMs = now
            prevInView = false
            return null
        }

        lastSeenMs = now
        val dtMs = lastSampleMs?.let { (now - it).coerceIn(0L, MAX_STEP_MS) } ?: 0L

        if (needsBaseline) {
            // 首帧 / 追踪丢失后回来的第一帧：只重建边沿基线，不判手势。
            // 否则「手回来时恰好掌面朝相机 / 恰好捏着」会立刻误触开关类手势。
            needsBaseline = false
            prevPinching = s.pinchingRaw
            prevPalmFacing = s.palmFacingCamera
            prevBothClose = s.bothPalmsClose
            prevPointing = s.pointing
            // 这一帧仍是有效的位置样本：作为新一轮滑动历史的起点
            appendSwipe(now, palm.x)
            prevInView = true
            lastSampleMs = now
            return null
        }

        var event: GestureEvent? = null

        // 1) PINCH：确认语义，优先级最高（spec：误触需两次间距 > 0.5 s）。
        val pinching = s.pinchingRaw
        if (pinching && !prevPinching) {
            val releasedAt = pinchReleaseMs
            val jitter = releasedAt != null && now - releasedAt <= PINCH_JITTER_MS
            pinchReleaseMs = null
            if (!jitter) {
                val lastPinch = lastPinchEventMs
                if (lastPinch == null || now - lastPinch >= pinchDebounceMs) {
                    lastPinchEventMs = now
                    event = GestureEvent(Gesture.PINCH, now)
                }
            }
        } else if (!pinching && prevPinching) {
            pinchReleaseMs = now
        }
        prevPinching = pinching

        // 2) OPEN_PALM：掌面上升沿。同帧有 PINCH 时只吞掉边沿、不发事件。
        val facing = s.palmFacingCamera
        if (facing && !prevPalmFacing && event == null) {
            event = GestureEvent(Gesture.OPEN_PALM, now)
        }
        prevPalmFacing = facing

        // 3) SWIPE：窗口内的往返（只看 palm.x）。
        appendSwipe(now, palm.x)
        val swipe = evaluateSwipe(now)
        if (swipe != Gesture.NONE && event == null) {
            event = GestureEvent(swipe, now)
        }

        // 4) PRAYER：双手捧合停留。
        if (!s.bothPalmsClose) {
            prayerHeldMs = 0L
            prayerLatched = false
        } else if (!prayerLatched) {
            if (prevBothClose && prevInView) prayerHeldMs += dtMs
            if (prayerHeldMs >= prayerHoldMs) {
                prayerLatched = true
                if (event == null) event = GestureEvent(Gesture.PRAYER, now)
            }
        }
        prevBothClose = s.bothPalmsClose

        // 5) POINT：停留达阈值触发一次，之后靠释放或丢失重新武装。
        if (!s.pointing) {
            if (pointReleaseSinceMs == null) pointReleaseSinceMs = now
            // 「连续为 true」：一帧 false 就打断累计。
            pointHeldMs = 0L
        } else {
            val releasedAt = pointReleaseSinceMs
            if (pointLatched && releasedAt != null && now - releasedAt >= POINT_REARM_MS) {
                // 释放够久：重新武装，本帧不累计（不能把释放时长算进停留）。
                pointLatched = false
                pointHeldMs = 0L
            }
            if (!pointLatched) {
                if (prevPointing && prevInView) pointHeldMs += dtMs
                if (pointHeldMs >= pointHoldMs) {
                    pointLatched = true
                    if (event == null) event = GestureEvent(Gesture.POINT, now)
                }
            }
            pointReleaseSinceMs = null
        }

        prevInView = true
        prevPointing = s.pointing
        lastSampleMs = now
        return event
    }

    /** 把当前 palm.x 追加进滑动历史（超过容量时丢最旧的一帧）。 */
    private fun appendSwipe(tMs: Long, x: Float) {
        if (swipeSize == SWIPE_CAPACITY) {
            swipeHead = (swipeHead + 1) % SWIPE_CAPACITY
            swipeSize--
        }
        val idx = (swipeHead + swipeSize) % SWIPE_CAPACITY
        swipeTs[idx] = tMs
        swipeXs[idx] = x
        swipeSize++
    }

    /**
     * 在 [swipeWindowMs] 窗口内判定挥手。
     *
     * 先丢掉窗口外的样本，再数相邻样本的方向反转次数与 x 跨度；反转 ≥2 且跨度
     * > 0.15 才认，方向取最后一次移动（x 减小 = 左，增大 = 右）。触发即清空历史，
     * 保证「1 s 内只触发一次」。扫描上界是固定容量，所以仍是 O(1)/帧且不分配。
     */
    private fun evaluateSwipe(now: Long): Gesture {
        while (swipeSize > 0 && now - swipeTs[swipeHead] > swipeWindowMs) {
            swipeHead = (swipeHead + 1) % SWIPE_CAPACITY
            swipeSize--
        }
        if (swipeSize < 3) return Gesture.NONE

        var minX = swipeXs[swipeHead]
        var maxX = minX
        var prevX = minX
        var lastDir = 0
        var reversals = 0
        for (i in 1 until swipeSize) {
            val x = swipeXs[(swipeHead + i) % SWIPE_CAPACITY]
            if (x < minX) minX = x
            if (x > maxX) maxX = x
            val dx = x - prevX
            val dir = when {
                dx > SWIPE_DEADBAND -> 1
                dx < -SWIPE_DEADBAND -> -1
                else -> 0
            }
            if (dir != 0) {
                if (lastDir != 0 && dir != lastDir) reversals++
                lastDir = dir
            }
            prevX = x
        }
        if (reversals >= 2 && maxX - minX > SWIPE_MIN_SPAN) {
            clearSwipe()
            return if (lastDir < 0) Gesture.SWIPE_LEFT else Gesture.SWIPE_RIGHT
        }
        return Gesture.NONE
    }

    private fun clearSwipe() {
        swipeHead = 0
        swipeSize = 0
    }

    /** 追踪丢失超时：所有持续态（停留、边沿基线、滑动历史）全部清零。 */
    private fun clearPersistentState() {
        pointHeldMs = 0L
        pointLatched = false
        pointReleaseSinceMs = null
        prevPointing = false
        prevPinching = false
        prevPalmFacing = false
        pinchReleaseMs = null
        clearSwipe()
        prayerHeldMs = 0L
        prayerLatched = false
        prevBothClose = false
        needsBaseline = true
    }

    private companion object {
        /** 指向重新武装：pointing 必须连续为 false 达到该时长。 */
        const val POINT_REARM_MS = 100L

        /** 捏合抖动窗：true→false→true 落在该窗内视为同一次捏合。 */
        const val PINCH_JITTER_MS = 200L

        /** 挥手方向死区：小于该位移不算一次移动，滤掉掌心微抖。 */
        const val SWIPE_DEADBAND = 0.01f

        /** 挥手最小跨度（spec：跨度 > 0.15）。 */
        const val SWIPE_MIN_SPAN = 0.15f

        /** 滑动环形缓冲容量：覆盖 1 s 窗口 @100 Hz。 */
        const val SWIPE_CAPACITY = 128

        /** 单帧最大推进步长：丢帧时不让停留计时被一次性补满。 */
        const val MAX_STEP_MS = 100L
    }
}
