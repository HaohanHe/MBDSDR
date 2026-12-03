package mbdsdr.app

import java.util.concurrent.CountDownLatch
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/** One physical USB session. A worker only ever receives this immutable resource bundle. */
internal class UsbSerialSession<T>(
    val generation: Long,
    val sessionId: Long,
    val deviceId: Int,
    val baud: Int,
    val connection: T,
    val endpoint: Any,
    val requestGeneration: Long = 0L,
) {
    @Volatile var retired: Boolean = false
    @Volatile var terminal: Boolean = false
    @Volatile var thread: Thread? = null
    val closed = AtomicBoolean(false)

    fun retire() {
        retired = true
        thread?.interrupt()
    }

    fun closeOnce(action: () -> Unit) {
        if (closed.get()) return
        action()
        // A throwing driver close is not completion. The registry retains this
        // identity and retries the same handle on the next close request.
        closed.set(true)
    }
}

internal enum class UsbSerialFailureKind {
    READ_FAILED,
    DETACHED,
    PERMISSION_DENIED,
    OPEN_FAILED,
}

internal data class UsbSerialFailure(
    val kind: UsbSerialFailureKind,
    val reason: String,
    val generation: Long,
    val sessionId: Long,
    val deviceId: Int,
    val baud: Int,
)

/** Pure blocking-read pump. Every return path after admission is terminal and emits at most once. */
internal object UsbSerialReadPump {
    fun <T> run(
        session: UsbSerialSession<T>,
        isCurrent: () -> Boolean,
        read: (connection: T, endpoint: Any, buffer: ByteArray) -> Int,
        emitData: (ByteArray) -> Unit,
        emitFailure: (UsbSerialFailure) -> Unit,
    ) {
        val buffer = ByteArray(64)
        while (isCurrent()) {
            val count = try {
                read(session.connection, session.endpoint, buffer)
            } catch (t: Throwable) {
                if (!isCurrent()) return
                emitFailure(session.failure(UsbSerialFailureKind.READ_FAILED, "USB bulk read threw ${t.javaClass.simpleName}: ${t.message ?: "no message"}"))
                return
            }
            // A close/replacement may have retired this session while bulkTransfer was blocked.
            if (!isCurrent()) return
            // Android bulkTransfer returns 0 when its bounded wait times out. GNSS
            // modules commonly emit at 1 Hz, so a quiet 200 ms window is healthy.
            if (count == 0) continue
            if (count < 0) {
                emitFailure(session.failure(UsbSerialFailureKind.READ_FAILED, "USB bulk read failed (returned $count)"))
                return
            }
            if (count > buffer.size) {
                emitFailure(session.failure(UsbSerialFailureKind.READ_FAILED, "USB bulk read returned invalid byte count $count"))
                return
            }
            if (!isCurrent()) return
            emitData(buffer.copyOf(count))
        }
    }

    private fun <T> UsbSerialSession<T>.failure(kind: UsbSerialFailureKind, reason: String) =
        UsbSerialFailure(kind, reason, generation, sessionId, deviceId, baud)
}

/** Outcome of publishing an already-opened connection under request admission. */
internal sealed interface UsbSerialAdmission<T> {
    class Accepted<T>(val session: UsbSerialSession<T>) : UsbSerialAdmission<T>
    class Rejected<T>(val closeFailure: Throwable? = null) : UsbSerialAdmission<T>
}

/**
 * Publishes one current generation. Replacement retires and drains A before B is visible;
 * callbacks validate identity under the same lock, so A cannot terminally overwrite B.
 *
 * Request admission shares that lock with close/dispose. A device may be opened outside the
 * lock, but it can become current only if its request is still admitted at publication time.
 */
internal class UsbSessionRegistry<T> {
    private val lock = Any()
    private var current: UsbSerialSession<T>? = null
    // Physical close failures stay owned here. A later close retries the same
    // handles and cannot report success merely because current is already null.
    private val closeRetry = mutableListOf<UsbSerialSession<T>>()
    // One-shot acknowledgement for the host: publication already attempted
    // cleanup of this exact connection, so the host must not close it twice.
    private val cleanupAttempted = mutableListOf<T>()
    private val openAttempts = CopyOnWriteArrayList<CountDownLatch>()
    private var generation = 0L
    private var sessionId = 0L
    private var currentRequestGeneration = 0L
    private var enabled = true

    val isEnabled: Boolean get() = synchronized(lock) { enabled }
    val requestGeneration: Long get() = synchronized(lock) { currentRequestGeneration }

