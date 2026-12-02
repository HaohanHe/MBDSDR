package com.mbdsdr.spatial.task

import com.google.gson.Gson
import com.google.gson.JsonParser
import com.google.gson.annotations.SerializedName
import java.io.File
import java.io.FileOutputStream
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest
import java.time.Instant
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.util.Locale
import java.util.UUID

/** 头显观测档案 schema；与桌面 `mbdsdr.observation/1` 区分开，单独演进。 */
const val ARCHIVE_SCHEMA = "mbdsdr.spatial.archive/1"

data class ArchiveTime(
    val utc: String? = null,
    val source: String? = null,
    val precision: String? = null,
)

data class ArchiveSite(
    val source: String? = null,
    @SerializedName("lat_deg") val latDeg: Double? = null,
    @SerializedName("lon_deg") val lonDeg: Double? = null,
    @SerializedName("alt_m") val altM: Double? = null,
)

data class ArchiveTarget(
    val name: String? = null,
    val kind: String? = null,
)

data class ArchiveDevice(
    val driver: String? = null,
    val name: String? = null,
    val serial: String? = null,
)

data class ArchiveTuning(
    @SerializedName("center_freq_hz") val centerFreqHz: Double? = null,
    @SerializedName("sample_rate_hz") val sampleRateHz: Double? = null,
    @SerializedName("duration_s") val durationS: Double? = null,
    @SerializedName("gain_db") val gainDb: Double? = null,
)

data class ArchiveArtifact(
    val path: String,
    val kind: String,
    val bytes: Long? = null,
    val sha256: String? = null,
    val present: Boolean = false,
)

data class ArchiveResult(
    val summary: String,
    val steps: Map<String, String> = emptyMap(),
    val blockers: List<String> = emptyList(),
)

data class ArchiveSource(
    @SerializedName("source_id") val sourceId: String? = null,
    @SerializedName("source_label") val sourceLabel: String? = null,
)

/**
 * 一条已落盘的头显观测档案。
 *
 * 字段口径：观测时间 / 站点 / 目标 / 设备 / 参数 / 产物都只搬运已有数据，
 * 缺失就保持 null，不拿系统时间或 0,0 补。`data_mode` 明确标本条是
 * `live`（实时硬件）、`replay`（内置真实档案回放）还是 `file`（用户 SAF 包）。
 */
data class ObservationArchive(
    val schema: String = ARCHIVE_SCHEMA,
    @SerializedName("archive_id") val archiveId: String = "",
    @SerializedName("created_utc") val createdUtc: String = "",
    @SerializedName("observed_utc") val observedUtc: String? = null,
    @SerializedName("data_mode") val dataMode: String = "replay",
    val time: ArchiveTime? = null,
    val site: ArchiveSite? = null,
    val target: ArchiveTarget? = null,
    val device: ArchiveDevice? = null,
    val tuning: ArchiveTuning? = null,
    val artifacts: List<ArchiveArtifact>? = null,
    val result: ArchiveResult? = null,
    val evidence: String? = null,
    val source: ArchiveSource? = null,
    val notes: List<String>? = null,
) {
    /** 列表排序键：优先观测时刻，缺失时退回创建时刻。 */
    val sortKey: String get() = observedUtc ?: createdUtc

    fun normalized(): ObservationArchive = copy(
        artifacts = artifacts ?: emptyList(),
        notes = notes ?: emptyList(),
    )
}

/** 产物来源：落盘时再计算大小与 SHA-256，读不到就 present=false。 */
data class ArchiveArtifactSource(val path: String, val kind: String)

sealed interface ArchiveSaveResult {
    data class Saved(
        val archive: ObservationArchive,
        val path: String,
        val sha256: String,
    ) : ArchiveSaveResult

    data class Failed(val reason: String) : ArchiveSaveResult
}

data class ArchiveList(
    val archives: List<ObservationArchive>,
    val problems: List<String>,
)

