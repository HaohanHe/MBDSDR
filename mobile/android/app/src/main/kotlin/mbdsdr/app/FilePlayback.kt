package mbdsdr.app

/**
 * Pure file-playback state. Android AudioTrack/RandomAccessFile stay in MainActivity and are
 * supplied as per-generation payloads, readers, writers and cleanup callbacks.
 */
internal data class FilePcmSource(val dataOffset: Long, val dataLength: Long)

/** Headerless files are raw PCM; RIFF/WAVE files must contain a bounded, non-empty data chunk. */
internal fun parseFilePcm(fileLength: Long, readAt: (Long, ByteArray) -> Int): FilePcmSource {
    if (fileLength <= 0L) throw java.io.IOException("empty audio file")
    fun readFully(offset: Long, size: Int): ByteArray {
        if (offset < 0L || size < 0 || offset > fileLength - size) {
            throw java.io.IOException("truncated audio header at offset $offset")
        }
        val bytes = ByteArray(size)
        var cursor = 0
        while (cursor < size) {
            val chunk = bytes.copyOfRange(cursor, size)
            val count = readAt(offset + cursor, chunk)
            if (count <= 0) throw java.io.IOException("truncated audio header at offset ${offset + cursor}")
            chunk.copyInto(bytes, cursor, 0, count)
            cursor += count
        }
        return bytes
    }
    fun uint32Le(bytes: ByteArray): Long =
        (bytes[0].toLong() and 0xff) or
            ((bytes[1].toLong() and 0xff) shl 8) or
            ((bytes[2].toLong() and 0xff) shl 16) or
            ((bytes[3].toLong() and 0xff) shl 24)

    if (String(readFully(0L, 4), Charsets.US_ASCII) != "RIFF") {
        return FilePcmSource(dataOffset = 0L, dataLength = fileLength)
    }
    if (String(readFully(8L, 4), Charsets.US_ASCII) != "WAVE") {
        throw java.io.IOException("malformed RIFF/WAVE header")
    }
    var offset = 12L
    while (fileLength - offset >= 8L) {
        val header = readFully(offset, 8)
        val chunkSize = uint32Le(header.copyOfRange(4, 8))
        val payloadOffset = offset + 8L
        if (chunkSize > fileLength - payloadOffset) {
            throw java.io.IOException("truncated RIFF chunk at offset $offset")
        }
        if (String(header.copyOfRange(0, 4), Charsets.US_ASCII) == "data") {
            if (chunkSize == 0L) throw java.io.IOException("RIFF/WAVE data chunk is empty")
            return FilePcmSource(payloadOffset, chunkSize)
        }
        offset = payloadOffset + chunkSize + (chunkSize and 1L)
    }
    throw java.io.IOException("RIFF/WAVE has no data chunk")
}

internal enum class PlaybackDrainResult { COMPLETED, RETIRED, FAILED }

internal data class PlaybackFailure(
    val position: PlaybackPosition,
    val reason: String
)

internal data class PlaybackPosition(
    val positionMs: Int,
    val durationMs: Int,
    val playing: Boolean,
    val generation: Long = 0L,
    val revision: Long = 0L,
    val terminalState: PlaybackSession.State? = null,
    val failureReason: String? = null
)

internal fun PlaybackPosition.toMethodMap(generation: Long): Map<String, Any?> = mapOf(
    "generation" to generation,
    "revision" to revision,
    "positionMs" to positionMs,
    "durationMs" to durationMs,
    "playing" to playing,
    "terminalState" to terminalState?.name?.lowercase(),
    "reason" to failureReason
)

internal class PlaybackSession<T> internal constructor(
    val generation: Long,
    val sampleRate: Int,
    val totalBytes: Long,
    val payload: T
) {
    internal enum class State { RUNNING, PAUSED, COMPLETED, STOPPED, FAILED }

    internal var state: State = State.RUNNING
    internal var bytesWritten: Long = 0L
    internal var revision: Long = 0L
    internal var completionEmitted: Boolean = false
    internal var failureEmitted: Boolean = false
    internal var terminalEmitted: Boolean = false
    internal var failureReason: String? = null

    // A writer holds this only while one platform write is admitted. Replacement retires the
    // platform payload first (to unblock AudioTrack.write), then drains this barrier before it
    // publishes the next generation.
    internal val writeBarrier: Any = Any()
}

