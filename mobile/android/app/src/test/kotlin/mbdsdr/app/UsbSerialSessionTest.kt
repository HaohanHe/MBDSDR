package mbdsdr.app

import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference
import kotlin.concurrent.thread

/** Dependency-free JVM counterexamples for USB serial session isolation and terminal reads. */
internal object UsbSerialSessionTest {
    @JvmStatic
    fun main(args: Array<String>) {
        negativeAndThrowingReadsFailExactlyOnce()
        zeroTimeoutContinuesUntilDataOrFailure()
        replacedGenerationCannotReadOrEmitThroughReplacement()
        lateFailureCannotReplaceNewerSession()
        duplicateTerminalNotificationIsSuppressed()
        openFailureUsesRequestGenerationNotPermissionToken()
        closeDuringOpenRejectsLatePublication()
        disposeDuringOpenRejectsLatePublication()
        closeTimesOutInsteadOfPretendingInFlightOpenReleased()
        publicationAndCloseAreAtomic()
        closeConnectionFailurePropagatesAndStillRetires()
        failedCloseCanBeRetriedWithoutFalseSuccess()
        terminalCloseFailureIsVisibleExactlyOnce()
        rejectedOpenCloseFailureIsReturnedAndRetryable()
        publicationCleanupOwnershipPreventsHostDoubleClose()
        println("PASS UsbSerialSessionTest")
    }

    private fun negativeAndThrowingReadsFailExactlyOnce() {
        for (result in listOf(-1, null)) {
            val session = UsbSerialSession<String>(7L, 11L, 3, 9600, "connection-A", "endpoint-A")
            val events = mutableListOf<UsbSerialFailure>()
            var reads = 0
            UsbSerialReadPump.run(
                session = session,
                isCurrent = { true },
                read = { connection, endpoint, buffer ->
                    reads++
                    check(connection == "connection-A" && endpoint == "endpoint-A")
                    if (result == null) error("device disappeared")
                    result
                },
                emitData = { error("A failed read must not emit data") },
                emitFailure = { events += it }
            )
            check(reads == 1) { "Read loop continued after terminal result $result" }
            check(events.size == 1) { "Terminal result $result must emit exactly once" }
            check(events.single().generation == 7L && events.single().sessionId == 11L) {
                "Terminal event lost its session identity"
            }
        }
    }

    private fun zeroTimeoutContinuesUntilDataOrFailure() {
        val session = UsbSerialSession<String>(7L, 11L, 3, 9600, "connection-A", "endpoint-A")
        val results = arrayOf(0, 1, 0, -1)
        var reads = 0
        val data = mutableListOf<ByteArray>()
        val failures = mutableListOf<UsbSerialFailure>()
        UsbSerialReadPump.run(
            session = session,
            isCurrent = { true },
            read = { _, _, buffer ->
                val result = results[reads++]
                if (result > 0) buffer[0] = 0x41
                result
            },
            emitData = { data += it },
            emitFailure = { failures += it }
        )
        check(reads == 4) { "A zero timeout must not terminate or skip the next read" }
        check(data.size == 1 && data.single().contentEquals(byteArrayOf(0x41))) {
            "Data around quiet timeout windows must be delivered exactly once"
        }
        check(failures.size == 1) { "Only the negative terminal read may emit failure" }
    }