data class ArchiveRead(
    val archive: ObservationArchive?,
    val error: String?,
)

/** 执行器只依赖这个写入口；JVM 单测可注入临时目录实现。 */
fun interface ObservationArchiveWriter {
    fun save(archive: ObservationArchive): ArchiveSaveResult
}

/**
 * 档案存储（纯 Kotlin，JVM 可测）。
 *
 * 目录固定为应用私有 `filesDir/observation-archives`。写入走
 * `<id>.observation.json.tmp` → flush + fsync → 原子替换，随后立即回读校验；
 * 回读失败按写入失败处理并删除坏文件。列表/单条都直接读磁盘，不读进程缓存。
 */
class ObservationArchiveStore(private val root: File) : ObservationArchiveWriter {

    private val gson = Gson()

    override fun save(archive: ObservationArchive): ArchiveSaveResult {
        if (!isSafeId(archive.archiveId)) {
            return ArchiveSaveResult.Failed("档案 ID 非法：${archive.archiveId}")
        }
        if (root.exists() && !root.isDirectory) {
            return ArchiveSaveResult.Failed("档案目录不可用：${root.absolutePath} 不是目录")
        }
        if (!root.exists() && !root.mkdirs()) {
            return ArchiveSaveResult.Failed("无法创建档案目录：${root.absolutePath}")
        }
        if (!root.canWrite()) {
            return ArchiveSaveResult.Failed("档案目录不可写：${root.absolutePath}")
        }

        val target = fileFor(archive.archiveId)
        val tmp = File(root, target.name + ".tmp")
        return try {
            val json = gson.toJson(archive.normalized(), ObservationArchive::class.java)
            FileOutputStream(tmp).use { out ->
                out.write(json.toByteArray(Charsets.UTF_8))
                out.flush()
                out.fd.sync()
            }
            moveIntoPlace(tmp, target)
            val readBack = parse(target).getOrNull()
                ?: run {
                    target.delete()
                    return ArchiveSaveResult.Failed("观测档案写入后回读失败：${target.absolutePath}")
                }
            val sha = sha256(target)
                ?: run {
                    target.delete()
                    return ArchiveSaveResult.Failed("观测档案写入后无法计算 SHA-256：${target.absolutePath}")
                }
            ArchiveSaveResult.Saved(readBack, target.absolutePath, sha)
        } catch (e: Exception) {
            tmp.delete()
            ArchiveSaveResult.Failed(
                "观测档案写入失败（${e.javaClass.simpleName}）：${e.message ?: root.absolutePath}"
            )
        }
    }

    /** 按观测时间倒序；坏文件跳过并逐条给出原因，不静默。 */
    fun list(): ArchiveList {
        if (!root.exists()) return ArchiveList(emptyList(), emptyList())
        if (!root.isDirectory) {
            return ArchiveList(emptyList(), listOf("档案目录不可用：${root.absolutePath} 不是目录"))
        }
        val archives = mutableListOf<ObservationArchive>()
        val problems = mutableListOf<String>()
        val files = root.listFiles()
            ?.filter { it.isFile && it.name.endsWith(SUFFIX) }
            .orEmpty()
        for (file in files) {
            val parsed = parse(file)
            val archive = parsed.getOrNull()
            if (archive == null) {
                problems += "${file.name}：${parsed.exceptionOrNull()?.message ?: "无法读取"}"
            } else {
                archives += archive
            }
        }
        archives.sortWith(
            compareByDescending<ObservationArchive> { it.sortKey }
                .thenByDescending { it.archiveId }
        )
        return ArchiveList(archives, problems)
    }