/** Owns the current generation and rejects every operation aimed at an older one. */
internal class PlaybackRegistry<T> {
    private val stateLock = Any()
    private val transitionLock = Any()
    private var nextGeneration = 0L
    private var publishedGeneration = 0L
    private var current: PlaybackSession<T>? = null

    fun createSession(sampleRate: Int, totalBytes: Long, payload: T): PlaybackSession<T> =
        synchronized(stateLock) {
            PlaybackSession(
                generation = ++nextGeneration,
                sampleRate = sampleRate.coerceAtLeast(1),
                totalBytes = totalBytes.coerceAtLeast(0L),
                payload = payload
            )
        }

    fun publish(session: PlaybackSession<T>, retire: (T) -> Unit): PlaybackSession<T>? =
        synchronized(transitionLock) {
            val previous = synchronized(stateLock) {
                check(session.generation > publishedGeneration) { "Playback generation already published" }
                current.also { previous ->
                    if (previous != null &&
                        previous.state != PlaybackSession.State.COMPLETED &&
                        previous.state != PlaybackSession.State.STOPPED &&
                        previous.state != PlaybackSession.State.FAILED
                    ) {
                        previous.state = PlaybackSession.State.STOPPED
                        previous.failureReason = "replaced"
                        previous.revision++
                    }
                }
            }
            // Cleanup failure keeps the old session as the retry owner. Publishing B here
            // would orphan A's still-open track/file and make the failure unrecoverable.
            previous?.let { retire(it.payload) }
            // No old write can still be executing when the new generation becomes visible.
            previous?.let { synchronized(it.writeBarrier) { } }
            synchronized(stateLock) {
                current = session
                publishedGeneration = session.generation
            }
            previous
        }

    fun pause(session: PlaybackSession<T>): Boolean = synchronized(stateLock) {
        if (current !== session || session.state != PlaybackSession.State.RUNNING) false
        else {
            session.state = PlaybackSession.State.PAUSED
            session.revision++
            true
        }
    }

    fun pauseCurrent(): Boolean = synchronized(stateLock) {
        val session = current
        if (session == null || session.state != PlaybackSession.State.RUNNING) false
        else {
            session.state = PlaybackSession.State.PAUSED
            session.revision++
            true
        }
    }

    fun resume(session: PlaybackSession<T>): Boolean = synchronized(stateLock) {
        if (current !== session || session.state != PlaybackSession.State.PAUSED) false
        else {
            session.state = PlaybackSession.State.RUNNING
            session.revision++
            true
        }
    }

    fun resumeCurrent(): Boolean = synchronized(stateLock) {
        val session = current
        if (session == null || session.state != PlaybackSession.State.PAUSED) false
        else {
            session.state = PlaybackSession.State.RUNNING
            session.revision++
            true
        }
    }

    fun stop(session: PlaybackSession<T>, retire: (T) -> Unit): Boolean =
        synchronized(transitionLock) {
            val target = synchronized(stateLock) {
                if (current !== session) null
                else {
                    if (session.state != PlaybackSession.State.COMPLETED &&
                        session.state != PlaybackSession.State.STOPPED &&
                        session.state != PlaybackSession.State.FAILED
                    ) {
                        session.state = PlaybackSession.State.STOPPED
                        session.failureReason = "stopped"
                        session.revision++
                    }
                    session
                }
            } ?: return false
            retire(target.payload)
            synchronized(target.writeBarrier) { }
            synchronized(stateLock) {
                if (current === target) current = null
            }
            true
        }

    fun stopCurrent(retire: (T) -> Unit): PlaybackSession<T>? =
        synchronized(transitionLock) {
            val target = synchronized(stateLock) {
                current?.also {
                    if (it.state != PlaybackSession.State.COMPLETED &&
                        it.state != PlaybackSession.State.STOPPED &&
                        it.state != PlaybackSession.State.FAILED
                    ) {
                        it.state = PlaybackSession.State.STOPPED
                        it.failureReason = "stopped"
                        it.revision++
                    }
                }
            }
            if (target != null) {
                retire(target.payload)
                synchronized(target.writeBarrier) { }
                synchronized(stateLock) {
                    if (current === target) current = null
                }
            }
            target
        }

