package com.mbdsdr.spatial

import com.mbdsdr.spatial.data.BundleParser
import com.mbdsdr.spatial.data.SpatialBundle
import com.mbdsdr.spatial.task.ArchiveStepExecutor
import com.mbdsdr.spatial.task.ObservationArchiveStore
import com.mbdsdr.spatial.task.ObservationTaskSession
import com.mbdsdr.spatial.task.ReplayArchive
import com.mbdsdr.spatial.task.StepOutcome
import com.mbdsdr.spatial.task.TaskDataMode
import com.mbdsdr.spatial.task.TaskDisplayCommand
import com.mbdsdr.spatial.task.TaskDisplayEffect
import com.mbdsdr.spatial.task.TaskEvidenceKind
import com.mbdsdr.spatial.task.TaskRunContext
import com.mbdsdr.spatial.task.TaskStepId
import com.mbdsdr.spatial.task.TaskStepState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.nio.file.Files

class ObservationTaskSessionTest {

    private val archiveStore: ObservationArchiveStore by lazy {
        ObservationArchiveStore(Files.createTempDirectory("mbdsdr-session-archives").toFile())
    }

    private fun bundle(
        withPointing: Boolean = true,
        withAudio: Boolean = true,
        withPasses: Boolean = true,
        withTime: Boolean = true,
    ): SpatialBundle {
        val star = if (withPointing) {
            """{"name":"Sirius","ra_deg":101.2,"dec_deg":-16.7,"mag":-1.4,
               "alt_deg":30.0,"az_deg":120.0,"visible":true}"""
        } else {
            """{"name":"Sirius","ra_deg":101.2,"dec_deg":-16.7,"mag":-1.4,
               "visible":false}"""
        }
        val passes = if (withPasses) {
            """[{"name":"ISS","start_utc":"2026-12-01T12:20:00Z","duration_s":360,
                "max_alt_deg":45.0,"suspect":false}]"""
        } else {
            "[]"
        }
        val time = if (withTime) {
            """{"utc":"2026-12-01T12:00:00Z","source":"gnss","precision":"ms"}"""
        } else {
            """{"utc":null,"source":null,"precision":null}"""
        }
        val audio = if (withAudio) {
            """[{"path":"audio/demod.wav","label":"demod:wfm","utc":"2026-12-01T12:00:00Z"}]"""
        } else {
            "[]"
        }
        val json = """
        {
          "schema":"mbdsdr.spatial/1",
          "observation_id":"obs-test",
          "site":{"lat_deg":40.0,"lon_deg":116.0,"alt_m":50.0,"source":"gnss"},
          "time":$time,
          "sky":{
            "stars":[$star],
            "passes":$passes,
            "total_stars":1,
            "truncated":false,
            "source":"hyg",
            "altaz_source":"geometric",
            "altaz_refraction":false
          },
          "spectrum":{
            "center_freq_hz":137500000.0,
            "sample_rate_hz":1024000.0,
            "frames":[{"at_s":0.0,"db":[-40.0,-30.0]},{"at_s":0.1,"db":[-41.0,-31.0]}],
            "duration_s":10.0,
            "source":"recorded",
            "total_samples":10240000
          },
          "audio":$audio,
          "timeline":[{"kind":"record_start","utc":"2026-12-01T12:00:00Z","samples":0,"detail":{}}],
          "evidence":"real_hw",
          "blockers":[]
        }
        """.trimIndent()
        return BundleParser.parse(json).getOrThrow()
    }

    private fun sessionFor(bundle: SpatialBundle): Pair<ObservationTaskSession, ReplayArchive> {
        val archive = ReplayArchive.fromBundle(bundle, "测试档案")
        val session = ObservationTaskSession()
        session.bindSource(TaskDataMode.REPLAY, archive.sourceId, "测试档案", archive.targetName() ?: "")
        return session to archive
    }

    private fun runStep(
        session: ObservationTaskSession,
        archive: ReplayArchive,
        step: TaskStepId,
        confirmed: Boolean = false,
    ): StepOutcome {
        val ticket = session.requestRun(step) ?: error("步骤 ${step.title} 未能开始")
        val outcome = ArchiveStepExecutor(archive, archiveStore)
            .execute(step, TaskRunContext(TaskDataMode.REPLAY, confirmed, archive.targetName()))
        assertTrue(session.complete(ticket, outcome))
        return outcome
    }

    @Test
    fun archiveRunsAllSevenStepsInOrder() {
        val (session, archive) = sessionFor(bundle())
        for (step in TaskStepId.entries) {
            val outcome = runStep(session, archive, step)
            assertTrue("${step.title} 应成功：$outcome", outcome is StepOutcome.Success)
            assertEquals(TaskStepState.SUCCESS, session.stateOf(step))
            val evidence = session.steps().first { it.id == step }.evidence
            assertEquals(TaskEvidenceKind.ARCHIVE_REPLAY, evidence?.kind)
        }
    }