    fun beginRequest(requestGeneration: Long): Boolean = synchronized(lock) {
        if (!enabled || requestGeneration < currentRequestGeneration) return false
        currentRequestGeneration = requestGeneration
        true
    }

    fun isAdmitted(requestGeneration: Long): Boolean = synchronized(lock) {
        enabled && currentRequestGeneration == requestGeneration
    }

    fun beginOpen(requestGeneration: Long): CountDownLatch? = synchronized(lock) {
        if (!enabled || currentRequestGeneration != requestGeneration) return null
        CountDownLatch(1).also { openAttempts.add(it) }
    }

    fun finishOpen(attempt: CountDownLatch) {
        openAttempts.remove(attempt)
        attempt.countDown()
    }

    fun open(
        deviceId: Int,
        baud: Int,
        connection: T,
        endpoint: Any,
        requestGeneration: Long = 0L,
        startThread: (UsbSerialSession<T>) -> Thread,
        closeConnection: (T) -> Unit,
    ): UsbSerialSession<T> = synchronized(lock) { openLocked(deviceId, baud, connection, endpoint, requestGeneration, startThread, closeConnection) }

    /**
     * Returns Accepted only if the request survived close/dispose. A Rejected connection is
     * closed here, before this method returns, and any close error is preserved for the caller.
     */
    fun openIfAdmitted(
        deviceId: Int,
        baud: Int,
        connection: T,
        endpoint: Any,
        requestGeneration: Long,
        startThread: (UsbSerialSession<T>) -> Thread,
        closeConnection: (T) -> Unit,
    ): UsbSerialAdmission<T> = synchronized(lock) {
        if (!enabled || currentRequestGeneration != requestGeneration) {
            val rejected = UsbSerialSession<T>(
                generation = generation,
                sessionId = ++sessionId,
                deviceId = deviceId,
                baud = baud,
                connection = connection,
                endpoint = endpoint,
                requestGeneration = requestGeneration,
            )
            rejected.retire()
            val closeFailure = try {
                rejected.closeOnce { closeConnection(connection) }
                closeRetry.remove(rejected)
                null
            } catch (t: Throwable) {
                closeRetry.add(rejected)
                t
            }
            return UsbSerialAdmission.Rejected(closeFailure)
        }
        UsbSerialAdmission.Accepted(openLocked(deviceId, baud, connection, endpoint, requestGeneration, startThread, closeConnection))
    }

    private fun openLocked(
        deviceId: Int,
        baud: Int,
        connection: T,
        endpoint: Any,
        requestGeneration: Long,
        startThread: (UsbSerialSession<T>) -> Thread,
        closeConnection: (T) -> Unit,
    ): UsbSerialSession<T> {
        retryFailedCloses(closeConnection)
        retire(current, closeConnection)
        val session = UsbSerialSession<T>(
            generation = ++generation,
            sessionId = ++sessionId,
            deviceId = deviceId,
            baud = baud,
            connection = connection,
            endpoint = endpoint,
            requestGeneration = requestGeneration,
        )
        current = session
        try {
            session.thread = startThread(session)
        } catch (t: Throwable) {
            current = null
            session.retire()
            try {
                session.closeOnce { closeConnection(session.connection) }
                closeRetry.remove(session)
            } catch (closeFailure: Throwable) {
                closeRetry.add(session)
                t.addSuppressed(closeFailure)
            }
            cleanupAttempted.add(session.connection)
            throw t
        }
        return session
    }

    fun isCurrent(session: UsbSerialSession<T>): Boolean = synchronized(lock) {
        current === session && !session.retired && !session.terminal
    }

    fun current(): UsbSerialSession<T>? = synchronized(lock) { current }

    fun tookCleanupOwnership(connection: T): Boolean = synchronized(lock) {
        val index = cleanupAttempted.indexOfFirst { it === connection }
        if (index < 0) false else {
            cleanupAttempted.removeAt(index)
            true
        }
    }

    fun fail(
        session: UsbSerialSession<T>,
        kind: UsbSerialFailureKind,
        reason: String,
        closeConnection: (T) -> Unit = {},
        emit: (UsbSerialFailure) -> Unit,
    ): Boolean = synchronized(lock) {
        if (current !== session || session.terminal || session.retired) return false
        session.terminal = true
        val failure = UsbSerialFailure(kind, reason, session.generation, session.sessionId, session.deviceId, session.baud)
        val closeFailure = try {
            // Still under the lock: no B can be published before this terminal event is emitted.
            retire(session, closeConnection)
            null
        } catch (t: Throwable) {
            t
        }
        val visibleFailure = if (closeFailure == null) failure else failure.copy(
            reason = "$reason; USB close threw ${closeFailure.javaClass.simpleName}: " +
                (closeFailure.cause?.message ?: closeFailure.message ?: "no message"),
        )
        // Emit while B cannot yet be published. Dart additionally filters by generation.
        emit(visibleFailure)
        true
    }

