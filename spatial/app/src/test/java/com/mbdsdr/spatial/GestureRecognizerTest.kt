package com.mbdsdr.spatial

import com.mbdsdr.spatial.gesture.Gesture
import com.mbdsdr.spatial.gesture.GestureEvent
import com.mbdsdr.spatial.gesture.GestureRecognizer
import com.mbdsdr.spatial.gesture.HandSample
import com.mbdsdr.spatial.gesture.Vec3
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 手势状态机（M7.3 / spec §8.3）的纯 JVM 行为用例。
 *
 * 全部用构造的采样序列驱动，tMs 自增，不读系统时钟、不依赖 PICO SDK。
 */
class GestureRecognizerTest {

    @Test
    fun pointHoldsForPointHoldMsAndFiresOnce() {
        val recognizer = GestureRecognizer()
        val events = mutableListOf<GestureEvent>()
        var t = 0L
        while (t <= 2_000L) {
            recognizer.onSample(sample(t, pointing = true))?.let { events += it }
            if (t == 300L) {
                // 300 ms 仍在 400 ms 停留阈值内
                assertTrue(events.isEmpty())
            }
            if (t == 450L) {
                // 450 ms 时已过阈值，且只有一次
                assertEquals(1, events.size)
                assertEquals(Gesture.POINT, events[0].gesture)
            }
            t += 50L
        }
        // 阈值判定用「≥」：第一个达到 400 ms 的采样帧触发；之后持续 pointing 不再触发
        assertEquals(listOf(GestureEvent(Gesture.POINT, 400L)), events)
    }

    @Test
    fun pointRearmsOnlyAfterEnoughRelease() {
        val recognizer = GestureRecognizer()

        // 0–400 ms 连续指向：触发一次
        val events = mutableListOf<GestureEvent>()
        var t = 0L
        while (t <= 400L) {
            recognizer.onSample(sample(t, pointing = true))?.let { events += it }
            t += 50L
        }
        assertEquals(1, events.size)

        // 只释放 50 ms（450 为 false，500 恢复 true），再保持到 2000 ms：不重新触发
        events.clear()
        assertNull(recognizer.onSample(sample(450L, pointing = false)))
        assertNull(recognizer.onSample(sample(500L, pointing = true)))
        t = 550L
        while (t <= 2_000L) {
            recognizer.onSample(sample(t, pointing = true))?.let { events += it }
            t += 50L
        }
        assertTrue(events.isEmpty())

        // 释放 150 ms（2100–2200 为 false，2250 恢复）：重新武装，需再累计 400 ms
        assertNull(recognizer.onSample(sample(2_100L, pointing = false)))
        assertNull(recognizer.onSample(sample(2_150L, pointing = false)))
        assertNull(recognizer.onSample(sample(2_200L, pointing = false)))
        assertNull(recognizer.onSample(sample(2_250L, pointing = true)))
        t = 2_300L
        while (t <= 2_600L) {
            assertNull(recognizer.onSample(sample(t, pointing = true)))
            t += 50L
        }
        val event = recognizer.onSample(sample(2_650L, pointing = true))
        assertEquals(Gesture.POINT, event?.gesture)
        assertEquals(2_650L, event?.tMs)
    }