    fun position(): PlaybackPosition = synchronized(stateLock) {
        val session = current ?: return PlaybackPosition(0, 0, playing = false)
        positionOf(session)
    }

    internal fun awaitRunning(session: PlaybackSession<T>, sleep: (Long) -> Unit): Boolean {
        while (true) {
            val state = synchronized(stateLock) {
                if (current !== session) return false
                session.state
            }
            when (state) {
                PlaybackSession.State.RUNNING -> return true
                PlaybackSession.State.PAUSED -> sleep(20L)
                else -> return false
            }
        }
    }

    internal fun write(
        session: PlaybackSession<T>,
        buffer: ByteArray,
        offset: Int,
        length: Int,
        writer: (ByteArray, Int, Int) -> Int
    ): Int? = synchronized(session.writeBarrier) {
        require(offset >= 0 && length > 0 && offset <= buffer.size - length) {
            "Invalid write window: offset=$offset length=$length capacity=${buffer.size}"
        }
        val writable = synchronized(stateLock) {
            current === session && session.state == PlaybackSession.State.RUNNING
        }
        if (!writable) null else writer(buffer, offset, length)
    }

    internal fun advance(
        session: PlaybackSession<T>,
        byteCount: Int,
        emitPosition: (PlaybackPosition) -> Unit
    ): Boolean = synchronized(stateLock) {
        if (current !== session ||
            session.state == PlaybackSession.State.STOPPED ||
            session.state == PlaybackSession.State.COMPLETED ||
            session.state == PlaybackSession.State.FAILED
        ) false
        else {
            require(byteCount > 0) { "Playback progress must be positive" }
            session.bytesWritten += byteCount
            session.revision++
            // Emit under the same lock as publication so replacement cannot interleave between
            // updating this generation's counters and sending its event.
            emitPosition(positionOf(session))
            true
        }
    }

    internal fun complete(session: PlaybackSession<T>, emitComplete: () -> Unit): Boolean =
        synchronized(stateLock) {
            if (current !== session ||
                session.state != PlaybackSession.State.RUNNING ||
                session.bytesWritten != session.totalBytes
            ) false
            else {
                session.state = PlaybackSession.State.COMPLETED
                session.revision++
                if (!session.terminalEmitted) {
                    session.terminalEmitted = true
                    session.completionEmitted = true
                    emitComplete()
                }
                true
            }
        }

    internal fun cleanupFail(
        session: PlaybackSession<T>,
        reason: String,
        emitFailure: (PlaybackFailure) -> Unit,
    ): Boolean = synchronized(stateLock) {
        if (current !== session) return false
        session.state = PlaybackSession.State.FAILED
        session.failureReason = reason
        session.revision++
        if (!session.failureEmitted) {
            session.failureEmitted = true
            session.terminalEmitted = true
            emitFailure(PlaybackFailure(positionOf(session), reason))
        }
        true
    }

    internal fun fail(
        session: PlaybackSession<T>,
        reason: String,
        emitFailure: (PlaybackFailure) -> Unit
    ): Boolean = synchronized(stateLock) {
        if (current !== session ||
            session.state == PlaybackSession.State.STOPPED ||
            session.state == PlaybackSession.State.COMPLETED ||
            session.state == PlaybackSession.State.FAILED ||
            session.terminalEmitted
        ) false
        else {
            session.state = PlaybackSession.State.FAILED
            session.failureReason = reason
            session.revision++
            session.failureEmitted = true
            session.terminalEmitted = true
            emitFailure(PlaybackFailure(positionOf(session), reason))
            true
        }
    }