    private fun replacedGenerationCannotReadOrEmitThroughReplacement() {
        val registry = UsbSessionRegistry<String>()
        val aEntered = CountDownLatch(1)
        val aRelease = CountDownLatch(1)
        val aInterrupted = CountDownLatch(1)
        val aData = AtomicInteger(0)
        val aFailures = AtomicInteger(0)
        val bData = AtomicInteger(0)
        val bRead = CountDownLatch(1)
        val bEmitted = CountDownLatch(1)
        val workerError = AtomicReference<Throwable?>()
        val a = registry.open(
            deviceId = 3,
            baud = 9600,
            connection = "connection-A",
            endpoint = "endpoint-A",
            startThread = { session ->
                thread(start = true, isDaemon = true, name = "usb-a-test") {
                    try {
                        UsbSerialReadPump.run(
                            session = session,
                            isCurrent = { registry.isCurrent(session) },
                            read = { connection, endpoint, buffer ->
                                check(connection == "connection-A" && endpoint == "endpoint-A") {
                                    "A escaped its own connection/endpoint"
                                }
                                aEntered.countDown()
                                try {
                                    aRelease.await(5, TimeUnit.SECONDS)
                                } catch (_: InterruptedException) {
                                    aInterrupted.countDown()
                                    throw java.io.IOException("closed")
                                }
                                buffer[0] = 0x41
                                1
                            },
                            emitData = { aData.incrementAndGet() },
                            emitFailure = { aFailures.incrementAndGet() }
                        )
                    } catch (t: Throwable) {
                        workerError.compareAndSet(null, t)
                    }
                }
            },
            closeConnection = { }
        )
        check(aEntered.await(5, TimeUnit.SECONDS)) { "A read did not start" }

        // Replacement retires A and drains its in-flight read before publishing B.
        val b = registry.open(
            deviceId = 3,
            baud = 9600,
            connection = "connection-B",
            endpoint = "endpoint-B",
            startThread = { session ->
                thread(start = true, isDaemon = true, name = "usb-b-test") {
                    UsbSerialReadPump.run(
                        session = session,
                        isCurrent = { registry.isCurrent(session) },
                        read = { connection, endpoint, buffer ->
                            check(connection == "connection-B" && endpoint == "endpoint-B")
                            buffer[0] = 0x42
                            bRead.countDown()
                            1
                        },
                        emitData = {
                            bData.incrementAndGet()
                            bEmitted.countDown()
                        },
                        emitFailure = { error("B read must not fail") }
                    )
                }
            },
            closeConnection = { }
        )
        check(aInterrupted.await(5, TimeUnit.SECONDS)) { "Replacement did not retire A's blocked read" }
        aRelease.countDown()
        check(b.generation > a.generation && b.sessionId != a.sessionId) {
            "Replacement must have independent generation and session identity"
        }
        await(bRead, "B reading its own connection")
        await(bEmitted, "B emitting from its own connection")
        check(bData.get() >= 1) { "B must still read its own connection" }
        check(aData.get() == 0 && aFailures.get() == 0) {
            "Retired A emitted late data/failure into B"
        }
        workerError.get()?.let { throw AssertionError("USB worker failed", it) }
        check(!registry.isCurrent(a) && registry.isCurrent(b)) { "Registry did not publish only B" }
        registry.close(b) { }
    }

    private fun lateFailureCannotReplaceNewerSession() {
        val registry = UsbSessionRegistry<String>()
        var failure: UsbSerialFailure? = null
        val a = registry.open(3, 9600, "A", "in", startThread = { Thread {} }, closeConnection = { })
        registry.open(3, 9600, "B", "in", startThread = { Thread {} }, closeConnection = { })
        check(!registry.fail(a, UsbSerialFailureKind.READ_FAILED, "late A failure") { failure = it }) {
            "A late terminal event escaped the generation guard"
        }
        check(failure == null && registry.current()?.connection == "B") {
            "A late failure changed B"
        }
        registry.close { }
    }

    private fun duplicateTerminalNotificationIsSuppressed() {
        val registry = UsbSessionRegistry<String>()
        val failures = mutableListOf<UsbSerialFailure>()
        val a = registry.open(3, 9600, "A", "in", startThread = { Thread {} }, closeConnection = { })
        check(registry.fail(a, UsbSerialFailureKind.READ_FAILED, "read failed") { failures += it }) { "First failure must be visible" }
        check(!registry.fail(a, UsbSerialFailureKind.DETACHED, "detached") { failures += it }) { "Duplicate terminal event escaped" }
        check(failures.size == 1 && failures.single().kind == UsbSerialFailureKind.READ_FAILED) {
            "Terminal outcome was not emitted exactly once"
        }
    }

