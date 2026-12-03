package mbdsdr.app

import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference
import kotlin.concurrent.thread

/** Dependency-free JVM acceptance test; run PlaybackGenerationTest.main from the test runtime. */
internal object PlaybackGenerationTest {
    @JvmStatic
    fun main(args: Array<String>) {
        shortSourceFailsInsteadOfCompleting()
        invalidReadCountFailsInsteadOfCompleting()
        throwingReadAndWriteFailWithoutCompleting()
        shortWritesCompleteWithExactProgress()
        bufferedTailDrainTimesOutInsteadOfCompleting()
        stereoDrainCountsFramesInsteadOfBytes()
        playbackHeadWrapStillDrainsEveryFrameBeforeCompletion()
        pausedDrainSuspendsTimeoutUntilResume()
        stopAndReplacementCancelBufferedTailDrain()
        partialPcmFrameFailsInsteadOfInventingCompletion()
        pauseAfterFinalWriteWaitsForResumeBeforeCompleting()
        nonPositiveWritesFailWithoutInventingProgress()
        invalidWriteCountsFailWithoutCompleting()
        positionSnapshotsCarryMonotonicRevisionAndTerminalTruth()
        stopAndReplacementCannotRewriteTerminalOutcomes()
        failedStopRetainsSameSessionForRetry()
        failedReplacementCleanupDoesNotPublishNewSession()
        fileResourcesRetryOnlyFailedCleanupSteps()
        liveResourcesRetainFailedReleaseForRetry()
        pumpCleanupFailureIsVisibleAndRetainsRetryOwner()
        rawPcmUsesActualFileLengthAndRiffRequiresData()
        stoppedSessionKeepsItsReasonAndEmitsNoTerminalEvent()
        replacedPausedGenerationCannotWriteOrEmitIntoCurrentGeneration()
        replacementDrainsInFlightWriteBeforePublishingNextGeneration()
        println("PASS PlaybackGenerationTest")
    }

    private fun shortSourceFailsInsteadOfCompleting() {
        val playback = PlaybackRegistry<FakeResources>()
        val resources = FakeResources(CountDownLatch(1))
        val events = RecordingEmitter()
        val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = resources)
        val read = { _: ByteArray, _: Int -> -1 }
        val pump = FilePlaybackPump(
            playback = playback,
            session = session,
            read = read,
            write = { _, _, _ -> error("No PCM may be written") },
            emitPosition = events::position,
            emitComplete = events::complete,
            emitFailure = events::failure,
            sleep = { error("Playback must not pause") },
            close = resources::close
        )

        playback.publish(session) { resources.close() }
        pump.run()