    /** 单条读取；不存在、坏 JSON、字段缺失、版本不兼容都给出可读原因。 */
    fun read(archiveId: String): ArchiveRead {
        if (!isSafeId(archiveId)) {
            return ArchiveRead(null, "档案 ID 非法：$archiveId")
        }
        val file = fileFor(archiveId)
        if (!file.isFile) return ArchiveRead(null, "档案不存在：$archiveId")
        val parsed = parse(file)
        return ArchiveRead(parsed.getOrNull(), parsed.exceptionOrNull()?.message)
    }

    fun fileFor(archiveId: String): File = File(root, "$archiveId$SUFFIX")

    private fun moveIntoPlace(tmp: File, target: File) {
        try {
            Files.move(
                tmp.toPath(),
                target.toPath(),
                StandardCopyOption.ATOMIC_MOVE,
                StandardCopyOption.REPLACE_EXISTING,
            )
        } catch (_: Exception) {
            // 文件系统不支持原子移动时退化：同目录普通替换，失败仍会向上抛出。
            Files.move(tmp.toPath(), target.toPath(), StandardCopyOption.REPLACE_EXISTING)
        }
    }

    private fun parse(file: File): Result<ObservationArchive> {
        val text = try {
            file.readText(Charsets.UTF_8)
        } catch (e: Exception) {
            return Result.failure(IllegalArgumentException("档案读取失败：${e.message}"))
        }
        if (text.isBlank()) {
            return Result.failure(IllegalArgumentException("档案内容为空"))
        }
        val schema = try {
            JsonParser.parseString(text).asJsonObject.get("schema")?.asString
        } catch (e: Exception) {
            return Result.failure(IllegalArgumentException("档案 JSON 损坏：${e.message}"))
        }
        if (schema == null) {
            return Result.failure(IllegalArgumentException("档案缺少 schema 字段"))
        }
        if (schema != ARCHIVE_SCHEMA) {
            return Result.failure(
                IllegalArgumentException("不支持的档案 schema：$schema（本应用只认 $ARCHIVE_SCHEMA）")
            )
        }
        val parsed = try {
            gson.fromJson(text, ObservationArchive::class.java)
        } catch (e: Exception) {
            return Result.failure(IllegalArgumentException("档案 JSON 损坏：${e.message}"))
        } ?: return Result.failure(IllegalArgumentException("档案没有可解析内容"))
        if (parsed.archiveId.isNullOrBlank()) {
            return Result.failure(IllegalArgumentException("档案缺少 archive_id"))
        }
        return Result.success(parsed.normalized())
    }

    companion object {
        const val SUFFIX = ".observation.json"
        private val SAFE_ID = Regex("[A-Za-z0-9._-]+")

        fun isSafeId(id: String): Boolean =
            id.isNotBlank() && !id.contains("..") && SAFE_ID.matches(id)

        fun sha256(file: File): String? = try {
            val digest = MessageDigest.getInstance("SHA-256")
            file.inputStream().use { input ->
                val buffer = ByteArray(64 * 1024)
                while (true) {
                    val read = input.read(buffer)
                    if (read <= 0) break
                    digest.update(buffer, 0, read)
                }
            }
            digest.digest().joinToString("") { String.format(Locale.US, "%02x", it) }
        } catch (_: Exception) {
            null
        }
    }
}

/**
 * 档案构造：只把会话里已有的字段搬进 schema，不补造站址、时刻或产物。
 * 执行器在 ARCHIVE 步骤真实写入成功后才会返回 Success。
 */
object ObservationArchiveFactory {