    private fun openFailureUsesRequestGenerationNotPermissionToken() {
        // A later permission request has token=1 but requestGeneration=2.
        val event = usbOpenFailureMap(2L, 3, 9600, UsbSerialFailureKind.PERMISSION_DENIED, "denied")
        check(event["requestGeneration"] == 2L && event["generation"] == 2L) {
            "Open failure lost the current Dart request identity"
        }
        check(event["kind"] == "permission_denied" && event["sessionId"] == 0L) {
            "Open failure was misclassified or given a live session identity"
        }
    }

    private fun closeDuringOpenRejectsLatePublication() {
        val registry = UsbSessionRegistry<FakeConnection>()
        val connection = FakeConnection()
        val publications = AtomicInteger()
        val opened = AtomicReference<UsbSerialAdmission<FakeConnection>?>()
        val workerError = AtomicReference<Throwable?>()
        check(registry.beginRequest(41L))
        val attempt = checkNotNull(registry.beginOpen(41L))
        val openEntered = CountDownLatch(1)
        val finishOpen = CountDownLatch(1)
        val worker = thread(start = true, isDaemon = true, name = "usb-close-during-open-test") {
            try {
                // Models a blocking openDevice/configuration before publication.
                openEntered.countDown()
                check(finishOpen.await(5, TimeUnit.SECONDS))
                opened.set(registry.openIfAdmitted(
                    deviceId = 3,
                    baud = 9600,
                    connection = connection,
                    endpoint = "in",
                    requestGeneration = 41L,
                    startThread = {
                        publications.incrementAndGet()
                        Thread {}
                    },
                    closeConnection = { it.close() },
                ))
            } catch (t: Throwable) {
                workerError.compareAndSet(null, t)
            } finally {
                registry.finishOpen(attempt)
            }
        }
        await(openEntered, "fake device open")
        val closeReturned = CountDownLatch(1)
        val closeError = AtomicReference<Throwable?>()
        val closer = thread(start = true, isDaemon = true, name = "usb-close-wait-open-test") {
            try {
                registry.close({ it.close() }, openTimeoutMs = 1_000)
            } catch (t: Throwable) {
                closeError.set(t)
            } finally {
                closeReturned.countDown()
            }
        }
        check(!closeReturned.await(50, TimeUnit.MILLISECONDS)) {
            "close returned success before the in-flight open could clean up"
        }
        finishOpen.countDown()
        join(worker, "late open worker")
        join(closer, "close waiting for late open")
        workerError.get()?.let { throw AssertionError("Late open worker failed", it) }
        closeError.get()?.let { throw AssertionError("Close failed after late open cleanup", it) }
        check(registry.current() == null) { "close returned with a current session" }
        val admission = checkNotNull(opened.get())
        check(admission is UsbSerialAdmission.Rejected && admission.closeFailure == null && publications.get() == 0) {
            "A request invalidated during openDevice was published, started reading, or failed cleanup"
        }
        check(connection.closeCalls.get() == 1) { "Late opened connection was not closed exactly once" }
        check(registry.current() == null && !registry.isAdmitted(41L)) {
            "Late open left a current/admitted session after close"
        }
    }