        check(events.completions.get() == 0) { "Short source reported successful completion" }
        check(events.failures.size == 1) { "Short source must report one failure" }
        check(events.failures.single().position.positionMs == 0) { "Failure invented playback progress" }
        check(events.failures.single().reason.contains("EOF")) { "Failure must identify premature EOF" }
        check(session.state == PlaybackSession.State.FAILED) { "Short source session must be FAILED" }
        check(session.failureReason?.contains("EOF") == true) { "FAILED session must retain its reason" }
        check(resources.closeCount.get() == 1) { "Failed source resources must close once" }
    }

    private fun invalidReadCountFailsInsteadOfCompleting() {
        val playback = PlaybackRegistry<FakeResources>()
        val resources = FakeResources(CountDownLatch(1))
        val events = RecordingEmitter()
        val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = resources)
        val pump = FilePlaybackPump(
            playback = playback,
            session = session,
            read = { _, requested -> requested + 1 },
            write = { _, _, _ -> error("Invalid PCM must not be written") },
            emitPosition = events::position,
            emitComplete = events::complete,
            emitFailure = events::failure,
            sleep = { error("Playback must not pause") },
            close = resources::close
        )

        playback.publish(session) { resources.close() }
        pump.run()

        check(events.completions.get() == 0) { "Invalid read count reported completion" }
        check(events.failures.size == 1) { "Invalid read count must emit one failure" }
        check(events.failures.single().reason.contains("invalid read count")) {
            "Failure must identify the invalid read count"
        }
        check(session.state == PlaybackSession.State.FAILED) { "Invalid read count must FAIL" }
    }

    private fun throwingReadAndWriteFailWithoutCompleting() {
        for (stage in listOf("read", "write")) {
            val playback = PlaybackRegistry<FakeResources>()
            val resources = FakeResources(CountDownLatch(1))
            val events = RecordingEmitter()
            val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = resources)
            val boom = java.io.IOException("$stage device error")
            val pump = FilePlaybackPump(
                playback = playback,
                session = session,
                read = { _, _ ->
                    if (stage == "read") throw boom
                    byteArrayOf(1, 2).copyInto(ByteArray(2))
                    2
                },
                write = { _, _, length ->
                    if (stage == "write") throw boom
                    length
                },
                emitPosition = events::position,
                emitComplete = events::complete,
                emitFailure = events::failure,
                sleep = { error("Playback must not pause") },
                close = resources::close
            )

            playback.publish(session) { resources.close() }
            pump.run()

            check(events.completions.get() == 0) { "$stage exception reported completion" }
            check(events.failures.size == 1) { "$stage exception must emit one failure" }
            check(events.failures.single().reason.startsWith("$stage failed:")) {
                "$stage exception lost its operation context"
            }
            check(!events.failures.single().position.playing) { "$stage failure still reports playing" }
            check(session.state == PlaybackSession.State.FAILED) { "$stage exception must FAIL its session" }
            check(resources.closeCount.get() == 1) { "$stage failure resources must close once" }
        }
    }

    private fun shortWritesCompleteWithExactProgress() {
        val playback = PlaybackRegistry<FakeResources>()
        val resources = FakeResources(CountDownLatch(1))
        val events = RecordingEmitter()
        val session = playback.createSession(sampleRate = 500, totalBytes = 4, payload = resources)
        val pcm = byteArrayOf(1, 2, 3, 4)
        val writes = mutableListOf<Int>()
        val sink = RecordingSink()
        val pump = FilePlaybackPump(
            playback = playback,
            session = session,
            read = { buffer, length -> pcm.copyInto(buffer, endIndex = length); length },
            write = { buffer, offset, length ->
                val count = minOf(1, length)
                val written = sink.write(buffer, offset, count)
                writes += written
                written
            },
            emitPosition = events::position,
            emitComplete = events::complete,
            emitFailure = events::failure,
            sleep = { error("Playback must not pause") },
            close = resources::close
        )

        playback.publish(session) { resources.close() }
        pump.run()

        check(writes == listOf(1, 1, 1, 1)) { "Writer must retry only the unwritten suffix" }
        check(sink.chunks.map { it.toList() } == listOf(listOf<Byte>(1), listOf<Byte>(2), listOf<Byte>(3), listOf<Byte>(4))) {
            "Short writes skipped or duplicated PCM"
        }
        check(session.bytesWritten == 4L) { "Progress must count only acknowledged bytes" }
        check(events.positions.map { it.positionMs } == listOf(1, 2, 3, 4)) {
            "Each short write must publish its exact progress"
        }
        check(events.completions.get() == 1 && events.failures.isEmpty()) {
            "Short writes must eventually complete exactly once without failure"
        }
        check(session.state == PlaybackSession.State.COMPLETED) { "Short writes must COMPLETE" }
    }

    private fun bufferedTailDrainTimesOutInsteadOfCompleting() {
        val playback = PlaybackRegistry<FakeResources>()
        val resources = FakeResources(CountDownLatch(1))
        val events = RecordingEmitter()
        val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = resources)
        val pcm = byteArrayOf(1, 2, 3, 4)
        var nowMs = 0L
        val pump = FilePlaybackPump(
            playback = playback,
            session = session,
            read = { buffer, length -> pcm.copyInto(buffer, endIndex = length); length },
            write = { _, _, length -> length },
            emitPosition = events::position,
            emitComplete = events::complete,
            emitFailure = events::failure,
            sleep = { nowMs += it },
            close = resources::close,
            playbackHeadFrames = { 0 },
            drainTimeoutMs = 100L,
            drainPollMs = 10L,
            nowMs = { nowMs }
        )

        playback.publish(session) { resources.close() }
        pump.run()

        check(events.completions.get() == 0) { "Buffered tail completed before reaching the speaker" }
        check(events.failures.size == 1) { "A stalled playback head must fail honestly" }
        check(events.failures.single().reason.contains("drain timed out")) {
            "Timeout failure must identify the unplayed buffered tail"
        }
        check(session.state == PlaybackSession.State.FAILED) { "Drain timeout must FAIL the session" }
        check(nowMs == 100L) { "Drain timeout must use the injected bounded clock" }
        check(resources.closeCount.get() == 1) { "Timed-out drain must release its resources" }
    }

    private fun stereoDrainCountsFramesInsteadOfBytes() {
        val playback = PlaybackRegistry<FakeResources>()
        val resources = FakeResources(CountDownLatch(1))
        val events = RecordingEmitter()
        val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = resources)
        val pcm = byteArrayOf(1, 2, 3, 4)
        var nowMs = 0L
        var head = 0
        val pump = FilePlaybackPump(
            playback = playback,
            session = session,
            read = { buffer, length -> pcm.copyInto(buffer, endIndex = length); length },
            write = { _, _, length -> length },
            emitPosition = events::position,
            emitComplete = events::complete,
            emitFailure = events::failure,
            sleep = { nowMs += it; head = 1 },
            close = resources::close,
            playbackHeadFrames = { head },
            drainTimeoutMs = 100L,
            drainPollMs = 10L,
            nowMs = { nowMs },
            bytesPerFrame = 4
        )

        playback.publish(session) { resources.close() }
        pump.run()

        check(events.completions.get() == 1 && events.failures.isEmpty()) {
            "One complete stereo frame must drain as one frame, not two mono frames"
        }
        check(nowMs == 10L) { "Stereo drain used the wrong playback-head target" }
    }

    private fun playbackHeadWrapStillDrainsEveryFrameBeforeCompletion() {
        val playback = PlaybackRegistry<FakeResources>()
        val resources = FakeResources(CountDownLatch(1))
        val events = RecordingEmitter()
        val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = resources)
        val pcm = byteArrayOf(1, 2, 3, 4)
        var nowMs = 0L
        var head = Int.MAX_VALUE - 1
        val pump = FilePlaybackPump(
            playback = playback,
            session = session,
            read = { buffer, length -> pcm.copyInto(buffer, endIndex = length); length },
            write = { _, _, length -> length },
            emitPosition = events::position,
            emitComplete = events::complete,
            emitFailure = events::failure,
            sleep = { nowMs += it; head = if (head == Int.MAX_VALUE) Int.MIN_VALUE else Int.MAX_VALUE },
            close = resources::close,
            playbackHeadFrames = { head },
            drainTimeoutMs = 100L,
            drainPollMs = 10L,
            nowMs = { nowMs }
        )

        playback.publish(session) { resources.close() }
        pump.run()

        check(events.completions.get() == 1 && events.failures.isEmpty()) {
            "Signed playback-head wrap must not lose or invent audible frames"
        }
        check(nowMs == 20L) { "Completion must await both frames across the counter wrap" }
        check(session.state == PlaybackSession.State.COMPLETED) { "Wrapped drain must COMPLETE" }
    }

    private fun pausedDrainSuspendsTimeoutUntilResume() {
        val playback = PlaybackRegistry<FakeResources>()
        val resources = FakeResources(CountDownLatch(1))
        val events = RecordingEmitter()
        val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = resources)
        val pcm = byteArrayOf(1, 2, 3, 4)
        var nowMs = 0L
        var head = 0
        var pauseRequested = false
        val pump = FilePlaybackPump(
            playback = playback,
            session = session,
            read = { buffer, length -> pcm.copyInto(buffer, endIndex = length); length },
            write = { _, _, length -> length },
            emitPosition = events::position,
            emitComplete = events::complete,
            emitFailure = events::failure,
            sleep = {
                nowMs += it
                when {
                    session.state == PlaybackSession.State.RUNNING && !pauseRequested -> {
                        pauseRequested = true
                        check(playback.pause(session)) { "Drain must be pausable after the final write" }
                    }
                    session.state == PlaybackSession.State.PAUSED -> {
                        check(events.completions.get() == 0 && events.failures.isEmpty()) {
                            "Paused drain emitted a terminal outcome"
                        }
                        if (nowMs == 50L) check(playback.resume(session)) { "Paused drain must resume" }
                    }
                    else -> head = if (nowMs == 60L) 1 else 2
                }
            },
            close = resources::close,
            playbackHeadFrames = { head },
            drainTimeoutMs = 35L,
            drainPollMs = 10L,
            nowMs = { nowMs }
        )

        playback.publish(session) { resources.close() }
        pump.run()

        check(events.completions.get() == 1 && events.failures.isEmpty()) {
            "Time spent paused must not consume the audible-tail timeout"
        }
        check(nowMs == 70L) { "Resumed drain did not finish its remaining frames" }
        check(resources.closeCount.get() == 1) { "Resumed drain must close exactly once" }
    }

    private fun stopAndReplacementCancelBufferedTailDrain() {
        for (replace in listOf(false, true)) {
            val playback = PlaybackRegistry<FakeResources>()
            val aResources = FakeResources(CountDownLatch(1))
            val bResources = FakeResources(CountDownLatch(1))
            val events = RecordingEmitter()
            val a = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = aResources)
            val pcm = byteArrayOf(1, 2, 3, 4)
            val drainEntered = CountDownLatch(1)
            val releaseDrain = CountDownLatch(1)
            val pump = FilePlaybackPump(
                playback = playback,
                session = a,
                read = { buffer, length -> pcm.copyInto(buffer, endIndex = length); length },
                write = { _, _, length -> length },
                emitPosition = events::position,
                emitComplete = events::complete,
                emitFailure = events::failure,
                sleep = { drainEntered.countDown(); await(releaseDrain, "tail drain cancellation") },
                close = aResources::close,
                playbackHeadFrames = { 0 },
                drainTimeoutMs = 5_000L,
                drainPollMs = 10L,
                nowMs = { 0L }
            )
            val failure = AtomicReference<Throwable?>()
            playback.publish(a) { aResources.close() }
            val worker = startWorker(pump, failure)
            try {
                await(drainEntered, "buffered tail drain")
                if (replace) {
                    val b = playback.createSession(sampleRate = 1000, totalBytes = 2, payload = bResources)
                    playback.publish(b) {
                        aResources.close()
                        releaseDrain.countDown()
                    }
                    check(playback.position().generation == b.generation) { "Replacement did not publish B" }
                    check(a.failureReason == "replaced") { "Replacement erased A's cancellation reason" }
                } else {
                    check(playback.stop(a) {
                        aResources.close()
                        releaseDrain.countDown()
                    }) { "Current drain must stop" }
                    check(a.failureReason == "stopped") { "Stop erased A's cancellation reason" }
                }
                worker.join(5_000)
                check(!worker.isAlive) { "Cancelled drain did not exit immediately" }
                failure.get()?.let { throw AssertionError("Drain worker failed", it) }
                check(events.completions.get() == 0 && events.failures.isEmpty()) {
                    "Cancelled buffered tail emitted completion or failure"
                }
                check(a.state == PlaybackSession.State.STOPPED) { "Cancelled drain must remain STOPPED" }
                check(aResources.closeCount.get() == 1) { "Cancelled drain resources must close once" }
            } finally {
                releaseDrain.countDown()
                worker.join(5_000)
            }
        }
    }

    private fun partialPcmFrameFailsInsteadOfInventingCompletion() {
        val playback = PlaybackRegistry<FakeResources>()
        val resources = FakeResources(CountDownLatch(1))
        val events = RecordingEmitter()
        val session = playback.createSession(sampleRate = 1000, totalBytes = 3, payload = resources)
        val pcm = byteArrayOf(1, 2, 3)
        val writes = AtomicInteger(0)
        val pump = FilePlaybackPump(
            playback = playback,
            session = session,
            read = { buffer, length -> pcm.copyInto(buffer, endIndex = length); length },
            write = { _, _, length -> writes.addAndGet(length); length },
            emitPosition = events::position,
            emitComplete = events::complete,
            emitFailure = events::failure,
            sleep = { error("Invalid PCM frame must not drain") },
            close = resources::close,
            playbackHeadFrames = { 1 },
            nowMs = { 0L }
        )

        playback.publish(session) { resources.close() }
        pump.run()

        check(writes.get() == 0) { "Partial PCM frame was written as if it were complete" }
        check(events.completions.get() == 0 && events.failures.size == 1) {
            "Partial PCM frame must fail explicitly instead of completing"
        }
        check(events.failures.single().reason.contains("partial PCM frame")) {
            "Failure must identify the incomplete PCM frame"
        }
    }

    private fun pauseAfterFinalWriteWaitsForResumeBeforeCompleting() {
        val playback = PlaybackRegistry<FakeResources>()
        val resources = FakeResources(CountDownLatch(1))
        val events = RecordingEmitter()
        val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = resources)
        val completionWaitEntered = CountDownLatch(1)
        val releasePump = CountDownLatch(1)
        val writes = AtomicInteger(0)
        val pcm = byteArrayOf(1, 2, 3, 4)
        val pump = FilePlaybackPump(
            playback = playback,
            session = session,
            read = { buffer, length -> pcm.copyInto(buffer, endIndex = length); length },
            write = { _, _, length ->
                writes.incrementAndGet()
                length
            },
            emitPosition = { position ->
                events.position(position)
                // advance() has acknowledged the final write before publishing its position.
                if (session.bytesWritten == session.totalBytes) {
                    check(playback.pause(session)) { "Final acknowledged write must be pausable" }
                }
            },
            emitComplete = events::complete,
            emitFailure = events::failure,
            sleep = {
                completionWaitEntered.countDown()
                await(releasePump, "resume after final-write pause")
            },
            close = resources::close
        )
        val failure = AtomicReference<Throwable?>()

        playback.publish(session) { resources.close() }
        val worker = startWorker(pump, failure)
        try {
            await(completionWaitEntered, "completion wait after final-write pause")
            check(worker.isAlive) { "Pump closed while completion was paused" }
            check(writes.get() == 1) { "Final-write pause must not rewrite PCM" }
            check(session.bytesWritten == session.totalBytes) { "Final write was not fully acknowledged" }
            check(session.state == PlaybackSession.State.PAUSED) { "Final-write pause was lost" }
            check(events.completions.get() == 0 && events.failures.isEmpty()) {
                "Paused final write emitted a premature terminal event"
            }
            check(resources.closeCount.get() == 0) { "Paused completion closed its resources early" }

            check(playback.resume(session)) { "Paused final write must resume" }
            releasePump.countDown()
            worker.join(5_000)
            check(!worker.isAlive) { "Resumed pump did not finish" }
            failure.get()?.let { throw AssertionError("Pump thread failed", it) }
            check(session.state == PlaybackSession.State.COMPLETED) { "Resumed final write must COMPLETE" }
            check(events.completions.get() == 1 && events.failures.isEmpty()) {
                "Resumed final write must complete exactly once without failure"
            }
            check(events.events.get() == 2) { "Expected one position and one completion" }
            check(resources.closeCount.get() == 1) { "Completed resources must close exactly once" }

            pump.run()
            check(events.completions.get() == 1) { "Repeated terminal pass duplicated completion" }
            check(resources.closeCount.get() == 1) { "Repeated terminal pass closed resources twice" }
        } finally {
            releasePump.countDown()
            worker.join(5_000)
        }
    }

    private fun nonPositiveWritesFailWithoutInventingProgress() {
        for (result in listOf(0, -1)) {
            val playback = PlaybackRegistry<FakeResources>()
            val resources = FakeResources(CountDownLatch(1))
            val events = RecordingEmitter()
            val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = resources)
            val pump = FilePlaybackPump(
                playback = playback,
                session = session,
                read = { _, _ -> 4 },
                write = { _, _, _ -> result },
                emitPosition = events::position,
                emitComplete = events::complete,
                emitFailure = events::failure,
                sleep = { error("Playback must not pause") },
                close = resources::close
            )

            playback.publish(session) { resources.close() }
            pump.run()

            check(events.completions.get() == 0) { "Write result $result reported completion" }
            check(session.bytesWritten == 0L) { "Write result $result invented progress" }
            check(events.positions.isEmpty()) { "Write result $result emitted a position" }
            check(events.failures.size == 1) { "Write result $result must fail once" }
            check(events.failures.single().reason.contains("write")) { "Failure must identify the write" }
            check(events.failures.single().position.positionMs == 0) { "Failure invented playback progress" }
            check(session.state == PlaybackSession.State.FAILED) { "Write result $result must FAIL" }
        }
    }

    private fun invalidWriteCountsFailWithoutCompleting() {
        for (result in listOf(3, Int.MAX_VALUE)) {
            val playback = PlaybackRegistry<FakeResources>()
            val resources = FakeResources(CountDownLatch(1))
            val events = RecordingEmitter()
            val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = resources)
            val pump = FilePlaybackPump(
                playback = playback,
                session = session,
                read = { _, _ -> 2 },
                write = { _, _, _ -> result },
                emitPosition = events::position,
                emitComplete = events::complete,
                emitFailure = events::failure,
                sleep = { error("Playback must not pause") },
                close = resources::close
            )

            playback.publish(session) { resources.close() }
            pump.run()

            check(events.completions.get() == 0) { "Invalid write count $result reported completion" }
            check(session.bytesWritten == 0L) { "Invalid write count $result advanced progress" }
            check(events.failures.single().reason.contains("invalid write count")) {
                "Invalid write count must be identified explicitly"
            }
            check(session.state == PlaybackSession.State.FAILED) { "Invalid write count must FAIL" }
        }
    }

    private fun positionSnapshotsCarryMonotonicRevisionAndTerminalTruth() {
        for (outcome in listOf("completed", "failed")) {
            val playback = PlaybackRegistry<FakeResources>()
            val resources = FakeResources(CountDownLatch(1))
            val events = RecordingEmitter()
            val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = resources)
            val pump = FilePlaybackPump(
                playback = playback,
                session = session,
                read = { _, _ -> 4 },
                write = { _, _, _ -> if (outcome == "failed") -1 else 4 },
                emitPosition = events::position,
                emitComplete = events::complete,
                emitFailure = events::failure,
                sleep = { error("Playback must not pause") },
                close = resources::close
            )
            playback.publish(session) { resources.close() }
            val initial = playback.position()
            check(initial.generation == session.generation) { "Snapshot lost its generation" }
            check(playback.pause(session)) { "Session must pause" }
            val paused = playback.position()
            check(paused.revision > initial.revision && !paused.playing) { "Pause needs a newer snapshot" }
            check(playback.resume(session)) { "Session must resume" }
            val resumed = playback.position()
            check(resumed.revision > paused.revision && resumed.playing) { "Resume needs a newer snapshot" }
            pump.run()
            val terminal = playback.position()
            check(terminal.revision > resumed.revision) { "Terminal transition needs a newer revision" }
            check(terminal.generation == session.generation) { "Terminal snapshot lost its generation" }
            check(!terminal.playing) { "Terminal snapshot still reports playing" }
            if (outcome == "completed") {
                check(terminal.terminalState == PlaybackSession.State.COMPLETED) { "Completion needs terminal metadata" }
                check(terminal.failureReason == null) { "Completion invented a failure reason" }
                check(events.completions.get() == 1) { "Normal playback must complete once" }
                check(!playback.complete(session) { events.complete() }) { "Duplicate completion escaped suppression" }
                check(!playback.fail(session, "late failure", events::failure)) { "Late failure replaced completion" }
            } else {
                check(terminal.terminalState == PlaybackSession.State.FAILED) { "Failure needs terminal metadata" }
                check(terminal.failureReason == events.failures.single().reason) { "Query erased the failure reason" }
                check(!playback.fail(session, "replacement reason", events::failure)) { "Duplicate failure escaped suppression" }
                check(!playback.complete(session) { events.complete() }) { "Failure was overwritten by completion" }
            }
            check(playback.position() == terminal) { "A stale transition regressed terminal truth" }
            check(resumed.terminalState == null) { "An older snapshot was mutated into a terminal state" }
            check(events.events.get() == if (outcome == "completed") 2 else 1) {
                "Terminal outcome emitted duplicate or unexpected events"
            }
        }
    }

    private fun stopAndReplacementCannotRewriteTerminalOutcomes() {
        for (outcome in listOf("completed", "failed")) {
            for (stopMode in listOf("stop", "stopCurrent")) {
                val playback = PlaybackRegistry<FakeResources>()
                val resources = FakeResources(CountDownLatch(1))
                val events = RecordingEmitter()
                val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = resources)
                val pump = FilePlaybackPump(
                    playback = playback,
                    session = session,
                    read = { _, _ -> 4 },
                    write = { _, _, _ -> if (outcome == "failed") -1 else 4 },
                    emitPosition = events::position,
                    emitComplete = events::complete,
                    emitFailure = events::failure,
                    sleep = { error("Playback must not pause") },
                    close = resources::close
                )
                playback.publish(session) { resources.close() }
                pump.run()
                val terminal = playback.position()
                val stopped = if (stopMode == "stop") {
                    playback.stop(session) { resources.close() }
                } else {
                    playback.stopCurrent { resources.close() } != null
                }
                check(stopped) { "$stopMode must release a terminal current session" }
                check(session.state == terminal.terminalState) { "$stopMode rewrote the $outcome terminal state" }
                check(session.failureReason == terminal.failureReason) { "$stopMode erased the terminal reason" }
                check(session.revision == terminal.revision) { "$stopMode advanced an immutable terminal revision" }
            }

            val playback = PlaybackRegistry<FakeResources>()
            val aResources = FakeResources(CountDownLatch(1))
            val bResources = FakeResources(CountDownLatch(1))
            val events = RecordingEmitter()
            val a = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = aResources)
            val pump = FilePlaybackPump(
                playback = playback,
                session = a,
                read = { _, _ -> 4 },
                write = { _, _, _ -> if (outcome == "failed") -1 else 4 },
                emitPosition = events::position,
                emitComplete = events::complete,
                emitFailure = events::failure,
                sleep = { error("Playback must not pause") },
                close = aResources::close
            )
            playback.publish(a) { aResources.close() }
            pump.run()
            val terminalRevision = a.revision
            val terminalReason = a.failureReason
            val terminalState = a.state
            val b = playback.createSession(sampleRate = 1000, totalBytes = 2, payload = bResources)
            playback.publish(b) { aResources.close() }
            check(a.state == terminalState && a.failureReason == terminalReason && a.revision == terminalRevision) {
                "Replacement rewrote the $outcome terminal outcome"
            }
        }
    }

    private fun failedStopRetainsSameSessionForRetry() {
        val playback = PlaybackRegistry<String>()
        val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = "A")
        playback.publish(session) { }
        val calls = AtomicInteger()
        val failure = try {
            playback.stopCurrent {
                if (calls.incrementAndGet() == 1) error("transient close failure")
            }
            null
        } catch (t: Throwable) {
            t
        }
        check(failure != null) { "Failed physical close was reported as success" }
        check(playback.position().generation == session.generation) {
            "Failed close dropped the only retry owner"
        }
        playback.stopCurrent { calls.incrementAndGet() }
        check(calls.get() == 2 && playback.position().generation == 0L) {
            "Retry did not release the same session exactly once"
        }
    }

    private fun failedReplacementCleanupDoesNotPublishNewSession() {
        val playback = PlaybackRegistry<String>()
        val a = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = "A")
        val b = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = "B")
        playback.publish(a) { }
        val failure = try {
            playback.publish(b) { error("old session close failed") }
            null
        } catch (t: Throwable) {
            t
        }
        check(failure != null) { "Replacement hid old-session cleanup failure" }
        check(playback.position().generation == a.generation) {
            "Replacement published B while A still owned unreleased resources"
        }
        playback.stopCurrent { }
    }

    private fun fileResourcesRetryOnlyFailedCleanupSteps() {
        val calls = mutableListOf<String>()
        var failRelease = true
        val resources = FilePlaybackResources(
            stopTrack = { calls.add("stop") },
            releaseTrack = {
                calls.add("release")
                if (failRelease) {
                    failRelease = false
                    error("release failed once")
                }
            },
            closeFile = { calls.add("file") },
        )
        val failure = try {
            resources.close()
            null
        } catch (t: Throwable) {
            t
        }
        check(failure != null && !resources.closed) { "Partial close was marked complete" }
        check(calls == listOf("stop", "release", "file")) {
            "First close did not attempt every cleanup step: $calls"
        }
        resources.close()
        check(calls == listOf("stop", "release", "file", "release")) {
            "Retry repeated successful cleanup or skipped failed release: $calls"
        }
        check(resources.closed) { "Successful retry did not confirm resource release" }
    }

    private fun liveResourcesRetainFailedReleaseForRetry() {
        val calls = mutableListOf<String>()
        var failRelease = true
        val resources = LiveStreamGeneration(
            streamGeneration = 7,
            setVolume = { },
            stopTrack = { calls.add("stop") },
            releaseTrack = {
                calls.add("release")
                if (failRelease) {
                    failRelease = false
                    error("release failed once")
                }
            },
        )
        val failure = try {
            resources.close()
            null
        } catch (t: Throwable) {
            t
        }
        check(failure != null && !resources.closed) { "Failed live release was marked closed" }
        resources.close()
        check(resources.closed && calls == listOf("stop", "release", "release")) {
            "Live retry repeated successful stop or skipped failed release: $calls"
        }
    }

    private fun pumpCleanupFailureIsVisibleAndRetainsRetryOwner() {
        val playback = PlaybackRegistry<String>()
        val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = "A")
        val events = RecordingEmitter()
        val pump = FilePlaybackPump(
            playback = playback,
            session = session,
            read = { buffer, length -> buffer.fill(1, 0, length); length },
            write = { _, _, length -> length },
            emitPosition = events::position,
            emitComplete = events::complete,
            emitFailure = events::failure,
            sleep = { error("Playback must not pause") },
            close = { error("close failed once") },
        )
        playback.publish(session) { }
        pump.run()
        check(events.completions.get() == 1 && events.failures.size == 1) {
            "Cleanup failure was hidden after audible completion"
        }
        check(events.failures.single().reason.contains("resource close failed")) {
            "Cleanup failure did not reach the playback failure channel"
        }
        check(session.state == PlaybackSession.State.FAILED) {
            "Cleanup failure left playback looking successfully complete"
        }
        check(playback.position().generation == session.generation) {
            "Cleanup failure dropped the retry owner"
        }
        playback.stopCurrent { }
    }

    private fun rawPcmUsesActualFileLengthAndRiffRequiresData() {
        val raw = byteArrayOf(1, 2, 3, 4)
        check(parseFilePcm(raw.size.toLong(), { offset, target -> raw.readChunkAt(offset, target) }) == FilePcmSource(0L, 4L)) {
            "Headerless PCM must use the actual file length from offset zero"
        }

        val riff = riffBytes(chunks = listOf("JUNK" to byteArrayOf(9), "data" to raw))
        check(String(riff.copyOfRange(0, 4), Charsets.US_ASCII) == "RIFF") { "Invalid RIFF test fixture" }
        val source = parseFilePcm(riff.size.toLong(), { offset, target -> riff.readChunkAt(offset, target) })
        check(source == FilePcmSource(30L, 4L)) {
            "RIFF parser must skip aligned metadata and locate the data payload; got $source"
        }

        val malformed = listOf(
            byteArrayOf(),
            "RIFF".toByteArray(),
            riffBytes(chunks = emptyList()),
            riffBytes(chunks = listOf("JUNK" to byteArrayOf(1, 2, 3))),
            riffBytes(chunks = listOf("data" to byteArrayOf())),
            byteArrayOf(*"RIFF".toByteArray(), 0, 0, 0, 0, *"WAVE".toByteArray(), *"data".toByteArray(), -1, -1, -1, -1)
        )
        for (bytes in malformed) {
            val failure = try {
                parseFilePcm(bytes.size.toLong(), { offset, target -> bytes.readChunkAt(offset, target) })
                null
            } catch (t: java.io.IOException) {
                t
            }
            check(failure != null && failure.message?.isNotBlank() == true) {
                "Malformed or empty input must fail explicitly, never complete with zero bytes"
            }
        }
    }

    private fun riffBytes(chunks: List<Pair<String, ByteArray>>): ByteArray {
        val payload = java.io.ByteArrayOutputStream()
        for ((id, bytes) in chunks) {
            payload.write(id.toByteArray(Charsets.US_ASCII))
            payload.write(le32(bytes.size))
            payload.write(bytes)
            if ((bytes.size and 1) != 0) payload.write(0)
        }
        val body = "WAVE".toByteArray(Charsets.US_ASCII) + payload.toByteArray()
        return "RIFF".toByteArray(Charsets.US_ASCII) + le32(body.size) + body
    }

    private fun le32(value: Int): ByteArray = byteArrayOf(
        (value and 0xff).toByte(),
        ((value ushr 8) and 0xff).toByte(),
        ((value ushr 16) and 0xff).toByte(),
        ((value ushr 24) and 0xff).toByte()
    )

    private fun ByteArray.readChunkAt(offset: Long, target: ByteArray): Int {
        val start = offset.toInt()
        val count = minOf(target.size, size - start)
        copyInto(target, 0, start, start + count)
        return count
    }

    private fun stoppedSessionKeepsItsReasonAndEmitsNoTerminalEvent() {
        val playback = PlaybackRegistry<FakeResources>()
        val resources = FakeResources(CountDownLatch(1))
        val session = playback.createSession(sampleRate = 1000, totalBytes = 4, payload = resources)
        playback.publish(session) { resources.close() }

        check(playback.stop(session) { resources.close() }) { "Current session must stop" }
        val events = RecordingEmitter()
        val pump = FilePlaybackPump(
            playback = playback,
            session = session,
            read = { _, _ -> error("Stopped session must not read") },
            write = { _, _, _ -> error("Stopped session must not write") },
            emitPosition = events::position,
            emitComplete = events::complete,
            emitFailure = events::failure,
            sleep = { error("Stopped session must not wait") },
            close = resources::close
        )
        pump.run()

        check(session.state == PlaybackSession.State.STOPPED) { "Cancellation must remain STOPPED" }
        check(session.failureReason == "stopped") { "Cancellation must retain its reason" }
        check(events.events.get() == 0) { "Stopped generation emitted a terminal event" }
        check(!playback.fail(session, "late failure", events::failure)) {
            "A stopped generation must not emit a late failure"
        }
        check(events.events.get() == 0) { "Late failure escaped generation guards" }
    }

    private fun replacedPausedGenerationCannotWriteOrEmitIntoCurrentGeneration() {
        val playback = PlaybackRegistry<FakeResources>()
        val aReadEntered = CountDownLatch(1)
        val aReadRelease = CountDownLatch(1)
        val aSleepEntered = CountDownLatch(1)
        val aSleepRelease = CountDownLatch(1)
        val bReadEntered = CountDownLatch(1)
        val bReadRelease = CountDownLatch(1)
        val aClosed = CountDownLatch(1)
        val bClosed = CountDownLatch(1)
        val aWrites = RecordingSink()
        val bWrites = RecordingSink()
        val aEvents = RecordingEmitter()
        val bEvents = RecordingEmitter()
        val aResources = FakeResources(aClosed)
        val bResources = FakeResources(bClosed)
        val aData = byteArrayOf(0x0a, 0x0a, 0x0a, 0x0a)
        val bData = byteArrayOf(0x0b, 0x0b, 0x0b, 0x0b)
        val aSource = FakeSource(
            chunks = listOf(aData.copyOf(2), aData.copyOfRange(2, 4)),
            readEntered = aReadEntered,
            readRelease = aReadRelease
        )
        val bSource = FakeSource(
            chunks = listOf(bData.copyOf(2), bData.copyOfRange(2, 4)),
            readEntered = bReadEntered,
            readRelease = bReadRelease
        )
        val a = playback.createSession(sampleRate = 1000, totalBytes = aData.size.toLong(), payload = aResources)
        val b = playback.createSession(sampleRate = 1000, totalBytes = bData.size.toLong(), payload = bResources)
        val aPump = FilePlaybackPump(
            playback = playback,
            session = a,
            read = aSource::read,
            write = aWrites::write,
            emitPosition = aEvents::position,
            emitComplete = { aEvents.complete() },
            emitFailure = aEvents::failure,
            sleep = {
                aSleepEntered.countDown()
                await(aSleepRelease, "A paused sleep release")
            },
            close = { aResources.close() }
        )
        val bPump = FilePlaybackPump(
            playback = playback,
            session = b,
            read = bSource::read,
            write = bWrites::write,
            emitPosition = bEvents::position,
            emitComplete = { bEvents.complete() },
            emitFailure = bEvents::failure,
            sleep = { error("B must not be paused in this scenario") },
            close = { bResources.close() }
        )
        val failure = AtomicReference<Throwable?>()

        playback.publish(a) { aResources.close() }
        check(playback.pause(a)) { "A must pause before its worker starts" }
        val aThread = startWorker(aPump, failure)
        await(aSleepEntered, "A paused state")

        playback.publish(b) { aResources.close() }
        val bThread = startWorker(bPump, failure)
        await(bReadEntered, "B first read")
        val bBeforeOldGeneration = playback.position()
        check(!playback.resume(a)) { "Resuming replaced A must not affect B" }
        check(!playback.stop(a) { aResources.close() }) { "Stopping replaced A must not affect B" }
        aSleepRelease.countDown()
        aThread.join(5_000)
        check(!aThread.isAlive) { "Replaced A pump did not exit" }
        failure.get()?.let { throw AssertionError("Pump thread failed", it) }

        check(aWrites.bytes.get() == 0) { "Replaced A wrote PCM after B was published" }
        check(aReadEntered.count == 1L) { "Paused A must not read PCM" }
        check(aEvents.events.get() == 0) { "Replaced A emitted an event after B was published" }
        check(playback.position() == bBeforeOldGeneration) { "Replaced A changed B counters" }
        check(bBeforeOldGeneration.playing) { "Old-generation stop stopped B" }
        check(aResources.closeCount.get() == 1) { "A resources must close exactly once" }
        check(a.state == PlaybackSession.State.STOPPED && a.failureReason == "replaced") {
            "Replaced A must retain STOPPED/replaced without claiming completion"
        }

        bReadRelease.countDown()
        bThread.join(5_000)
        check(!bThread.isAlive) { "B pump did not complete" }
        await(bClosed, "B close")
        failure.get()?.let { throw AssertionError("Pump thread failed", it) }
        bPump.run() // A repeated terminal pass must not duplicate completion.

        check(bWrites.chunks.map { it.toList() } == listOf(bData.copyOf(2).toList(), bData.copyOfRange(2, 4).toList())) {
            "B did not write only its own PCM"
        }
        check(bEvents.completions.get() == 1) { "B completion must emit exactly once" }
        check(bEvents.events.get() == 3) { "B must emit two positions and one completion" }
        check(bEvents.positions.all { it.playing }) { "B position events must describe B as playing" }
        check(bEvents.positions.map { it.positionMs } == listOf(1, 2)) { "B position values are contaminated" }
        with(playback.position()) {
            check(positionMs == 2 && durationMs == 2 && !playing) {
                "B final position must retain B counters and report stopped"
            }
            check(generation == b.generation && terminalState == PlaybackSession.State.COMPLETED) {
                "B final query must retain its generation and terminal completion"
            }
        }
        check(bResources.closeCount.get() == 1) { "B resources must close exactly once" }
        check(b.failureReason == null) { "Normal completion must not retain a failure reason" }
    }

    private fun replacementDrainsInFlightWriteBeforePublishingNextGeneration() {
        val playback = PlaybackRegistry<FakeResources>()
        val aWriteEntered = CountDownLatch(1)
        val aWriteRelease = CountDownLatch(1)
        val aWriteResumed = CountDownLatch(1)
        val aWriteDrainRelease = CountDownLatch(1)
        val aWriteDrained = CountDownLatch(1)
        val aReadEntered = CountDownLatch(1)
        val aReadRelease = CountDownLatch(0)
        val bReadEntered = CountDownLatch(1)
        val bReadRelease = CountDownLatch(0)
        val bWriteEntered = CountDownLatch(1)
        val bThreadStarted = CountDownLatch(1)
        val bReplaceStart = CountDownLatch(1)
        val bPublished = CountDownLatch(1)
        val bStart = CountDownLatch(1)
        val aClosed = CountDownLatch(1)
        val bClosed = CountDownLatch(1)
        val aWrites = RecordingSink()
        val bWrites = RecordingSink()
        val aEvents = RecordingEmitter()
        val bEvents = RecordingEmitter()
        val aResources = FakeResources(aClosed)
        val bResources = FakeResources(bClosed)
        val aData = byteArrayOf(0x0a, 0x0a, 0x0a, 0x0a)
        val bData = byteArrayOf(0x0b, 0x0b, 0x0b, 0x0b)
        val aSource = FakeSource(
            chunks = listOf(aData.copyOf(2), aData.copyOfRange(2, 4)),
            readEntered = aReadEntered,
            readRelease = aReadRelease
        )
        val bSource = FakeSource(
            chunks = listOf(bData.copyOf(2), bData.copyOfRange(2, 4)),
            readEntered = bReadEntered,
            readRelease = bReadRelease
        )
        val a = playback.createSession(sampleRate = 1000, totalBytes = aData.size.toLong(), payload = aResources)
        val b = playback.createSession(sampleRate = 1000, totalBytes = bData.size.toLong(), payload = bResources)
        val aPump = FilePlaybackPump(
            playback = playback,
            session = a,
            read = aSource::read,
            write = { buffer, offset, length ->
                aWriteEntered.countDown()
                await(aWriteRelease, "A writer release by retirement")
                aWriteResumed.countDown()
                // Retirement has run, but the in-flight platform write has not drained yet.
                await(aWriteDrainRelease, "A in-flight write drain")
                aWrites.write(buffer, offset, length)
                aWriteDrained.countDown()
                length
            },
            emitPosition = aEvents::position,
            emitComplete = { aEvents.complete() },
            emitFailure = aEvents::failure,
            sleep = { error("A must not pause in this scenario") },
            close = { aResources.close() }
        )
        val bPump = FilePlaybackPump(
            playback = playback,
            session = b,
            read = bSource::read,
            write = { buffer, offset, length ->
                bWriteEntered.countDown()
                bWrites.write(buffer, offset, length)
            },
            emitPosition = bEvents::position,
            emitComplete = { bEvents.complete() },
            emitFailure = bEvents::failure,
            sleep = { error("B must not pause in this scenario") },
            close = { bResources.close() }
        )
        val failure = AtomicReference<Throwable?>()

        playback.publish(a) { aResources.close() }
        val aThread = startWorker(aPump, failure)
        await(aWriteEntered, "A in-flight writer")
        val bThread = thread(start = true, isDaemon = true, name = "playback-b-test") {
            try {
                bThreadStarted.countDown()
                await(bReplaceStart, "B replacement start")
                playback.publish(b) {
                    aResources.close()
                    aWriteRelease.countDown()
                    await(aWriteResumed, "A writer resumed after retirement")
                }
                bPublished.countDown()
                await(bStart, "B start after drained publication")
                bPump.run()
            } catch (t: Throwable) {
                failure.compareAndSet(null, t)
            }
        }

        try {
            await(bThreadStarted, "B worker start while A write is blocked")
            bReplaceStart.countDown()
            await(aWriteResumed, "A writer release by A retirement")
            check(aResources.closeCount.get() == 1) { "A retirement must close A exactly once" }
            check(aWriteDrained.count == 1L) { "A write must still be in flight during retirement" }
            check(!bPublished.await(1, TimeUnit.SECONDS)) {
                "Publication returned before A's in-flight write drained"
            }
            with(playback.position()) {
                check(positionMs == 0 && durationMs == 2 && !playing) {
                    "Retired A must remain non-playing until the write barrier drains"
                }
                check(generation == a.generation && terminalState == PlaybackSession.State.STOPPED) {
                    "Retired A query must retain STOPPED/replaced metadata"
                }
                check(failureReason == "replaced") { "Retired A query erased its replacement reason" }
            }
            check(bReadEntered.count == 1L) { "B read PCM before A's in-flight write drained" }
            check(bWriteEntered.count == 1L) { "B wrote PCM before A's in-flight write drained" }
            check(bWrites.bytes.get() == 0 && bEvents.events.get() == 0) {
                "B counters changed before A's in-flight write drained"
            }

            aWriteDrainRelease.countDown()
            await(aWriteDrained, "A in-flight write drain")
            await(bPublished, "B publication after A write drain")
            failure.get()?.let { throw AssertionError("Pump or publisher thread failed", it) }
            val bAfterPublication = playback.position()
            with(bAfterPublication) {
                check(positionMs == 0 && durationMs == 2 && playing && terminalState == null) {
                    "B must become visible only after A's in-flight write drained"
                }
                check(generation == b.generation) { "B publication lost its generation" }
            }
            check(bReadEntered.count == 1L && bWriteEntered.count == 1L) {
                "B must remain gated after publication until explicitly released"
            }

            check(!playback.stop(a) { aResources.close() }) { "Stopping replaced A must not affect B" }
            aThread.join(5_000)
            check(!aThread.isAlive) { "Replaced A pump did not exit after its write drained" }
            failure.get()?.let { throw AssertionError("Pump thread failed", it) }
            check(aWrites.chunks.map { it.toList() } == listOf(aData.copyOf(2).toList())) {
                "A must finish only its already-admitted write"
            }
            check(aEvents.events.get() == 0 && aEvents.failures.isEmpty()) {
                "Replaced A emitted position or terminal failure after its write drained"
            }
            check(playback.position() == bAfterPublication) { "Replaced A altered B counters" }
            check(bWrites.bytes.get() == 0 && bEvents.events.get() == 0) {
                "Replaced A altered B write or event counters"
            }
            check(aResources.closeCount.get() == 1) { "A resources must close exactly once" }
        check(a.state == PlaybackSession.State.STOPPED && a.failureReason == "replaced") {
            "Replaced A must retain STOPPED/replaced without claiming completion"
        }

            bStart.countDown()
            await(bReadEntered, "B first read after publication")
            await(bWriteEntered, "B first write after publication")
            bThread.join(5_000)
            check(!bThread.isAlive) { "B pump did not complete" }
            await(bClosed, "B close")
            failure.get()?.let { throw AssertionError("Pump thread failed", it) }
            check(bWrites.chunks.map { it.toList() } == listOf(bData.copyOf(2).toList(), bData.copyOfRange(2, 4).toList())) {
                "B did not write only its own PCM"
            }
            check(bEvents.completions.get() == 1 && bEvents.events.get() == 3) {
                "B must emit two positions and exactly one completion"
            }
            check(bEvents.failures.isEmpty()) { "Full source B must not emit a failure" }
            check(b.state == PlaybackSession.State.COMPLETED) { "Full source B must COMPLETE" }
            check(bEvents.positions.all { it.playing }) { "B position events must describe B as playing" }
            check(bEvents.positions.map { it.positionMs } == listOf(1, 2)) { "B position values are contaminated" }
            with(playback.position()) {
                check(positionMs == 2 && durationMs == 2 && !playing) {
                    "B final position must retain B counters and report stopped"
                }
                check(generation == b.generation && terminalState == PlaybackSession.State.COMPLETED) {
                    "B final query must retain terminal completion"
                }
            }
            check(bResources.closeCount.get() == 1) { "B resources must close exactly once" }
        check(b.failureReason == null) { "Normal completion must not retain a failure reason" }
        } finally {
            aWriteRelease.countDown()
            aWriteDrainRelease.countDown()
            bReplaceStart.countDown()
            bStart.countDown()
            bReadRelease.countDown()
            aThread.join(5_000)
            bThread.join(5_000)
        }
    }

    private fun startWorker(pump: FilePlaybackPump<FakeResources>, failure: AtomicReference<Throwable?>): Thread =
        thread(start = true, isDaemon = true, name = "playback-generation-test") {
            try {
                pump.run()
            } catch (t: Throwable) {
                failure.compareAndSet(null, t)
            }
        }

    private fun await(latch: CountDownLatch, description: String) {
        check(latch.await(5, TimeUnit.SECONDS)) { "Timed out waiting for $description" }
    }

    private class FakeResources(private val closed: CountDownLatch) {
        private val closedOnce = AtomicBoolean(false)
        val closeCount = AtomicInteger(0)

        fun close() {
            if (closedOnce.compareAndSet(false, true)) {
                closeCount.incrementAndGet()
                closed.countDown()
            }
        }
    }

    private class FakeSource(
        private val chunks: List<ByteArray>,
        private val readEntered: CountDownLatch,
        private val readRelease: CountDownLatch
    ) {
        private var next = 0

        fun read(buffer: ByteArray, length: Int): Int {
            readEntered.countDown()
            await(readRelease, "fake source read")
            val chunk = chunks.getOrNull(next) ?: return -1
            next++
            val count = minOf(length, chunk.size)
            chunk.copyInto(buffer, endIndex = count)
            return count
        }
    }

    private class RecordingSink {
        val chunks = mutableListOf<ByteArray>()
        val bytes = AtomicInteger(0)

        fun write(buffer: ByteArray, offset: Int, length: Int): Int {
            chunks += buffer.copyOfRange(offset, offset + length)
            bytes.addAndGet(length)
            return length
        }
    }

    private class RecordingEmitter {
        val events = AtomicInteger(0)
        val completions = AtomicInteger(0)
        val failures = mutableListOf<PlaybackFailure>()
        val positions = mutableListOf<PlaybackPosition>()

        fun position(position: PlaybackPosition) {
            positions += position
            events.incrementAndGet()
        }

        fun complete() {
            completions.incrementAndGet()
            events.incrementAndGet()
        }

        fun failure(failure: PlaybackFailure) {
            failures += failure
            events.incrementAndGet()
        }
    }
}
