package com.mbdsdr.spatial.ui

/**
 * Main-thread gate for the SDR panel's start/stop transitions.
 *
 * A stop keeps the gate closed until its session close (including lease release) has
 * finished. Tickets invalidate completions from superseded starts/stops, so an old
 * asynchronous close can never change the state of a newer session.
 */
class SdrPanelLifecycle {
    enum class State { IDLE, STARTING, RUNNING, STOPPING, DISPOSED }

    var state: State = State.IDLE
        private set

    val canStart: Boolean get() = state == State.IDLE
    val canStop: Boolean get() = state == State.STARTING || state == State.RUNNING

    /** Returns the new operation ticket, or null when start must be rejected. */
    fun beginStart(): Long? {
        if (!canStart) return null
        generation++
        state = State.STARTING
        return generation
    }

    /** Accepts only the current start operation. */
    fun completeStart(ticket: Long): Boolean {
        if (state != State.STARTING || ticket != generation) return false
        state = State.RUNNING
        return true
    }

    /** Called only after a failed start has finished its own cleanup. */
    fun failStart(ticket: Long): Boolean {
        if (state != State.STARTING || ticket != generation) return false
        state = State.IDLE
        return true
    }

    /** Transitions to STOPPING and returns the ticket that must finish the stop. */
    fun beginStop(): Long? {
        if (!canStop) return null
        generation++
        state = State.STOPPING
        return generation
    }

    /** Called after close succeeds or fails; failure is reported by the caller. */
    fun finishStop(ticket: Long): Boolean {
        if (state != State.STOPPING || ticket != generation) return false
        state = State.IDLE
        return true
    }

    /** A receive-loop failure is idle only after that session has been closed. */
    fun failRunning(ticket: Long): Boolean {
        if (state != State.RUNNING || ticket != generation) return false
        state = State.IDLE
        return true
    }

    /** Permanently rejects UI operations and invalidates every in-flight completion. */
    fun dispose() {
        generation++
        state = State.DISPOSED
    }

    private var generation = 0L
}