    private fun disposeDuringOpenRejectsLatePublication() {
        val registry = UsbSessionRegistry<FakeConnection>()
        val connection = FakeConnection()
        val publications = AtomicInteger()
        val opened = AtomicReference<UsbSerialAdmission<FakeConnection>?>()
        val workerError = AtomicReference<Throwable?>()
        check(registry.beginRequest(42L))
        val attempt = checkNotNull(registry.beginOpen(42L))
        val openEntered = CountDownLatch(1)
        val finishOpen = CountDownLatch(1)
        val worker = thread(start = true, isDaemon = true, name = "usb-dispose-during-open-test") {
            try {
                openEntered.countDown()
                check(finishOpen.await(5, TimeUnit.SECONDS))
                opened.set(registry.openIfAdmitted(
                    deviceId = 3,
                    baud = 9600,
                    connection = connection,
                    endpoint = "in",
                    requestGeneration = 42L,
                    startThread = {
                        publications.incrementAndGet()
                        Thread {}
                    },
                    closeConnection = { it.close() },
                ))
            } catch (t: Throwable) {
                workerError.compareAndSet(null, t)
            } finally {
                registry.finishOpen(attempt)
            }
        }
        await(openEntered, "fake device open before dispose")
        val disposeReturned = CountDownLatch(1)
        val disposeError = AtomicReference<Throwable?>()
        val disposer = thread(start = true, isDaemon = true, name = "usb-dispose-wait-open-test") {
            try {
                registry.dispose({ it.close() }, openTimeoutMs = 1_000)
            } catch (t: Throwable) {
                disposeError.set(t)
            } finally {
                disposeReturned.countDown()
            }
        }
        check(!disposeReturned.await(50, TimeUnit.MILLISECONDS)) {
            "dispose returned before the in-flight open could clean up"
        }
        finishOpen.countDown()
        join(worker, "disposed late open worker")
        join(disposer, "dispose waiting for late open")
        workerError.get()?.let { throw AssertionError("Disposed late open worker failed", it) }
        disposeError.get()?.let { throw AssertionError("Dispose failed after late open cleanup", it) }
        check(!registry.isEnabled && registry.current() == null) { "dispose did not stop admission" }
        val admission = checkNotNull(opened.get())
        check(admission is UsbSerialAdmission.Rejected && admission.closeFailure == null && publications.get() == 0) {
            "A disposed request was published, started reading, or failed cleanup"
        }
        check(connection.closeCalls.get() == 1) { "Disposed late connection was not closed exactly once" }
        check(!registry.beginRequest(43L) && !registry.isAdmitted(42L) && registry.current() == null) {
            "A disposed host accepted a new or late session"
        }
    }

    private fun closeTimesOutInsteadOfPretendingInFlightOpenReleased() {
        val registry = UsbSessionRegistry<FakeConnection>()
        check(registry.beginRequest(49L))
        val attempt = checkNotNull(registry.beginOpen(49L))
        val failure = try {
            registry.close({ it.close() }, openTimeoutMs = 20)
            null
        } catch (t: Throwable) {
            t
        }
        check(failure is java.io.IOException && failure.message?.contains("open") == true) {
            "A blocked in-flight open was reported as successfully closed"
        }
        check(!registry.beginRequest(49L)) {
            "A stale open request was admitted after close invalidated its generation"
        }
        registry.finishOpen(attempt)
        registry.close({ it.close() }, openTimeoutMs = 20)
    }

    private fun publicationAndCloseAreAtomic() {
        val registry = UsbSessionRegistry<FakeConnection>()
        val connection = FakeConnection()
        val published = AtomicReference<UsbSerialAdmission<FakeConnection>?>()
        val workerError = AtomicReference<Throwable?>()
        check(registry.beginRequest(44L))
        val workerCreating = CountDownLatch(1)
        val finishWorkerCreation = CountDownLatch(1)
        val publisher = thread(start = true, isDaemon = true, name = "usb-publish-test") {
            try {
                published.set(registry.openIfAdmitted(
                    deviceId = 3,
                    baud = 9600,
                    connection = connection,
                    endpoint = "in",
                    requestGeneration = 44L,
                    startThread = {
                        // Hold publication inside the registry lock while close attempts to enter.
                        workerCreating.countDown()
                        check(finishWorkerCreation.await(5, TimeUnit.SECONDS))
                        Thread {}
                    },
                    closeConnection = { it.close() },
                ))
            } catch (t: Throwable) {
                workerError.compareAndSet(null, t)
            }
        }
        await(workerCreating, "publication critical section")
        val closeEntered = CountDownLatch(1)
        val closeReturned = CountDownLatch(1)
        val closer = thread(start = true, isDaemon = true, name = "usb-close-publish-test") {
            closeEntered.countDown()
            try {
                registry.close { it.close() }
            } finally {
                closeReturned.countDown()
            }
        }
        await(closeEntered, "close contender")
        check(!closeReturned.await(100, TimeUnit.MILLISECONDS)) {
            "close crossed an in-progress registry publication"
        }
        finishWorkerCreation.countDown()
        join(publisher, "publisher")
        join(closer, "closer")
        workerError.get()?.let { throw AssertionError("Publication worker failed", it) }
        val admission = checkNotNull(published.get())
        val session = (admission as? UsbSerialAdmission.Accepted)?.session
            ?: error("Publication was rejected")
        check(session.retired && session.closed.get() && registry.current() == null) {
            "close did not retire the atomically published session"
        }
        check(connection.closeCalls.get() == 1) { "Atomically published connection was not closed once" }
    }