    @Test
    fun pinchDebouncesAndIgnoresShortJitter() {
        // 两次上升沿间隔 300 ms：去抖窗 500 ms 内，只算 1 次
        val close = GestureRecognizer()
        val closeEvents = mutableListOf<GestureEvent>()
        close.onSample(sample(0L))
        close.onSample(sample(50L, pinching = true))?.let { closeEvents += it }
        close.onSample(sample(100L))
        close.onSample(sample(350L, pinching = true))?.let { closeEvents += it }
        close.onSample(sample(650L))
        assertEquals(1, closeEvents.size)
        assertEquals(Gesture.PINCH, closeEvents[0].gesture)

        // 两次上升沿间隔 600 ms：两次都算
        val far = GestureRecognizer()
        val farEvents = mutableListOf<GestureEvent>()
        far.onSample(sample(0L))
        far.onSample(sample(50L, pinching = true))?.let { farEvents += it }
        far.onSample(sample(100L))
        far.onSample(sample(650L, pinching = true))?.let { farEvents += it }
        far.onSample(sample(700L))
        assertEquals(2, farEvents.size)
        assertEquals(listOf(50L, 650L), farEvents.map { it.tMs })

        // 300 ms 内 true→false→true：视为同一次抖动，不产生第二个上升沿
        val jitter = GestureRecognizer()
        val jitterEvents = mutableListOf<GestureEvent>()
        jitter.onSample(sample(0L))
        jitter.onSample(sample(50L, pinching = true))?.let { jitterEvents += it }
        jitter.onSample(sample(150L))
        jitter.onSample(sample(300L, pinching = true))?.let { jitterEvents += it }
        jitter.onSample(sample(400L))
        assertEquals(1, jitterEvents.size)
    }

    @Test
    fun openPalmNeedsEdgeAndYieldsToPinchOnSameFrame() {
        // 纯掌面上升沿：只触发一次
        val palm = GestureRecognizer()
        val palmEvents = mutableListOf<GestureEvent>()
        assertNull(palm.onSample(sample(0L, facing = false)))
        palm.onSample(sample(50L, facing = true))?.let { palmEvents += it }
        assertNull(palm.onSample(sample(100L, facing = true)))
        assertNull(palm.onSample(sample(150L, facing = true)))
        assertEquals(listOf(GestureEvent(Gesture.OPEN_PALM, 50L)), palmEvents)

        // 同帧 pinchingRaw=true：PINCH 优先，掌面上升沿被消费（不延后补发）
        val both = GestureRecognizer()
        assertNull(both.onSample(sample(0L, facing = false, pinching = false)))
        assertEquals(Gesture.PINCH, both.onSample(sample(50L, facing = true, pinching = true))?.gesture)
        assertNull(both.onSample(sample(100L, facing = true, pinching = true)))
        assertNull(both.onSample(sample(150L, facing = false, pinching = false)))
        // 边沿跟踪没被破坏：再次张开手掌仍能拿到 OPEN_PALM
        assertEquals(Gesture.OPEN_PALM, both.onSample(sample(200L, facing = true, pinching = false))?.gesture)
    }

    @Test
    fun swipeNeedsReversalsInsideWindow() {
        val recognizer = GestureRecognizer(swipeWindowMs = 1000)
        val events = mutableListOf<GestureEvent>()

        // 0.5 → 0.3 → 0.45 → 0.2（间隔 200 ms）：两次反转、跨度 0.3，最后一次向左
        assertNull(recognizer.onSample(sample(0L, x = 0.5f)))
        assertNull(recognizer.onSample(sample(200L, x = 0.3f)))
        assertNull(recognizer.onSample(sample(400L, x = 0.45f)))
        recognizer.onSample(sample(600L, x = 0.2f))?.let { events += it }
        assertEquals(listOf(GestureEvent(Gesture.SWIPE_LEFT, 600L)), events)

        // 反向序列 0.2 → 0.5 → 0.3 → 0.6：最后一次向右
        events.clear()
        assertNull(recognizer.onSample(sample(800L, x = 0.2f)))
        assertNull(recognizer.onSample(sample(1_000L, x = 0.5f)))
        assertNull(recognizer.onSample(sample(1_200L, x = 0.3f)))
        recognizer.onSample(sample(1_400L, x = 0.6f))?.let { events += it }
        assertEquals(listOf(GestureEvent(Gesture.SWIPE_RIGHT, 1_400L)), events)

        // 采样间隔超出窗口的慢速变化：窗口内凑不出两次反转，一律 null
        events.clear()
        val slow = listOf(1_600L to 0.5f, 2_800L to 0.15f, 4_000L to 0.6f, 5_200L to 0.1f)
        for ((t, x) in slow) {
            recognizer.onSample(sample(t, x = x))?.let { events += it }
        }
        assertTrue(events.isEmpty())
    }

