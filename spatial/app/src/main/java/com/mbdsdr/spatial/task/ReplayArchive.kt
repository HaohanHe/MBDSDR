package com.mbdsdr.spatial.task

import com.mbdsdr.spatial.data.PassFormat
import com.mbdsdr.spatial.data.SpatialBundle
import com.mbdsdr.spatial.data.visibleStars
import java.util.Locale

/** 档案里可用于「指向」的一条地平坐标记录。 */
data class ArchivePointing(val name: String, val altDeg: Double, val azDeg: Double)

/**
 * 真实观测档案的回放视图（纯 Kotlin，JVM 可测）。
 *
 * 只搬运 bundle 里已经存在的字段：没有过境就是空表，没有指向就不补 0°，
 * 没有音频就保持 null。`blockers` 原样保留，界面直接展示档案自己的缺失项。
 */
data class ReplayArchive(
    val sourceId: String,
    val sourceLabel: String,
    val observedUtc: String?,
    val centerHz: Double?,
    val sampleRateHz: Double?,
    val durationS: Double?,
    val frameCount: Int,
    val audioLabel: String?,
    val audioPath: String?,
    val passNames: List<String>,
    val passDetail: String?,
    val pointing: List<ArchivePointing>,
    val timelineKinds: List<String>,
    val evidence: String?,
    val blockers: List<String>,
    val timeSource: String? = null,
    val timePrecision: String? = null,
    val siteSource: String? = null,
    val siteLatDeg: Double? = null,
    val siteLonDeg: Double? = null,
    val siteAltM: Double? = null,
) {
    val hasPasses: Boolean get() = passNames.isNotEmpty()
    val hasAudio: Boolean get() = audioLabel != null
    val replay: Boolean get() = true

    /** 档案能给出的目标类别：pass / star / frequency；都没有就是 null。 */
    fun targetKind(): String? = when {
        passNames.isNotEmpty() -> "pass"
        pointing.isNotEmpty() -> "star"
        centerHz != null -> "frequency"
        else -> null
    }

    /** 档案能给出的目标：过境名 → 可见星名 → 中心频点；都没有才返回 null。 */
    fun targetName(): String? {
        passNames.firstOrNull()?.let { return it }
        pointing.firstOrNull()?.let { return it.name }
        centerHz?.let { return "档案中心频点 ${formatMhz(it)} MHz" }
        return null
    }

    /** 指向步骤可用的第一条真实地平坐标；没有就返回 null（不补 0°）。 */
    fun firstPointing(): ArchivePointing? = pointing.firstOrNull()

    companion object {
        fun formatMhz(hz: Double): String = String.format(Locale.US, "%.3f", hz / 1e6)

        fun fromBundle(bundle: SpatialBundle, sourceLabel: String): ReplayArchive {
            val rows = PassFormat.rows(bundle.sky.passes)
            val pointing = bundle.visibleStars().mapNotNull { star ->
                val alt = star.altDeg ?: return@mapNotNull null
                val az = star.azDeg ?: return@mapNotNull null
                ArchivePointing(star.name ?: "未命名星", alt, az)
            }
            val firstPass = rows.firstOrNull()
            val passDetail = firstPass?.let {
                "${it.name} · ${it.startText} · ${it.durText} · 最高 ${it.altText}" +
                    (it.suspectText?.let { text -> " · $text" } ?: "")
            }
            val audio = bundle.audio.firstOrNull()
            return ReplayArchive(
                sourceId = bundle.observationId,
                sourceLabel = sourceLabel,
                observedUtc = bundle.time.utc,
                centerHz = bundle.spectrum.centerFreqHz,
                sampleRateHz = bundle.spectrum.sampleRateHz,
                durationS = bundle.spectrum.durationS,
                frameCount = bundle.spectrum.frames.size,
                audioLabel = (audio?.get("label") as? String)?.takeIf { it.isNotBlank() },
                audioPath = (audio?.get("path") as? String)?.takeIf { it.isNotBlank() },
                passNames = rows.map { it.name },
                passDetail = passDetail,
                pointing = pointing,
                timelineKinds = bundle.timeline.map { it.kind }.distinct(),
                evidence = bundle.evidence,
                blockers = bundle.blockers,
                timeSource = bundle.time.source,
                timePrecision = bundle.time.precision,
                siteSource = bundle.site.source,
                siteLatDeg = bundle.site.latDeg,
                siteLonDeg = bundle.site.lonDeg,
                siteAltM = bundle.site.altM,
            )
        }
    }
}