    private fun closeConnectionFailurePropagatesAndStillRetires() {
        val registry = UsbSessionRegistry<FakeConnection>()
        val rootCause = java.io.IOException("device close failed")
        val connection = FakeConnection(rootCause)
        check(registry.beginRequest(45L))
        val admission = checkNotNull(registry.openIfAdmitted(
            deviceId = 3,
            baud = 9600,
            connection = connection,
            endpoint = "in",
            requestGeneration = 45L,
            startThread = { Thread {} },
            closeConnection = { it.close() },
        ))
        val session = (admission as? UsbSerialAdmission.Accepted)?.session
            ?: error("Admitted session was rejected")
        val failure = try {
            registry.close { it.close() }
            null
        } catch (t: Throwable) {
            t
        }
        check(failure is java.io.IOException && failure.cause === rootCause) {
            "Native close failure was swallowed or lost its cause: $failure"
        }
        check(failure.message?.contains(session.sessionId.toString()) == true) {
            "Close failure did not identify the session"
        }
        check(registry.current() == null && session.retired && !session.closed.get()) {
            "A close failure must retire admission but retain the unconfirmed physical close"
        }
        check(connection.closeCalls.get() == 1) { "Physical close was attempted more than once" }
    }

    private fun failedCloseCanBeRetriedWithoutFalseSuccess() {
        val registry = UsbSessionRegistry<FailOnceConnection>()
        val rootCause = java.io.IOException("transient close failure")
        val connection = FailOnceConnection(rootCause)
        registry.beginRequest(47L)
        val admission = registry.openIfAdmitted(
            deviceId = 3,
            baud = 9600,
            connection = connection,
            endpoint = "in",
            requestGeneration = 47L,
            startThread = { Thread {} },
            closeConnection = { it.close() },
        )
        val session = (admission as? UsbSerialAdmission.Accepted)?.session
            ?: error("Admitted session was rejected")
        val first = try {
            registry.close { it.close() }
            null
        } catch (t: Throwable) {
            t
        }
        check(first is java.io.IOException && first.cause === rootCause) {
            "First close did not expose the physical failure"
        }
        check(!session.closed.get() && registry.current() == null) {
            "Failed close was marked complete or left current"
        }

        registry.close { it.close() }
        check(connection.closeCalls.get() == 2 && session.closed.get()) {
            "Retry did not finish the same physical close"
        }
        registry.close { it.close() }
        check(connection.closeCalls.get() == 2) {
            "Confirmed idempotent close retried the physical handle"
        }
    }

