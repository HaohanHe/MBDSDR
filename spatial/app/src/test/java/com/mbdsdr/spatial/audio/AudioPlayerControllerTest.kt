package com.mbdsdr.spatial.audio

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AudioPlayerControllerTest {
    @Test
    fun earlyCompletionIsFailureRatherThanSuccess() {
        val fake = FakePlayer(durationMs = 1_000, positionMs = 0)
        val controller = AudioPlayerController { fake }
        var outcome: String? = "not called"

        assertTrue(controller.play({}) { outcome = it })
        fake.complete()

        assertEquals("播放未完整消费：位置 0ms 未达到时长 1000ms", outcome)
        assertEquals(1, fake.releases)
    }

    @Test
    fun releaseFailureIsUnknownAndBlocksNewPlayUntilStopRetry() {
        val fake = FakePlayer()
        fake.releaseFailure = IllegalStateException("release failed")
        var creations = 0
        val controller = AudioPlayerController {
            creations += 1
            fake
        }
        assertTrue(controller.play({}) {})

        val result = controller.stop()

        assertTrue(result is StopResult.Unknown)
        assertFalse(controller.canStart)
        assertTrue(controller.lastError!!.contains("release failed"))
        assertFalse(controller.play({}) {})
        assertEquals(1, creations)
        fake.releaseFailure = null
        assertEquals(StopResult.Confirmed, controller.stop())
        assertTrue(controller.canStart)
        assertTrue(controller.play({}) {})
        assertEquals(2, creations)
    }

    @Test
    fun completionAtReportedDurationSucceeds() {
        val fake = FakePlayer(durationMs = 1_000, positionMs = 1_000)
        val controller = AudioPlayerController { fake }
        var outcome: String? = "not called"

        assertTrue(controller.play({}) { outcome = it })
        fake.complete()

        assertEquals(null, outcome)
        assertTrue(controller.canStart)
        assertEquals(1, fake.releases)
    }

    @Test
    fun missingDurationRefusesToStartPlayback() {
        val fake = FakePlayer(durationMs = 0)
        val controller = AudioPlayerController { fake }

        assertFalse(controller.play({}) {})
        assertEquals(0, fake.starts)
        assertTrue(controller.lastError!!.contains("无法获得有效音频时长"))
        assertTrue(controller.canStart)
    }

    @Test
    fun resetFailureDoesNotMaskSuccessfulRelease() {
        val fake = FakePlayer()
        fake.resetFailure = IllegalStateException("reset failed")
        val controller = AudioPlayerController { fake }
        assertTrue(controller.play({}) {})

        assertEquals(StopResult.Confirmed, controller.stop())
        assertTrue(controller.canStart)
        assertEquals(1, fake.releases)
    }

    @Test
    fun resetAndReleaseFailureStayUnknownUntilReleaseRetrySucceeds() {
        val fake = FakePlayer()
        fake.resetFailure = IllegalStateException("reset failed")
        fake.releaseFailure = IllegalStateException("release failed")
        val controller = AudioPlayerController { fake }
        assertTrue(controller.play({}) {})

        val result = controller.stop()

        assertTrue(result is StopResult.Unknown)
        val message = (result as StopResult.Unknown).message
        assertTrue(message.contains("reset failed"))
        assertTrue(message.contains("release failed"))
        assertFalse(controller.canStart)
        fake.resetFailure = null
        fake.releaseFailure = null
        assertEquals(StopResult.Confirmed, controller.stop())
        assertTrue(controller.canStart)
    }

    @Test
    fun lateCallbacksFromStoppedPlayerCannotPolluteNewTrack() {
        val old = FakePlayer()
        val current = FakePlayer()
        val players = ArrayDeque(listOf(old, current))
        val controller = AudioPlayerController { players.removeFirst() }
        val outcomes = mutableListOf<String?>()
        assertTrue(controller.play({}) { outcomes += it })
        assertEquals(StopResult.Confirmed, controller.stop())
        assertTrue(controller.play({}) { outcomes += it })

        old.complete()
        old.fail()

        assertTrue(outcomes.isEmpty())
        assertFalse(controller.canStart)
        current.complete()
        assertEquals(listOf<String?>(null), outcomes)
        assertTrue(controller.canStart)
    }

    @Test
    fun preparationFailureKeepsUnreleasedPlayerForStopRetry() {
        val fake = FakePlayer()
        fake.releaseFailure = IllegalStateException("release failed")
        val controller = AudioPlayerController { fake }

        assertFalse(controller.play({ throw IllegalArgumentException("bad URI") }) {})
        assertFalse(controller.canStart)
        assertTrue(controller.lastError!!.contains("bad URI"))
        assertTrue(controller.lastError!!.contains("release failed"))
        fake.releaseFailure = null
        assertEquals(StopResult.Confirmed, controller.stop())
        assertTrue(controller.canStart)
    }

    @Test
    fun playerErrorIsFailureAndReleasesCurrentSession() {
        val fake = FakePlayer()
        val controller = AudioPlayerController { fake }
        var outcome: String? = null
        assertTrue(controller.play({}) { outcome = it })

        fake.fail()

        assertTrue(outcome!!.contains("播放器报告错误"))
        assertTrue(controller.canStart)
        assertEquals(1, fake.releases)
    }

    @Test
    fun completionWithReleaseFailureIsNotReportedAsCleanSuccess() {
        val fake = FakePlayer()
        fake.releaseFailure = IllegalStateException("release failed")
        val controller = AudioPlayerController { fake }
        var outcome: String? = null
        assertTrue(controller.play({}) { outcome = it })

        fake.complete()

        assertTrue(outcome!!.contains("release failed"))
        assertFalse(controller.canStart)
        fake.releaseFailure = null
        assertEquals(StopResult.Confirmed, controller.stop())
    }

    private class FakePlayer(
        var durationMs: Int = 1_000,
        var positionMs: Int = 1_000,
    ) : AudioPlayer {
        var releases = 0
        var starts = 0
        var resetFailure: Exception? = null
        var releaseFailure: Exception? = null
        private var completion: ((AudioPlayer) -> Unit)? = null
        private var error: ((AudioPlayer) -> Unit)? = null

        override fun prepare() = Unit
        override fun start() { starts += 1 }
        override fun reset() { resetFailure?.let { throw it } }
        override fun release() {
            releaseFailure?.let { throw it }
            releases += 1
        }
        override fun duration(): Int = durationMs
        override fun currentPosition(): Int = positionMs
        override fun setOnCompletionListener(listener: (AudioPlayer) -> Unit) {
            completion = listener
        }
        override fun setOnErrorListener(listener: (AudioPlayer) -> Unit) {
            error = listener
        }
        fun complete() { completion?.invoke(this) }
        fun fail() { error?.invoke(this) }
    }
}