    fun fromReplay(
        archive: ReplayArchive,
        stepStates: Map<TaskStepId, TaskStepState>,
        artifactSources: List<ArchiveArtifactSource>,
        dataMode: String = "replay",
        now: Instant = Instant.now(),
    ): ObservationArchive = ObservationArchive(
        archiveId = newId(now),
        createdUtc = createdUtc(now),
        observedUtc = archive.observedUtc,
        dataMode = dataMode,
        time = ArchiveTime(archive.observedUtc, archive.timeSource, archive.timePrecision),
        site = ArchiveSite(
            archive.siteSource,
            archive.siteLatDeg,
            archive.siteLonDeg,
            archive.siteAltM,
        ),
        target = ArchiveTarget(archive.targetName(), archive.targetKind()),
        device = ArchiveDevice(null, null, null),
        tuning = ArchiveTuning(
            archive.centerHz,
            archive.sampleRateHz,
            archive.durationS,
            null,
        ),
        artifacts = artifactsFor(artifactSources),
        result = resultFor(modeLabel(dataMode), dataMode, archive.targetName(), stepStates, archive.blockers),
        evidence = archive.evidence,
        source = ArchiveSource(archive.sourceId, archive.sourceLabel),
        notes = buildList {
            add("档案来源：${archive.sourceLabel}")
            add("数据来源：${modeLabel(dataMode)}（$dataMode）· 原始档案只读")
            add("设备：回放包未记录设备身份")
            if (artifactSources.isEmpty()) {
                add("产物：本次会话没有可校验的产物文件")
            }
        },
    )

    fun fromLive(
        snapshot: LiveHardwareSnapshot,
        stepStates: Map<TaskStepId, TaskStepState>,
        now: Instant = Instant.now(),
    ): ObservationArchive = ObservationArchive(
        archiveId = newId(now),
        createdUtc = createdUtc(now),
        observedUtc = null,
        dataMode = "live",
        time = ArchiveTime(null, null, null),
        site = ArchiveSite(null, null, null, null),
        target = ArchiveTarget(snapshot.passName, snapshot.passName?.let { "pass" }),
        device = ArchiveDevice(null, null, null),
        tuning = ArchiveTuning(snapshot.sdrCenterHz ?: snapshot.downlinkHz, null, null, null),
        artifacts = emptyList(),
        result = resultFor("实时链路", "live", snapshot.passName, stepStates, emptyList()),
        evidence = "live",
        source = ArchiveSource("live-session", "实时链路会话"),
        notes = buildList {
            add("数据来源：实时硬件链路（live）")
            add("本次实时快照没有站址/观测时刻字段，档案只记录会话元数据")
            add("本次实时快照没有产物路径，不含产物校验")
            add("设备：实时快照未上报设备身份")
        },
    )

    private fun modeLabel(dataMode: String): String = when (dataMode) {
        "live" -> "实时链路"
        "file" -> "文件数据"
        else -> "档案回放"
    }

    private fun resultFor(
        label: String,
        mode: String,
        targetName: String?,
        stepStates: Map<TaskStepId, TaskStepState>,
        blockers: List<String>,
    ): ArchiveResult {
        val effective = stepStates + (TaskStepId.ARCHIVE to TaskStepState.SUCCESS)
        val steps = TaskStepId.entries.associate { it.name to (effective[it] ?: TaskStepState.NOT_STARTED).name }
        val done = steps.values.count { it == TaskStepState.SUCCESS.name }
        val target = targetName?.takeIf { it.isNotBlank() } ?: "未记录"
        return ArchiveResult(
            summary = "七步任务完成 $done/7；目标 $target；数据 $label",
            steps = steps,
            blockers = blockers,
        )
    }

    private fun artifactsFor(sources: List<ArchiveArtifactSource>): List<ArchiveArtifact> =
        sources.map { source ->
            val file = File(source.path)
            val present = file.isFile && file.canRead()
            ArchiveArtifact(
                path = source.path,
                kind = source.kind,
                bytes = if (present) file.length() else null,
                sha256 = if (present) ObservationArchiveStore.sha256(file) else null,
                present = present,
            )
        }

    private fun newId(now: Instant): String =
        "spatial-${now.toEpochMilli()}-${UUID.randomUUID().toString().replace("-", "").take(8)}"

    private fun createdUtc(now: Instant): String =
        DateTimeFormatter.ISO_INSTANT.format(now.truncatedTo(ChronoUnit.SECONDS))
}