    private fun terminalCloseFailureIsVisibleExactlyOnce() {
        val registry = UsbSessionRegistry<FailOnceConnection>()
        val connection = FailOnceConnection(java.io.IOException("close failed after read failure"))
        val failures = mutableListOf<UsbSerialFailure>()
        val session = registry.open(3, 9600, connection, "in", startThread = { Thread {} }, closeConnection = { it.close() })
        check(registry.fail(
            session,
            UsbSerialFailureKind.READ_FAILED,
            "read failed",
            closeConnection = { it.close() },
            emit = { failures += it },
        )) {
            "Read failure must be visible even when close also fails"
        }
        check(!registry.fail(session, UsbSerialFailureKind.DETACHED, "late detach") { failures += it }) {
            "Close failure produced a duplicate terminal event"
        }
        check(connection.closeCalls.get() == 1 && !session.closed.get()) {
            "Terminal failure did not retain the unconfirmed physical close: calls=${connection.closeCalls.get()}, closed=${session.closed.get()}"
        }
        check(failures.size == 1 && failures.single().reason.contains("close failed after read failure")) {
            "Terminal close failure was not observable in the single failure event: $failures"
        }
        check(registry.current() == null && !session.closed.get()) {
            "Terminal close failure leaked the session or claimed it closed"
        }
        registry.close { it.close() }
        check(session.closed.get() && failures.size == 1) {
            "Close retry did not finish cleanup without duplicating the terminal event"
        }
    }

    private fun rejectedOpenCloseFailureIsReturnedAndRetryable() {
        val registry = UsbSessionRegistry<FailOnceConnection>()
        val rootCause = java.io.IOException("late connection close failed")
        val connection = FailOnceConnection(rootCause)
        val publications = AtomicInteger()
        check(registry.beginRequest(46L))
        registry.close { it.close() }
        val admission = registry.openIfAdmitted(
            deviceId = 3,
            baud = 9600,
            connection = connection,
            endpoint = "in",
            requestGeneration = 46L,
            startThread = {
                publications.incrementAndGet()
                Thread {}
            },
            closeConnection = { it.close() },
        )
        check(admission is UsbSerialAdmission.Rejected && admission.closeFailure === rootCause) {
            "Rejected open hid its physical close failure"
        }
        check(publications.get() == 0 && connection.closeCalls.get() == 1 && registry.current() == null) {
            "Rejected open published, leaked, or retried its connection"
        }
        registry.close { it.close() }
        check(connection.closeCalls.get() == 2) {
            "Rejected open's failed physical close was not retained for retry"
        }
    }

    private fun publicationCleanupOwnershipPreventsHostDoubleClose() {
        val registry = UsbSessionRegistry<FailOnceConnection>()
        val connection = FailOnceConnection(java.io.IOException("transient cleanup failure"))
        val startFailure = IllegalStateException("thread start failed")
        registry.beginRequest(48L)
        val failure = try {
            registry.openIfAdmitted(
                deviceId = 3,
                baud = 9600,
                connection = connection,
                endpoint = "in",
                requestGeneration = 48L,
                startThread = { throw startFailure },
                closeConnection = { it.close() },
            )
            null
        } catch (t: Throwable) {
            t
        }
        check(failure === startFailure) { "Publication failure was replaced: $failure" }
        check(connection.closeCalls.get() == 1 && registry.current() == null) {
            "Publication cleanup did not attempt exactly one close"
        }
        check(registry.tookCleanupOwnership(connection)) {
            "Host could not learn that registry already owned cleanup"
        }
        check(!registry.tookCleanupOwnership(connection)) {
            "Cleanup ownership acknowledgement was not one-shot"
        }
        registry.close { it.close() }
        check(connection.closeCalls.get() == 2) {
            "Host double-close or lost retry changed physical close count"
        }
    }

    private class FailOnceConnection(private val closeFailure: Throwable) {
        val closeCalls = AtomicInteger()

        fun close() {
            if (closeCalls.incrementAndGet() == 1) throw closeFailure
        }
    }

    private class FakeConnection(private val closeFailure: Throwable? = null) {
        val closeCalls = AtomicInteger()

        fun close() {
            closeCalls.incrementAndGet()
            closeFailure?.let { throw it }
        }
    }

    private fun join(worker: Thread, description: String) {
        worker.join(5_000)
        check(!worker.isAlive) { "Timed out joining $description" }
    }

    private fun await(latch: CountDownLatch, description: String) {
        check(latch.await(5, TimeUnit.SECONDS)) { "Timed out waiting for $description" }
    }
}
