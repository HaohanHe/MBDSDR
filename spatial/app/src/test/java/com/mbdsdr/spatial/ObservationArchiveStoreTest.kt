package com.mbdsdr.spatial

import com.mbdsdr.spatial.task.ARCHIVE_SCHEMA
import com.mbdsdr.spatial.task.ArchiveArtifact
import com.mbdsdr.spatial.task.ArchiveDevice
import com.mbdsdr.spatial.task.ArchiveResult
import com.mbdsdr.spatial.task.ArchiveSaveResult
import com.mbdsdr.spatial.task.ArchiveSite
import com.mbdsdr.spatial.task.ArchiveSource
import com.mbdsdr.spatial.task.ArchiveTarget
import com.mbdsdr.spatial.task.ArchiveTime
import com.mbdsdr.spatial.task.ArchiveTuning
import com.mbdsdr.spatial.task.ObservationArchive
import com.mbdsdr.spatial.task.ObservationArchiveStore
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

class ObservationArchiveStoreTest {

    private fun root(): File = Files.createTempDirectory("mbdsdr-archives").toFile()

    private fun archive(
        id: String,
        observedUtc: String? = "2026-12-01T12:00:00Z",
        createdUtc: String = "2026-12-01T14:20:00Z",
    ): ObservationArchive = ObservationArchive(
        schema = ARCHIVE_SCHEMA,
        archiveId = id,
        createdUtc = createdUtc,
        observedUtc = observedUtc,
        dataMode = "replay",
        time = ArchiveTime(observedUtc, "gnss", "ms"),
        site = ArchiveSite("gnss", 40.0, 116.0, 50.0),
        target = ArchiveTarget("ISS", "pass"),
        device = ArchiveDevice(null, null, null),
        tuning = ArchiveTuning(137_500_000.0, 1_024_000.0, 10.0, null),
        artifacts = listOf(
            ArchiveArtifact("/tmp/demod.wav", "audio", 44144, "a".repeat(64), true)
        ),
        result = ArchiveResult(
            summary = "七步任务完成 7/7；目标 ISS；数据 档案回放",
            steps = mapOf("ARCHIVE" to "SUCCESS"),
            blockers = emptyList(),
        ),
        evidence = "real_hw",
        source = ArchiveSource("obs-test", "内置回放档案"),
        notes = listOf("数据来源：档案回放（replay）"),
    )

    @Test
    fun saveThenReadBackReturnsAllFields() {
        val store = ObservationArchiveStore(root())
        val original = archive("spatial-1").normalized()

        val saved = store.save(original)
        assertTrue("写入应成功：$saved", saved is ArchiveSaveResult.Saved)
        val path = (saved as ArchiveSaveResult.Saved).path
        assertTrue(File(path).isFile)
        assertEquals(64, saved.sha256.length)

        val read = store.read("spatial-1")
        assertNull(read.error)
        assertEquals(original, read.archive)
    }

    @Test
    fun listReturnsNewestObservationFirst() {
        val store = ObservationArchiveStore(root())
        store.save(archive("older", observedUtc = "2026-12-01T12:00:00Z"))
        store.save(archive("newer", observedUtc = "2026-12-01T13:00:00Z"))
        store.save(archive("undated", observedUtc = null, createdUtc = "2026-12-01T14:00:00Z"))

        val list = store.list()
        assertEquals(emptyList<String>(), list.problems)
        assertEquals(listOf("undated", "newer", "older"), list.archives.map { it.archiveId })
    }

    @Test
    fun corruptFileIsSkippedAndReportsReason() {
        val root = root()
        File(root, "broken.observation.json").writeText("{not json")
        val store = ObservationArchiveStore(root)

        val list = store.list()
        assertTrue(list.archives.isEmpty())
        assertEquals(1, list.problems.size)
        assertTrue(list.problems.first().contains("broken.observation.json"))

        val read = store.read("broken")
        assertNull(read.archive)
        assertNotNull(read.error)
    }

    @Test
    fun incompatibleSchemaVersionIsRejected() {
        val root = root()
        File(root, "legacy.observation.json")
            .writeText("""{"schema":"mbdsdr.observation/1","archive_id":"legacy"}""")
        val store = ObservationArchiveStore(root)

        val read = store.read("legacy")
        assertNull(read.archive)
        assertTrue(read.error!!.contains("不支持的档案 schema"))
    }

    @Test
    fun unwritableDirectoryReportsReasonInsteadOfSuccess() {
        val parent = root()
        val blocked = File(parent, "not-a-directory").apply { writeText("x") }
        val store = ObservationArchiveStore(blocked)

        val result = store.save(archive("spatial-1"))
        assertTrue(result is ArchiveSaveResult.Failed)
        assertTrue((result as ArchiveSaveResult.Failed).reason.contains("不是目录"))
    }

    /** 反证目标用例：新建 store 实例模拟进程重启，必须还能读回磁盘档案。 */
    @Test
    fun archiveSurvivesNewStoreInstance() {
        val root = root()
        val saved = ObservationArchiveStore(root).save(archive("spatial-restart"))
        assertTrue(saved is ArchiveSaveResult.Saved)

        val reopened = ObservationArchiveStore(root)
        val read = reopened.read("spatial-restart")
        assertNull(read.error)
        assertEquals("spatial-restart", read.archive?.archiveId)
        assertEquals("ISS", read.archive?.target?.name)
        assertEquals(1, reopened.list().archives.size)
    }
}