    /**
     * Completes only after the platform has presented every acknowledged frame. Pause suspends
     * both completion and timeout accounting; stop/replacement invalidates the wait immediately.
     * The head is sampled under the publication lock so retirement cannot release the track
     * between the generation check and the platform query.
     */
    internal fun completeAfterPlayback(
        session: PlaybackSession<T>,
        targetFrames: Long,
        initialHeadFrames: Int,
        timeoutMs: Long,
        pollMs: Long,
        nowMs: () -> Long,
        playbackHeadFrames: () -> Int,
        sleep: (Long) -> Unit,
        emitComplete: () -> Unit,
        emitFailure: (PlaybackFailure) -> Unit
    ): PlaybackDrainResult {
        require(timeoutMs > 0L && pollMs > 0L) { "Playback drain bounds must be positive" }
        val startedAt = nowMs()
        var pausedAt: Long? = null
        var pausedDurationMs = 0L
        while (true) {
            val shouldWait = synchronized(stateLock) {
                if (current !== session ||
                    session.state == PlaybackSession.State.STOPPED ||
                    session.state == PlaybackSession.State.COMPLETED ||
                    session.state == PlaybackSession.State.FAILED
                ) return PlaybackDrainResult.RETIRED

                val now = nowMs()
                when (session.state) {
                    PlaybackSession.State.PAUSED -> {
                        if (pausedAt == null) pausedAt = now
                        true
                    }
                    PlaybackSession.State.RUNNING -> {
                        pausedAt?.let {
                            pausedDurationMs += now - it
                            pausedAt = null
                        }
                        if (session.bytesWritten != session.totalBytes) {
                            fail(session, "playback drain requires a fully written source", emitFailure)
                            return PlaybackDrainResult.FAILED
                        }
                        val head = try {
                            playbackHeadFrames()
                        } catch (t: Throwable) {
                            if (t is InterruptedException) return PlaybackDrainResult.RETIRED
                            fail(session, "playback head failed: ${t.javaClass.simpleName}: ${t.message ?: "no message"}", emitFailure)
                            return PlaybackDrainResult.FAILED
                        }
                        // AudioTrack's signed 32-bit frame counter wraps; only this bounded tail
                        // is measured, using unsigned arithmetic from its pre-write origin.
                        val playedFrames = (head.toLong() - initialHeadFrames.toLong()) and 0xffffffffL
                        if (playedFrames >= targetFrames) {
                            return if (complete(session, emitComplete)) {
                                PlaybackDrainResult.COMPLETED
                            } else {
                                PlaybackDrainResult.RETIRED
                            }
                        }
                        if (now - startedAt - pausedDurationMs >= timeoutMs) {
                            fail(
                                session,
                                "playback drain timed out after ${timeoutMs}ms at $playedFrames/$targetFrames frames",
                                emitFailure
                            )
                            return PlaybackDrainResult.FAILED
                        }
                        true
                    }
                    else -> return PlaybackDrainResult.RETIRED
                }
            }
            if (shouldWait) {
                try {
                    sleep(pollMs)
                } catch (t: Throwable) {
                    if (t is InterruptedException) return PlaybackDrainResult.RETIRED
                    fail(session, "playback drain wait failed: ${t.javaClass.simpleName}: ${t.message ?: "no message"}", emitFailure)
                    return PlaybackDrainResult.FAILED
                }
            }
        }
    }

    private fun positionOf(session: PlaybackSession<T>): PlaybackPosition = PlaybackPosition(
        positionMs = ((session.bytesWritten / 2.0 / session.sampleRate) * 1000).toInt(),
        durationMs = ((session.totalBytes / 2.0 / session.sampleRate) * 1000).toInt(),
        playing = session.state == PlaybackSession.State.RUNNING,
        generation = session.generation,
        revision = session.revision,
        terminalState = session.state.takeIf {
            it == PlaybackSession.State.COMPLETED ||
                it == PlaybackSession.State.STOPPED ||
                it == PlaybackSession.State.FAILED
        },
        failureReason = session.failureReason
    )
}

