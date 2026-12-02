package com.mbdsdr.spatial.ui

import com.mbdsdr.spatial.sdr.SdrSession
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Main-thread-facing owner of one SDR session and all of its cleanup attempts.
 *
 * A session reference is retained until [closeSession] succeeds. Failed cleanup keeps the
 * start gate closed and can only be retried for that same identity. Cleanup runs on the
 * injected scope rather than the composition scope, so disposing the panel takes over an
 * attempt that has not started yet without ever racing a second release into an active one.
 */
internal class SdrPanelSessionCoordinator<Session : Any>(
    private val cleanupScope: CoroutineScope,
    private val cleanupDispatcher: CoroutineDispatcher,
    private val closeSession: suspend (Session) -> Unit,
    private val onDisposeFailure: ((Throwable) -> Unit)? = null,
) {
    enum class State { IDLE, STARTING, RUNNING, STOPPING, DISPOSED }

    private enum class CleanupPhase { NONE, SCHEDULED, RUNNING, FAILED }

    data class CleanupResult(
        val ticket: Long,
        val failure: Throwable?,
    )

    private val lock = Any()
    private var generation = 0L
    private var state = State.IDLE
    private var pendingSession: Session? = null
    private var activeSession: Session? = null
    private var cleanupPhase = CleanupPhase.NONE
    private var cleanupAttempt = 0L
    private var cleanupTicket = 0L
    private var cleanupJob: Job? = null

    val currentState: State
        get() = synchronized(lock) { state }

    val canStart: Boolean
        get() = synchronized(lock) { state == State.IDLE }

    val hasSession: Boolean
        get() = synchronized(lock) { pendingSession != null || activeSession != null }

    val cleanupFailed: Boolean
        get() = synchronized(lock) { cleanupPhase == CleanupPhase.FAILED }

    val currentSession: Session?
        get() = synchronized(lock) { pendingSession ?: activeSession }

    fun beginStart(): Long? = synchronized(lock) {
        if (state != State.IDLE) return null
        generation++
        state = State.STARTING
        generation
    }

    fun attachStart(ticket: Long, session: Session): Boolean = synchronized(lock) {
        if (state != State.STARTING || ticket != generation || pendingSession != null) {
            false
        } else {
            pendingSession = session
            true
        }
    }

    fun completeStart(ticket: Long, session: Session): Boolean = synchronized(lock) {
        if (state != State.STARTING || ticket != generation || pendingSession !== session) {
            false
        } else {
            pendingSession = null
            activeSession = session
            state = State.RUNNING
            true
        }
    }

    fun beginStop(onFinished: (CleanupResult) -> Unit): Long? = synchronized(lock) {
        val session = pendingSession ?: activeSession
        if ((state != State.STARTING && state != State.RUNNING) || session == null) {
            return null
        }
        generation++
        state = State.STOPPING
        scheduleCleanupLocked(session, onFinished)
        generation
    }

    /** Retries only the retained identity; a fresh start cannot replace failed cleanup. */
    fun retryCleanup(onFinished: (CleanupResult) -> Unit): Long? = synchronized(lock) {
        val session = pendingSession ?: activeSession
        if ((state != State.STOPPING && state != State.DISPOSED) ||
            cleanupPhase != CleanupPhase.FAILED || session == null
        ) {
            return null
        }
        scheduleCleanupLocked(session, onFinished)
        cleanupTicket
    }

    /** A failed start also owns its session until close/release has succeeded. */
    fun failStart(
        ticket: Long,
        session: Session,
        onFinished: (CleanupResult) -> Unit,
    ): Long? = synchronized(lock) {
        if (state != State.STARTING || ticket != generation || pendingSession !== session) {
            return null
        }
        generation++
        state = State.STOPPING
        scheduleCleanupLocked(session, onFinished)
        generation
    }

    /** A receive-loop failure is idle only after that same session has been released. */
    fun failRunning(
        ticket: Long,
        session: Session,
        onFinished: (CleanupResult) -> Unit,
    ): Long? = synchronized(lock) {
        if (state != State.RUNNING || ticket != generation || activeSession !== session) {
            return null
        }
        generation++
        state = State.STOPPING
        scheduleCleanupLocked(session, onFinished)
        generation
    }

    /**
     * Permanently rejects UI operations and assumes ownership of every retained session.
     * A not-yet-started attempt is replaced; an active attempt is left alone and serialized
     * by [NonCancellable]. A failed attempt is retried on the independent cleanup scope.
     */
    fun dispose() {
        synchronized(lock) {
            if (state == State.DISPOSED) return
            state = State.DISPOSED
            generation++
            val session = pendingSession ?: activeSession
            if (session != null) {
                when (cleanupPhase) {
                    CleanupPhase.NONE, CleanupPhase.FAILED -> scheduleCleanupLocked(session, null)
                    CleanupPhase.SCHEDULED -> {
                        cleanupJob?.cancel()
                        scheduleCleanupLocked(session, null)
                    }
                    CleanupPhase.RUNNING -> Unit
                }
            }
        }
    }

    private fun scheduleCleanupLocked(
        session: Session,
        onFinished: ((CleanupResult) -> Unit)?,
    ) {
        val attempt = ++cleanupAttempt
        cleanupTicket = generation
        cleanupPhase = CleanupPhase.SCHEDULED
        cleanupJob = cleanupScope.launch(cleanupDispatcher) {
            runCleanup(attempt, session, onFinished)
        }
    }

    private suspend fun runCleanup(
        attempt: Long,
        session: Session,
        onFinished: ((CleanupResult) -> Unit)?,
    ) {
        val entered = synchronized(lock) {
            if (cleanupPhase != CleanupPhase.SCHEDULED || cleanupAttempt != attempt) {
                false
            } else {
                cleanupPhase = CleanupPhase.RUNNING
                true
            }
        }
        if (!entered) return

        val failure = try {
            withContext(NonCancellable) { closeSession(session) }
            null
        } catch (error: Throwable) {
            error
        }

        val outcome = synchronized(lock) {
            if (cleanupAttempt != attempt || cleanupPhase != CleanupPhase.RUNNING) return
            cleanupJob = null
            if (failure == null) {
                if (pendingSession === session) pendingSession = null
                if (activeSession === session) activeSession = null
                cleanupPhase = CleanupPhase.NONE
                if (state != State.DISPOSED) state = State.IDLE
            } else {
                // Keep both the identity and the closed start gate for retry/dispose.
                cleanupPhase = CleanupPhase.FAILED
                if (state != State.DISPOSED) state = State.STOPPING
            }
            val uiResult = if (generation == cleanupTicket) {
                CleanupResult(cleanupTicket, failure)
            } else {
                null
            }
            uiResult to (failure.takeIf { state == State.DISPOSED })
        }
        outcome.first?.let { onFinished?.invoke(it) }
        // Disposal has no visible panel to receive the failure. Keep an explicit
        // diagnostics hook so a lost lease cannot disappear without evidence.
        outcome.second?.let { onDisposeFailure?.invoke(it) }
    }
}

/**
 * Process-scoped owner for SDR sessions whose panel was destroyed before release succeeded.
 * Only failed-disposal coordinators are retained; a recreated panel can resume the same lease
 * identity instead of silently stranding an exclusive gateway session until expiry.
 */
internal object SdrPanelSessionRegistry {
    private val lock = Any()
    private val retained = mutableMapOf<Any, SdrPanelSessionCoordinator<SdrSession>>()

    fun existing(key: Any): SdrPanelSessionCoordinator<SdrSession>? = synchronized(lock) {
        retained[key]
    }

    fun retain(
        key: Any,
        coordinator: SdrPanelSessionCoordinator<SdrSession>,
    ) = synchronized(lock) {
        if (coordinator.cleanupFailed && coordinator.hasSession) retained[key] = coordinator
    }

    fun release(
        key: Any,
        coordinator: SdrPanelSessionCoordinator<SdrSession>,
    ) = synchronized(lock) {
        if (retained[key] === coordinator) retained.remove(key)
    }

    fun clearForTests() = synchronized(lock) { retained.clear() }
}
