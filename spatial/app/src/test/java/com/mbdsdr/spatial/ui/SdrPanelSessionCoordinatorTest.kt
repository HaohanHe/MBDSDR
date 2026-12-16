package com.mbdsdr.spatial.ui

import com.google.gson.JsonObject
import com.mbdsdr.spatial.sdr.SdrGatewayPort
import com.mbdsdr.spatial.sdr.SdrSession
import com.mbdsdr.spatial.sdr.SdrSource
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicInteger
import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class SdrPanelSessionCoordinatorTest {
    private class QueuedDispatcher : CoroutineDispatcher() {
        private val queue = java.util.concurrent.ConcurrentLinkedQueue<Runnable>()

        override fun dispatch(context: CoroutineContext, block: Runnable) {
            queue.add(block)
        }

        fun runAll() {
            while (true) {
                val next = queue.poll() ?: return
                next.run()
            }
        }
    }

    private class CloseAttempt(val failure: Throwable? = null) {
        val entered = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()

        fun awaitEntered() {
            assertTrue("cleanup did not start", entered.isCompleted)
        }
    }

    private class FakeSession(vararg attempts: CloseAttempt) {
        private val attempts = attempts.toList()
        val closeCalls = AtomicInteger()
        val releaseCalls = AtomicInteger()
        val releaseIdentities = CopyOnWriteArrayList<FakeSession>()

        suspend fun close() {
            val index = closeCalls.incrementAndGet() - 1
            val attempt = attempts[index]
            attempt.entered.complete(Unit)
            attempt.release.await()
            releaseCalls.incrementAndGet()
            releaseIdentities.add(this)
            attempt.failure?.let { throw it }
        }
    }

    private lateinit var dispatcher: QueuedDispatcher
    private lateinit var scope: CoroutineScope

    @After
    fun tearDown() {
        if (::scope.isInitialized) scope.cancel()
    }

    private fun coordinator(
        session: FakeSession,
        onDisposeFailure: ((Throwable) -> Unit)? = null,
    ): SdrPanelSessionCoordinator<FakeSession> {
        dispatcher = QueuedDispatcher()
        scope = CoroutineScope(SupervisorJob() + dispatcher)
        return SdrPanelSessionCoordinator(
            scope,
            dispatcher,
            closeSession = { it.close() },
            onDisposeFailure = onDisposeFailure,
        )
    }

    private fun <Session : Any> startRunning(
        coordinator: SdrPanelSessionCoordinator<Session>,
        session: Session,
    ): Long {
        val ticket = requireNotNull(coordinator.beginStart())
        assertTrue(coordinator.attachStart(ticket, session))
        assertTrue(coordinator.completeStart(ticket, session))
        return ticket
    }

    @Test
    fun releaseFailureRetainsSameIdentityAndBlocksStartUntilRetrySucceeds() {
        val first = CloseAttempt(IllegalStateException("release failed"))
        val second = CloseAttempt()
        val session = FakeSession(first, second)
        val coordinator = coordinator(session)
        startRunning(coordinator, session)
        val results = mutableListOf<SdrPanelSessionCoordinator.CleanupResult>()

        val stop = requireNotNull(coordinator.beginStop(results::add))
        assertEquals(SdrPanelSessionCoordinator.State.STOPPING, coordinator.currentState)
        assertFalse(coordinator.canStart)
        assertNull(coordinator.beginStart())
        assertSame(session, coordinator.currentSession)
        assertEquals(0, session.closeCalls.get())

        dispatcher.runAll()
        first.awaitEntered()
        assertFalse(coordinator.cleanupFailed)
        assertFalse(coordinator.canStart)
        assertNull(coordinator.beginStart())
        assertSame(session, coordinator.currentSession)

        first.release.complete(Unit)
        dispatcher.runAll()
        assertEquals(1, results.size)
        assertEquals(stop, results.single().ticket)
        assertEquals("release failed", results.single().failure?.message)
        assertTrue(coordinator.cleanupFailed)
        assertFalse(coordinator.canStart)
        assertNull(coordinator.beginStart())
        assertSame(session, coordinator.currentSession)
        assertEquals(1, session.releaseCalls.get())
        assertSame(session, session.releaseIdentities.single())

        val retry = requireNotNull(coordinator.retryCleanup(results::add))
        assertEquals(stop, retry)
        dispatcher.runAll()
        second.awaitEntered()
        assertFalse(coordinator.canStart)
        assertSame(session, coordinator.currentSession)

        second.release.complete(Unit)
        dispatcher.runAll()
        assertEquals(2, results.size)
        assertNull(results.last().failure)
        assertFalse(coordinator.cleanupFailed)
        assertTrue(coordinator.canStart)
        assertNull(coordinator.currentSession)
        assertEquals(2, session.closeCalls.get())
        assertEquals(2, session.releaseCalls.get())
        assertEquals(listOf(session, session), session.releaseIdentities.toList())
        assertNotNull(coordinator.beginStart())
    }

    @Test
    fun disposeBeforeQueuedStopDispatchClosesAndReleasesExactlyOnce() {
        val attempt = CloseAttempt()
        val session = FakeSession(attempt)
        val coordinator = coordinator(session)
        startRunning(coordinator, session)
        val results = mutableListOf<SdrPanelSessionCoordinator.CleanupResult>()

        requireNotNull(coordinator.beginStop(results::add))
        assertEquals(0, session.closeCalls.get())
        coordinator.dispose()
        assertEquals(SdrPanelSessionCoordinator.State.DISPOSED, coordinator.currentState)
        assertFalse(coordinator.canStart)
        assertSame(session, coordinator.currentSession)

        dispatcher.runAll()
        attempt.awaitEntered()
        assertEquals(1, session.closeCalls.get())
        assertEquals(0, session.releaseCalls.get())
        attempt.release.complete(Unit)
        dispatcher.runAll()

        assertEquals(1, session.closeCalls.get())
        assertEquals(1, session.releaseCalls.get())
        assertSame(session, session.releaseIdentities.single())
        assertNull(coordinator.currentSession)
        assertTrue(results.isEmpty())
    }

    @Test
    fun disposeDuringActiveStopDoesNotDoubleRelease() {
        val attempt = CloseAttempt()
        val session = FakeSession(attempt)
        val coordinator = coordinator(session)
        startRunning(coordinator, session)

        requireNotNull(coordinator.beginStop { })
        dispatcher.runAll()
        attempt.awaitEntered()
        coordinator.dispose()
        dispatcher.runAll()
        assertEquals(1, session.closeCalls.get())
        assertEquals(0, session.releaseCalls.get())

        attempt.release.complete(Unit)
        dispatcher.runAll()
        assertEquals(1, session.closeCalls.get())
        assertEquals(1, session.releaseCalls.get())
        assertSame(session, session.releaseIdentities.single())
        assertNull(coordinator.currentSession)
        assertEquals(SdrPanelSessionCoordinator.State.DISPOSED, coordinator.currentState)
    }

    @Test
    fun disposeAfterFailedStopRetriesTheRetainedIdentity() {
        val first = CloseAttempt(IllegalStateException("release failed"))
        val second = CloseAttempt()
        val session = FakeSession(first, second)
        val coordinator = coordinator(session)
        startRunning(coordinator, session)

        requireNotNull(coordinator.beginStop { })
        dispatcher.runAll()
        first.awaitEntered()
        first.release.complete(Unit)
        dispatcher.runAll()
        assertTrue(coordinator.cleanupFailed)
        assertSame(session, coordinator.currentSession)

        coordinator.dispose()
        dispatcher.runAll()
        second.awaitEntered()
        assertEquals(2, session.closeCalls.get())
        assertEquals(1, session.releaseCalls.get())
        second.release.complete(Unit)
        dispatcher.runAll()

        assertEquals(2, session.releaseCalls.get())
        assertEquals(listOf(session, session), session.releaseIdentities.toList())
        assertNull(coordinator.currentSession)
        assertFalse(coordinator.canStart)
    }

    @Test
    fun disposeCleanupFailureRetainsIdentityAndReportsDiagnostics() {
        val failure = IllegalStateException("dispose release failed")
        val attempt = CloseAttempt(failure)
        val session = FakeSession(attempt)
        val reported = mutableListOf<Throwable>()
        val coordinator = coordinator(session, reported::add)
        startRunning(coordinator, session)

        coordinator.dispose()
        dispatcher.runAll()
        attempt.awaitEntered()
        attempt.release.complete(Unit)
        dispatcher.runAll()

        assertEquals(1, reported.size)
        assertEquals("dispose release failed", reported.single().message)
        assertSame(session, coordinator.currentSession)
        assertTrue(coordinator.cleanupFailed)
        assertFalse(coordinator.canStart)
        assertEquals(1, session.releaseCalls.get())
    }

    @Test
    fun registryRetainsFailedDisposedOwnerUntilSameIdentityRetrySucceeds() {
        SdrPanelSessionRegistry.clearForTests()
        val key = Any()
        val session = SdrSession(object : SdrGatewayPort {
            override fun acquire(
                token: String,
                role: String,
                purpose: String?,
                renewLeaseId: String?,
            ): JsonObject = error("registry test must not acquire a lease")

            override suspend fun release(token: String, leaseId: String): Unit =
                error("registry test must not release a lease")
        })
        dispatcher = QueuedDispatcher()
        scope = CoroutineScope(SupervisorJob() + dispatcher)
        var closeCalls = 0
        lateinit var coordinator: SdrPanelSessionCoordinator<SdrSource>
        coordinator = SdrPanelSessionCoordinator(
            scope,
            dispatcher,
            closeSession = {
                closeCalls++
                if (closeCalls == 1) throw IllegalStateException("release failed")
            },
            onDisposeFailure = { SdrPanelSessionRegistry.retain(key, coordinator) },
        )
        try {
            startRunning(coordinator, session)
            coordinator.dispose()
            dispatcher.runAll()

            assertTrue(coordinator.cleanupFailed)
            assertSame(coordinator, SdrPanelSessionRegistry.existing(key))
            assertSame(session, coordinator.currentSession)

            val results = mutableListOf<SdrPanelSessionCoordinator.CleanupResult>()
            requireNotNull(coordinator.retryCleanup(results::add))
            dispatcher.runAll()

            assertEquals(2, closeCalls)
            assertNull(results.single().failure)
            assertNull(coordinator.currentSession)
            SdrPanelSessionRegistry.release(key, coordinator)
            assertNull(SdrPanelSessionRegistry.existing(key))
        } finally {
            SdrPanelSessionRegistry.clearForTests()
        }
    }

    @Test
    fun disposedCleanupFailureCanRetrySameIdentityAndReportResult() {
        val first = CloseAttempt(IllegalStateException("dispose release failed"))
        val second = CloseAttempt()
        val session = FakeSession(first, second)
        val coordinator = coordinator(session)
        startRunning(coordinator, session)

        coordinator.dispose()
        dispatcher.runAll()
        first.awaitEntered()
        first.release.complete(Unit)
        dispatcher.runAll()
        assertTrue(coordinator.cleanupFailed)
        assertSame(session, coordinator.currentSession)

        val results = mutableListOf<SdrPanelSessionCoordinator.CleanupResult>()
        val retry = requireNotNull(coordinator.retryCleanup(results::add))
        dispatcher.runAll()
        second.awaitEntered()
        second.release.complete(Unit)
        dispatcher.runAll()

        assertEquals(1, results.size)
        assertEquals(retry, results.single().ticket)
        assertNull(results.single().failure)
        assertSame(session, session.releaseIdentities.last())
        assertNull(coordinator.currentSession)
        assertFalse(coordinator.cleanupFailed)
        assertFalse(coordinator.canStart)
    }

    @Test
    fun disposeDuringStartCleansThePendingSessionExactlyOnce() {
        val attempt = CloseAttempt()
        val session = FakeSession(attempt)
        val coordinator = coordinator(session)
        val start = requireNotNull(coordinator.beginStart())
        assertTrue(coordinator.attachStart(start, session))

        coordinator.dispose()
        dispatcher.runAll()
        attempt.awaitEntered()
        assertSame(session, coordinator.currentSession)
        assertFalse(coordinator.completeStart(start, session))
        assertNull(coordinator.beginStart())

        attempt.release.complete(Unit)
        dispatcher.runAll()
        assertEquals(1, session.closeCalls.get())
        assertEquals(1, session.releaseCalls.get())
        assertNull(coordinator.currentSession)
    }
}