    fun close(session: UsbSerialSession<T>, closeConnection: (T) -> Unit) = synchronized(lock) {
        if (current === session) {
            retire(session, closeConnection)
        } else if (closeRetry.contains(session)) {
            closeTracked(session, closeConnection)
        }
    }

    /**
     * Invalidates in-flight opens, waits a bounded time for their cleanup, then
     * retires the current session. A still-running open is a failed close, never
     * a successful stop followed by an unobservable late handle.
     */
    fun close(closeConnection: (T) -> Unit) {
        shutdown(closeConnection, dispose = false, openTimeoutMs = 2_000)
    }

    fun close(closeConnection: (T) -> Unit, openTimeoutMs: Long) {
        shutdown(closeConnection, dispose = false, openTimeoutMs)
    }

    /** Permanently stops admission; state is invalidated even when physical close fails. */
    fun dispose(closeConnection: (T) -> Unit) {
        shutdown(closeConnection, dispose = true, openTimeoutMs = 2_000)
    }

    fun dispose(closeConnection: (T) -> Unit, openTimeoutMs: Long) {
        shutdown(closeConnection, dispose = true, openTimeoutMs)
    }

    private fun shutdown(
        closeConnection: (T) -> Unit,
        dispose: Boolean,
        openTimeoutMs: Long,
    ) {
        val attempts = synchronized(lock) {
            if (dispose) enabled = false
            currentRequestGeneration++
            openAttempts.toList()
        }
        // Do not hold the registry lock while waiting: the opening worker must be
        // able to publish its rejection and finish the attempt before counting down.
        var failure = awaitOpenAttempts(attempts, openTimeoutMs)
        synchronized(lock) {
            val retiring = current
            try {
                retire(retiring, closeConnection)
            } catch (t: Throwable) {
                if (failure == null) failure = t else failure.addSuppressed(t)
            }
            try {
                retryFailedCloses(closeConnection, exclude = retiring)
            } catch (t: Throwable) {
                if (failure == null) failure = t else failure.addSuppressed(t)
            }
        }
        failure?.let { throw it }
    }

    private fun awaitOpenAttempts(attempts: List<CountDownLatch>, timeoutMs: Long): Throwable? {
        val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeoutMs.coerceAtLeast(0))
        for (attempt in attempts) {
            val remainingNanos = deadline - System.nanoTime()
            if (remainingNanos <= 0) {
                return java.io.IOException("In-flight USB open did not finish before close timeout")
            }
            try {
                if (!attempt.await(remainingNanos, TimeUnit.NANOSECONDS)) {
                    return java.io.IOException("In-flight USB open did not finish before close timeout")
                }
            } catch (_: InterruptedException) {
                Thread.currentThread().interrupt()
                return java.io.IOException("Interrupted while waiting for in-flight USB open cleanup")
            }
        }
        return null
    }

    private fun closeTracked(session: UsbSerialSession<T>, closeConnection: (T) -> Unit) {
        try {
            session.closeOnce { closeConnection(session.connection) }
            closeRetry.remove(session)
        } catch (t: Throwable) {
            if (!closeRetry.contains(session)) closeRetry.add(session)
            throw java.io.IOException(
                "USB session ${session.sessionId} (generation ${session.generation}) close failed",
                t,
            )
        }
    }

    private fun retryFailedCloses(
        closeConnection: (T) -> Unit,
        exclude: UsbSerialSession<T>? = null,
    ) {
        var failure: Throwable? = null
        for (session in closeRetry.toList()) {
            if (session === exclude) continue
            try {
                closeTracked(session, closeConnection)
            } catch (t: Throwable) {
                if (failure == null) failure = t else failure.addSuppressed(t)
            }
        }
        failure?.let { throw it }
    }

    private fun retire(session: UsbSerialSession<T>?, closeConnection: (T) -> Unit) {
        if (session == null) return
        if (current === session) current = null
        session.retire()
        val worker = session.thread
        if (worker != null && worker !== Thread.currentThread()) {
            try { worker.join(1_000) } catch (_: InterruptedException) { Thread.currentThread().interrupt() }
        }
        closeTracked(session, closeConnection)
    }
}