    @Test
    fun missingPointingRequiresHumanConfirmationThenSucceeds() {
        val (session, archive) = sessionFor(bundle(withPointing = false))
        runStep(session, archive, TaskStepId.SELECT_TARGET)
        runStep(session, archive, TaskStepId.CHECK_PASSES)

        val ticket = session.requestRun(TaskStepId.POINT)!!
        val first = ArchiveStepExecutor(archive, archiveStore)
            .execute(TaskStepId.POINT, TaskRunContext(TaskDataMode.REPLAY, false, null))
        assertTrue(first is StepOutcome.NeedsConfirmation)
        assertTrue(session.complete(ticket, first))
        assertEquals(TaskStepState.NEEDS_CONFIRM, session.stateOf(TaskStepId.POINT))

        val confirmed = session.confirm(TaskStepId.POINT)!!
        val second = ArchiveStepExecutor(archive, archiveStore)
            .execute(TaskStepId.POINT, TaskRunContext(TaskDataMode.REPLAY, true, null))
        assertTrue(second is StepOutcome.Success)
        assertTrue(session.complete(confirmed, second))
        assertEquals(TaskStepState.SUCCESS, session.stateOf(TaskStepId.POINT))
        assertEquals(
            TaskEvidenceKind.USER_CONFIRMED,
            session.steps().first { it.id == TaskStepId.POINT }.evidence?.kind,
        )
    }

    @Test
    fun missingAudioFailsDemodulationWithReasonAndNextAction() {
        val (session, archive) = sessionFor(bundle(withAudio = false))
        runStep(session, archive, TaskStepId.SELECT_TARGET)
        runStep(session, archive, TaskStepId.CHECK_PASSES)
        runStep(session, archive, TaskStepId.POINT)
        runStep(session, archive, TaskStepId.TUNE)
        runStep(session, archive, TaskStepId.RECEIVE_RECORD)

        val outcome = runStep(session, archive, TaskStepId.DEMODULATE)
        assertTrue(outcome is StepOutcome.Failure)
        assertEquals(TaskStepState.FAILED, session.stateOf(TaskStepId.DEMODULATE))
        val snapshot = session.steps().first { it.id == TaskStepId.DEMODULATE }
        assertNotNull(snapshot.reason)
        assertNotNull(snapshot.nextAction)
        assertTrue(snapshot.reason!!.isNotBlank())
        assertTrue(snapshot.nextAction!!.isNotBlank())
    }

    @Test
    fun checkPassesFailsWhenArchiveHasNeitherPassesNorTime() {
        val (session, archive) = sessionFor(bundle(withPasses = false, withTime = false))
        runStep(session, archive, TaskStepId.SELECT_TARGET)
        val outcome = runStep(session, archive, TaskStepId.CHECK_PASSES)
        assertTrue(outcome is StepOutcome.Failure)
        assertEquals(TaskStepState.FAILED, session.stateOf(TaskStepId.CHECK_PASSES))
    }

    @Test
    fun displayPrimitivesNeverChangeStepState() {
        val (session, _) = sessionFor(bundle())
        session.applyDisplay(TaskDisplayCommand.Focus(TaskStepId.ARCHIVE))
        session.applyDisplay(TaskDisplayCommand.Explain(TaskStepId.ARCHIVE, "看起来已经完成了"))
        val effect = session.applyDisplay(TaskDisplayCommand.RequestRun(TaskStepId.ARCHIVE))
        assertEquals(TaskDisplayEffect.RunRequest(TaskStepId.ARCHIVE), effect)
        assertEquals(TaskStepState.NOT_STARTED, session.stateOf(TaskStepId.ARCHIVE))
        assertTrue(session.steps().all { it.state == TaskStepState.NOT_STARTED })
        // 焦点可以给任意步骤，但不会让后面的步骤变成可运行。
        assertFalse(session.canRun(TaskStepId.ARCHIVE))
        assertNull(session.requestRun(TaskStepId.ARCHIVE))
        assertNotNull(session.lastRejection)
    }

    @Test
    fun bindingNewSourceResetsPreviousSuccess() {
        val (session, archive) = sessionFor(bundle())
        runStep(session, archive, TaskStepId.SELECT_TARGET)
        assertEquals(TaskStepState.SUCCESS, session.stateOf(TaskStepId.SELECT_TARGET))

        session.bindSource(TaskDataMode.REPLAY, "obs-other", "另一个档案", "目标 B")
        assertTrue(session.steps().all { it.state == TaskStepState.NOT_STARTED })
        assertEquals("obs-other", session.sourceId)
    }

    @Test
    fun rebindingSameSourceKeepsProgress() {
        val (session, archive) = sessionFor(bundle())
        runStep(session, archive, TaskStepId.SELECT_TARGET)
        session.bindSource(TaskDataMode.REPLAY, archive.sourceId, "测试档案", archive.targetName() ?: "")
        assertEquals(TaskStepState.SUCCESS, session.stateOf(TaskStepId.SELECT_TARGET))
    }
}