    @Test
    fun shortTrackingLossKeepsHoldAndLongLossResetsIt() {
        // 丢失 900 ms（< lostGraceMs）：不产生事件，停留累计暂停但不清零
        val short = GestureRecognizer()
        var t = 0L
        while (t <= 300L) {
            assertNull(short.onSample(sample(t, pointing = true)))
            t += 100L
        }
        t = 400L
        while (t <= 1_200L) {
            assertNull(short.onSample(sample(t, inView = false, pointing = true)))
            t += 100L
        }
        // 回来的第一帧不计入累计：累计仍是 300 ms，还不该触发
        assertNull(short.onSample(sample(1_300L, pointing = true)))
        // 补满剩余 100 ms 后触发：证明短暂丢失没有把停留清零
        val afterShort = short.onSample(sample(1_400L, pointing = true))
        assertEquals(Gesture.POINT, afterShort?.gesture)

        // 丢失 1200 ms（> lostGraceMs）：停留清零，回来后必须重新累计满 400 ms
        val long = GestureRecognizer()
        t = 0L
        while (t <= 300L) {
            assertNull(long.onSample(sample(t, pointing = true)))
            t += 100L
        }
        t = 400L
        while (t <= 1_600L) {
            assertNull(long.onSample(sample(t, inView = false, pointing = true)))
            t += 100L
        }
        assertNull(long.onSample(sample(1_700L, pointing = true)))
        assertNull(long.onSample(sample(1_800L, pointing = true)))
        assertNull(long.onSample(sample(1_900L, pointing = true)))
        assertNull(long.onSample(sample(2_000L, pointing = true)))
        val afterLong = long.onSample(sample(2_100L, pointing = true))
        assertEquals(Gesture.POINT, afterLong?.gesture)
        assertEquals(2_100L, afterLong?.tMs)
    }

    @Test
    fun prayerHoldsThenRearmsAfterRelease() {
        val recognizer = GestureRecognizer()
        val events = mutableListOf<GestureEvent>()

        // 250 ms 还不到 300 ms 阈值
        var t = 0L
        while (t <= 250L) {
            assertNull(recognizer.onSample(sample(t, bothClose = true)))
            t += 50L
        }
        // 到 350 ms 时阈值已满足，且只触发一次
        recognizer.onSample(sample(300L, bothClose = true))?.let { events += it }
        recognizer.onSample(sample(350L, bothClose = true))?.let { events += it }
        assertEquals(listOf(GestureEvent(Gesture.PRAYER, 300L)), events)

        // 释放（false）后重新武装，再合手仍能触发
        events.clear()
        assertNull(recognizer.onSample(sample(400L, bothClose = false)))
        t = 450L
        while (t <= 750L) {
            recognizer.onSample(sample(t, bothClose = true))?.let { events += it }
            t += 50L
        }
        assertEquals(listOf(GestureEvent(Gesture.PRAYER, 750L)), events)
    }

    /** 构造一帧采样：手是否在视野由 [inView] 决定，x 用来驱动滑动判定。 */
    private fun sample(
        t: Long,
        x: Float = 0f,
        inView: Boolean = true,
        pointing: Boolean = false,
        pinching: Boolean = false,
        facing: Boolean = false,
        bothClose: Boolean = false,
    ) = HandSample(
        tMs = t,
        indexTip = if (inView) Vec3(x, 0.10f, 0f) else null,
        thumbTip = if (inView) Vec3(x, 0f, 0f) else null,
        palm = if (inView) Vec3(x, 0f, 0f) else null,
        pointing = pointing,
        pinchingRaw = pinching,
        palmFacingCamera = facing,
        bothPalmsClose = bothClose,
    )
}
