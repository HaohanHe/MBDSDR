package com.mbdsdr.spatial

import com.google.gson.JsonParser
import com.mbdsdr.spatial.task.ARCHIVE_SCHEMA
import com.mbdsdr.spatial.task.ArchiveSaveResult
import com.mbdsdr.spatial.task.ArchiveArtifactSource
import com.mbdsdr.spatial.task.ArchiveStepExecutor
import com.mbdsdr.spatial.task.ObservationArchiveStore
import com.mbdsdr.spatial.task.ObservationArchiveWriter
import com.mbdsdr.spatial.task.ReplayArchive
import com.mbdsdr.spatial.task.StepOutcome
import com.mbdsdr.spatial.task.TaskDataMode
import com.mbdsdr.spatial.task.TaskEvidenceKind
import com.mbdsdr.spatial.task.TaskRunContext
import com.mbdsdr.spatial.task.TaskStepId
import com.mbdsdr.spatial.task.TaskStepState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files
import java.time.Instant

class ArchiveStepExecutorTest {

    private fun root(): File = Files.createTempDirectory("mbdsdr-archive-step").toFile()

    private fun archive(): ReplayArchive = ReplayArchive(
        sourceId = "obs-test",
        sourceLabel = "内置回放档案 · 真实 OTA 采集",
        observedUtc = "2026-12-01T12:00:00Z",
        centerHz = 88_100_000.0,
        sampleRateHz = 1_024_000.0,
        durationS = 0.512,
        frameCount = 4,
        audioLabel = "demod:wfm",
        audioPath = "audio/demod.wav",
        passNames = listOf("ISS"),
        passDetail = "ISS · 2026-12-01T12:20:00Z · 6 min",
        pointing = emptyList(),
        timelineKinds = listOf("record"),
        evidence = "real_hw",
        blockers = emptyList(),
        timeSource = "gnss",
        timePrecision = "ms",
        siteSource = "gnss",
        siteLatDeg = 40.0,
        siteLonDeg = 116.0,
        siteAltM = 50.0,
    )

    private fun allStepsSuccess(): Map<TaskStepId, TaskStepState> =
        TaskStepId.entries.associateWith { TaskStepState.SUCCESS }

    private fun context() = TaskRunContext(TaskDataMode.REPLAY, false, "ISS")

    private fun executor(
        store: ObservationArchiveWriter,
        artifacts: List<ArchiveArtifactSource> = emptyList(),
    ) = ArchiveStepExecutor(
        archive = archive(),
        writer = store,
        stepStates = ::allStepsSuccess,
        artifactSources = { artifacts },
        dataMode = "replay",
        clock = { Instant.parse("2026-12-01T14:20:00Z") },
    )

    @Test
    fun archiveStepWritesRealFileWithChecksumAndReadableEvidence() {
        val root = root()
        val store = ObservationArchiveStore(root)
        val audio = File(root, "demod.wav").apply { writeBytes(ByteArray(128) { it.toByte() }) }

        val outcome = executor(store, listOf(ArchiveArtifactSource(audio.absolutePath, "audio")))
            .execute(TaskStepId.ARCHIVE, context())

        assertTrue("应真实落盘：$outcome", outcome is StepOutcome.Success)
        val success = outcome as StepOutcome.Success
        assertTrue(success.detail.contains("观测档案已落盘"))
        assertTrue(success.detail.contains("sha256"))
        assertEquals(TaskEvidenceKind.ARCHIVE_REPLAY, success.evidence.kind)

        val list = store.list()
        assertEquals(1, list.archives.size)
        val saved = list.archives.first()
        assertEquals("obs-test", saved.source?.sourceId)
        assertEquals("ISS", saved.target?.name)
        assertEquals("pass", saved.target?.kind)
        assertEquals("replay", saved.dataMode)
        assertEquals("SUCCESS", saved.result?.steps?.get("ARCHIVE"))
        assertEquals("SUCCESS", saved.result?.steps?.get("SELECT_TARGET"))
        val artifact = saved.artifacts?.first()
        assertNotNull(artifact)
        assertEquals(128L, artifact?.bytes)
        assertTrue(artifact?.present == true)
        assertEquals(64, artifact?.sha256?.length)
    }

    @Test
    fun archiveStepFailureReportsReasonInsteadOfFakeSuccess() {
        val failing = ObservationArchiveWriter { ArchiveSaveResult.Failed("磁盘只读") }

        val outcome = executor(failing).execute(TaskStepId.ARCHIVE, context())

        assertTrue(outcome is StepOutcome.Failure)
        val failure = outcome as StepOutcome.Failure
        assertTrue(failure.reason.contains("观测档案写入失败"))
        assertTrue(failure.reason.contains("磁盘只读"))
        assertTrue(failure.nextAction.isNotBlank())
    }

    @Test
    fun savedArchiveFileIsParseableJsonAndHasExpectedSchema() {
        val root = root()
        val store = ObservationArchiveStore(root)
        val outcome = executor(store).execute(TaskStepId.ARCHIVE, context())
        assertTrue(outcome is StepOutcome.Success)

        val file = root.listFiles()!!.single { it.name.endsWith(".observation.json") }
        val json = JsonParser.parseString(file.readText(Charsets.UTF_8)).asJsonObject
        assertEquals(ARCHIVE_SCHEMA, json.get("schema").asString)
        assertEquals("obs-test", json.getAsJsonObject("source").get("source_id").asString)
        assertEquals("2026-12-01T12:00:00Z", json.get("observed_utc").asString)
    }
}