/** Generation-checked pump with all blocking/device behavior injected at the platform edge. */
internal class FilePlaybackPump<T>(
    private val playback: PlaybackRegistry<T>,
    private val session: PlaybackSession<T>,
    private val read: (ByteArray, Int) -> Int,
    private val write: (ByteArray, Int, Int) -> Int,
    private val emitPosition: (PlaybackPosition) -> Unit,
    private val emitComplete: () -> Unit,
    private val emitFailure: (PlaybackFailure) -> Unit,
    private val sleep: (Long) -> Unit,
    private val close: () -> Unit,
    // Android supplies AudioTrack.playbackHeadPosition. Device-free tests may omit it to model
    // an already-presented write; drain behavior tests always inject a deterministic head.
    private val playbackHeadFrames: (() -> Int)? = null,
    private val drainTimeoutMs: Long = 5000L,
    private val drainPollMs: Long = 20L,
    private val nowMs: () -> Long = { System.nanoTime() / 1_000_000L },
    private val bytesPerFrame: Int = 2,
    private val bufferSize: Int = 8192
) {
    init {
        require(bufferSize > 0) { "Playback buffer must not be empty" }
        require(bytesPerFrame > 0) { "Playback frame size must be positive" }
        require(drainTimeoutMs > 0L && drainPollMs > 0L) { "Playback drain bounds must be positive" }
    }

    fun run() {
        try {
            if (session.totalBytes % bytesPerFrame.toLong() != 0L) {
                playback.fail(
                    session,
                    "partial PCM frame: ${session.totalBytes} bytes is not divisible by $bytesPerFrame",
                    emitFailure
                )
                return
            }
            val buffer = ByteArray(bufferSize)
            val head = playbackHeadFrames
            val initialHead = if (head == null) 0 else try {
                head()
            } catch (t: Throwable) {
                if (t is InterruptedException) return
                playback.fail(session, "playback head failed: ${failureDescription(t)}", emitFailure)
                return
            }
            var remaining = session.totalBytes
            while (remaining > 0L) {
                if (!playback.awaitRunning(session, sleep)) return
                val requested = minOf(buffer.size.toLong(), remaining).toInt()
                val byteCount = try {
                    read(buffer, requested)
                } catch (t: Throwable) {
                    if (t is InterruptedException) return
                    playback.fail(session, "read failed: ${failureDescription(t)}", emitFailure)
                    return
                }
                // Pause or replacement may have arrived while the local file was being read.
                if (!playback.awaitRunning(session, sleep)) return
                if (byteCount <= 0) {
                    playback.fail(session, "premature EOF: read $byteCount bytes", emitFailure)
                    return
                }
                if (byteCount > requested) {
                    playback.fail(
                        session,
                        "invalid read count: $byteCount exceeds requested $requested",
                        emitFailure
                    )
                    return
                }
                val written = writeWhenRunning(buffer, byteCount)
                if (written < 0) return
                remaining -= written
            }
            if (remaining == 0L) {
                if (head == null) {
                    // Pause may win after the final acknowledged write. Keep the pump and its
                    // resources alive until completion can win atomically, or cancellation retires
                    // this generation. complete() itself suppresses duplicate terminal emission.
                    while (!playback.complete(session, emitComplete)) {
                        if (!playback.awaitRunning(session, sleep)) return
                    }
                } else {
                    // A successful write only fills the device buffer. Completion waits for the
                    // audible tail; stop/replacement/failure remain cancellable terminal outcomes.
                    playback.completeAfterPlayback(
                        session = session,
                        targetFrames = session.totalBytes / bytesPerFrame.toLong(),
                        initialHeadFrames = initialHead,
                        timeoutMs = drainTimeoutMs,
                        pollMs = drainPollMs,
                        nowMs = nowMs,
                        playbackHeadFrames = head,
                        sleep = sleep,
                        emitComplete = emitComplete,
                        emitFailure = emitFailure
                    )
                }
            }
        } catch (t: Throwable) {
            if (t is InterruptedException) return
            val operation = if (t.stackTrace.firstOrNull()?.methodName == "write") "write" else "playback"
            playback.fail(session, "$operation failed: ${failureDescription(t)}", emitFailure)
        } finally {
            try {
                close()
            } catch (t: Throwable) {
                if (t is InterruptedException) throw t
                playback.cleanupFail(
                    session,
                    "resource close failed: ${failureDescription(t)}",
                    emitFailure,
                )
            }
        }
    }

    private fun writeWhenRunning(buffer: ByteArray, byteCount: Int): Int {
        var offset = 0
        while (offset < byteCount) {
            if (!playback.awaitRunning(session, sleep)) return -1
            val requested = byteCount - offset
            val written = try {
                playback.write(session, buffer, offset, requested, write)
            } catch (t: Throwable) {
                if (t is InterruptedException) return -1
                playback.fail(session, "write failed: ${failureDescription(t)}", emitFailure)
                return -1
            } ?: return -1
            if (written <= 0) {
                playback.fail(session, "write failed: returned $written bytes", emitFailure)
                return -1
            }
            if (written > requested) {
                playback.fail(
                    session,
                    "invalid write count: $written exceeds requested $requested",
                    emitFailure
                )
                return -1
            }
            if (!playback.advance(session, written, emitPosition)) return -1
            offset += written
            // A positive short write acknowledges only this suffix; retry the remaining bytes.
        }
        return offset
    }

    private fun failureDescription(t: Throwable): String =
        "${t.javaClass.simpleName}: ${t.message ?: "no message"}"
}

