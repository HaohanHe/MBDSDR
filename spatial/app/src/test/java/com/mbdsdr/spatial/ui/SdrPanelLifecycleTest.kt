package com.mbdsdr.spatial.ui

import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SdrPanelLifecycleTest {
    private class LatchedClose(
        private val lifecycle: SdrPanelLifecycle,
        private val ticket: Long,
        private val closeError: Exception? = null,
    ) : Thread() {
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val finished = CountDownLatch(1)
        val accepted = AtomicReference<Boolean>()
        val failure = AtomicReference<Exception?>()

        override fun run() {
            entered.countDown()
            check(release.await(5, TimeUnit.SECONDS))
            failure.set(closeError)
            accepted.set(lifecycle.finishStop(ticket))
            finished.countDown()
        }
    }

    private class LatchedStart(
        private val lifecycle: SdrPanelLifecycle,
    ) : Thread() {
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val finished = CountDownLatch(1)
        val ticket = AtomicReference<Long?>()

        override fun run() {
            ticket.set(lifecycle.beginStart())
            entered.countDown()
            check(release.await(5, TimeUnit.SECONDS))
            ticket.get()?.let { lifecycle.completeStart(it) }
            finished.countDown()
        }
    }

    @Test
    fun startWhileStoppingIsRejectedUntilCloseCompletes() {
        val lifecycle = SdrPanelLifecycle()
        val firstStart = requireNotNull(lifecycle.beginStart())
        assertTrue(lifecycle.completeStart(firstStart))
        val stop = requireNotNull(lifecycle.beginStop())
        val close = LatchedClose(lifecycle, stop).apply { start() }

        assertTrue(close.entered.await(1, TimeUnit.SECONDS))
        assertFalse(lifecycle.canStart)
        assertNull(lifecycle.beginStart())
        val rejectedStart = LatchedStart(lifecycle).apply { start() }
        assertTrue(rejectedStart.entered.await(1, TimeUnit.SECONDS))
        assertNull(rejectedStart.ticket.get())
        rejectedStart.release.countDown()
        assertTrue(rejectedStart.finished.await(1, TimeUnit.SECONDS))
        assertEquals(SdrPanelLifecycle.State.STOPPING, lifecycle.state)

        close.release.countDown()
        assertTrue(close.finished.await(1, TimeUnit.SECONDS))
        assertTrue(close.accepted.get() == true)
        assertTrue(lifecycle.canStart)
        val secondStart = requireNotNull(lifecycle.beginStart())
        assertTrue(lifecycle.completeStart(secondStart))
        assertEquals(SdrPanelLifecycle.State.RUNNING, lifecycle.state)
    }

    @Test
    fun failedCloseStillUnblocksStart() {
        val lifecycle = SdrPanelLifecycle()
        val start = requireNotNull(lifecycle.beginStart())
        assertTrue(lifecycle.completeStart(start))
        val stop = requireNotNull(lifecycle.beginStop())
        val close = LatchedClose(lifecycle, stop, IllegalStateException("release failed"))
        close.start()
        assertTrue(close.entered.await(1, TimeUnit.SECONDS))
        assertNull(lifecycle.beginStart())

        close.release.countDown()
        assertTrue(close.finished.await(1, TimeUnit.SECONDS))
        assertTrue(close.accepted.get() == true)
        assertTrue(lifecycle.canStart)
        assertEquals("release failed", close.failure.get()?.message)
        assertNotNull(lifecycle.beginStart())
    }

    @Test
    fun oldCloseCompletionCannotAffectNewSession() {
        val lifecycle = SdrPanelLifecycle()
        val firstStart = requireNotNull(lifecycle.beginStart())
        assertTrue(lifecycle.completeStart(firstStart))
        val firstStop = requireNotNull(lifecycle.beginStop())
        assertTrue(lifecycle.finishStop(firstStop))
        val secondStart = requireNotNull(lifecycle.beginStart())
        assertTrue(lifecycle.completeStart(secondStart))

        assertFalse(lifecycle.finishStop(firstStop))
        assertEquals(SdrPanelLifecycle.State.RUNNING, lifecycle.state)
        assertFalse(lifecycle.failStart(firstStart))
        assertFalse(lifecycle.failRunning(firstStart))
    }

    @Test
    fun staleStartCompletionCannotCancelStop() {
        val lifecycle = SdrPanelLifecycle()
        val start = requireNotNull(lifecycle.beginStart())
        val stop = requireNotNull(lifecycle.beginStop())

        assertFalse(lifecycle.completeStart(start))
        assertFalse(lifecycle.failStart(start))
        assertEquals(SdrPanelLifecycle.State.STOPPING, lifecycle.state)
        assertNull(lifecycle.beginStart())
        assertTrue(lifecycle.finishStop(stop))
    }

    @Test
    fun disposeInvalidatesCloseWithoutPermanentiallyBlockingOperations() {
        val lifecycle = SdrPanelLifecycle()
        val start = requireNotNull(lifecycle.beginStart())
        assertTrue(lifecycle.completeStart(start))
        val stop = requireNotNull(lifecycle.beginStop())
        val close = LatchedClose(lifecycle, stop).apply { start() }
        assertTrue(close.entered.await(1, TimeUnit.SECONDS))

        lifecycle.dispose()
        close.release.countDown()
        assertTrue(close.finished.await(1, TimeUnit.SECONDS))

        assertFalse(close.accepted.get() == true)
        assertEquals(SdrPanelLifecycle.State.DISPOSED, lifecycle.state)
        assertFalse(lifecycle.canStart)
        assertNull(lifecycle.beginStart())
    }
}