/** One live-audio generation; failed release stays owned until a later stop retries it. */
internal class LiveStreamGeneration(
    val streamGeneration: Int,
    val setVolume: (Float) -> Unit,
    private val stopTrack: () -> Unit,
    private val releaseTrack: () -> Unit,
) {
    val queue = java.util.concurrent.ArrayBlockingQueue<ByteArray>(3)
    private val lock = Any()
    private var stopped = false
    private var released = false

    val closed: Boolean
        get() = synchronized(lock) { released }

    fun close() = synchronized(lock) {
        if (released) return
        var stopFailure: Throwable? = null
        if (!stopped) {
            try {
                stopTrack()
                stopped = true
            } catch (t: Throwable) {
                stopFailure = t
            }
        }
        var releaseFailure: Throwable? = null
        try {
            releaseTrack()
            released = true
            // A released track no longer needs stop; do not keep a stale stop error alive.
            stopped = true
            stopFailure = null
        } catch (t: Throwable) {
            releaseFailure = t
        }
        val failures = listOfNotNull(stopFailure, releaseFailure)
        if (failures.isNotEmpty()) {
            val primary = java.io.IOException("Live audio resource close failed", failures.first())
            failures.drop(1).forEach(primary::addSuppressed)
            throw primary
        }
    }
}

/** Platform resources with retryable, independently observed cleanup steps. */
internal class FilePlaybackResources(
    private val stopTrack: () -> Unit,
    private val releaseTrack: () -> Unit,
    private val closeFile: () -> Unit,
) {
    @Volatile var thread: Thread? = null
    private val lock = Any()
    private var stopped = false
    private var released = false
    private var fileClosed = false

    val closed: Boolean
        get() = synchronized(lock) { stopped && released && fileClosed }

    fun retire() {
        val interruptFailure = try {
            thread?.interrupt()
            null
        } catch (t: Throwable) {
            t
        }
        val closeFailure = try {
            close()
            null
        } catch (t: Throwable) {
            t
        }
        if (interruptFailure != null || closeFailure != null) {
            val primary = closeFailure ?: interruptFailure!!
            if (interruptFailure != null && interruptFailure !== primary) {
                primary.addSuppressed(interruptFailure)
            }
            throw primary
        }
    }

    fun close() = synchronized(lock) {
        val failures = mutableListOf<Throwable>()
        var stopFailure: Throwable? = null
        if (!stopped) {
            try {
                stopTrack()
                stopped = true
            } catch (t: Throwable) {
                stopFailure = t
            }
        }
        if (!released) {
            try {
                releaseTrack()
                released = true
                stopped = true
                stopFailure = null
            } catch (t: Throwable) {
                failures.add(t)
            }
        }
        stopFailure?.let(failures::add)
        if (!fileClosed) {
            try {
                closeFile()
                fileClosed = true
            } catch (t: Throwable) {
                failures.add(t)
            }
        }
        if (failures.isNotEmpty()) {
            val primary = java.io.IOException("File playback resource close failed", failures.first())
            failures.drop(1).forEach(primary::addSuppressed)
            throw primary
        }
    }
}
