package com.mbdsdr.spatial.gnss

import java.util.Locale

/**
 * 本地 GNSS 的 fix 快照。
 *
 * 诚实口径（与自有蓝本 mbdsdr_ai/serial_gnss.py 的 get_fix 一致）：
 * - 最近 [GnssFixMerger.maxAgeMs] 内没有任何合法 NMEA → [source] 为 "none"、坐标为 null；
 * - 坐标只有在最近有新鲜的 GGA(quality>0) 或 RMC(A) / GLL(A) 时才保留；
 *   失锁时**清空**，不拿上一帧旧位置冒充实时定位；
 * - 高度/卫星数/HDOP 只随新鲜的 GGA 存活；UTC 只随新鲜的 RMC 存活。
 */
data class GnssFixSnapshot(
    val source: String,
    val latitudeDeg: Double?,
    val longitudeDeg: Double?,
    val altitudeM: Double?,
    val satellites: Int?,
    val hdop: Double?,
    val fixQuality: Int,
    val utcTime: String?,
    val date: String?,
    val lastSentenceAtMs: Long?,
) {
    val hasFix: Boolean
        get() = source == "real" && latitudeDeg != null && longitudeDeg != null

    companion object {
        val NONE = GnssFixSnapshot(
            source = "none",
            latitudeDeg = null,
            longitudeDeg = null,
            altitudeM = null,
            satellites = null,
            hdop = null,
            fixQuality = 0,
            utcTime = null,
            date = null,
            lastSentenceAtMs = null,
        )
    }
}

/** 逐句合并 NMEA → [GnssFixSnapshot]。纯 Kotlin；时钟可注入便于单测。 */
class GnssFixMerger(
    private val clockMs: () -> Long = { System.currentTimeMillis() },
    private val maxAgeMs: Long = DEFAULT_MAX_AGE_MS,
) {
    private var latitude: Double? = null
    private var longitude: Double? = null
    private var altitude: Double? = null
    private var satellites: Int? = null
    private var hdop: Double? = null
    private var fixQuality: Int = 0
    private var utcTime: String? = null
    private var date: String? = null
    private var lastAnyAtMs: Long? = null
    private var ggaAtMs: Long? = null
    private var rmcAtMs: Long? = null

    /** 喂一行原始文本；返回是否是一条通过校验和与白名单的合法语句。 */
    @Synchronized
    fun feed(rawLine: String): Boolean {
        val rec = NmeaParser.parse(rawLine) ?: return false
        val now = clockMs()
        lastAnyAtMs = now
        when (rec.type) {
            "GGA" -> {
                ggaAtMs = now
                fixQuality = rec.fixQuality
                satellites = rec.satellites
                hdop = rec.hdop
                if (rec.fixQuality > 0 && rec.latitudeDeg != null && rec.longitudeDeg != null) {
                    latitude = rec.latitudeDeg
                    longitude = rec.longitudeDeg
                    altitude = rec.altitudeM
                } else {
                    clearPosition()
                }
            }
            "RMC" -> {
                rmcAtMs = now
                if (rec.valid && rec.latitudeDeg != null && rec.longitudeDeg != null) {
                    latitude = rec.latitudeDeg
                    longitude = rec.longitudeDeg
                    utcTime = rec.utcTime.ifEmpty { null }
                    date = rec.date.ifEmpty { null }
                } else {
                    clearPosition()
                }
            }
            "GLL" -> {
                if (rec.valid && rec.latitudeDeg != null && rec.longitudeDeg != null) {
                    latitude = rec.latitudeDeg
                    longitude = rec.longitudeDeg
                    rmcAtMs = now
                } else {
                    clearPosition()
                }
            }
            else -> Unit
        }
        return true
    }

    @Synchronized
    fun reset() {
        clearPosition()
        satellites = null
        hdop = null
        fixQuality = 0
        utcTime = null
        date = null
        lastAnyAtMs = null
        ggaAtMs = null
        rmcAtMs = null
    }

    @Synchronized
    fun snapshot(): GnssFixSnapshot {
        val now = clockMs()
        if (!fresh(lastAnyAtMs, now)) return GnssFixSnapshot.NONE
        val ggaFresh = fresh(ggaAtMs, now)
        val rmcFresh = fresh(rmcAtMs, now)
        val posFresh = ggaFresh || rmcFresh
        return GnssFixSnapshot(
            source = "real",
            latitudeDeg = if (posFresh) latitude else null,
            longitudeDeg = if (posFresh) longitude else null,
            altitudeM = if (posFresh && ggaFresh) altitude else null,
            satellites = if (ggaFresh) satellites else null,
            hdop = if (ggaFresh) hdop else null,
            fixQuality = if (ggaFresh) fixQuality else 0,
            utcTime = if (rmcFresh) utcTime else null,
            date = if (rmcFresh) date else null,
            lastSentenceAtMs = lastAnyAtMs,
        )
    }

    private fun clearPosition() {
        latitude = null
        longitude = null
        altitude = null
    }

    private fun fresh(ts: Long?, now: Long): Boolean =
        ts != null && now - ts in 0..maxAgeMs

    companion object {
        const val DEFAULT_MAX_AGE_MS = 10_000L
    }
}

/** 本地 fix 的展示文案（纯函数，JVM 单测覆盖）。 */
object GnssFixFormat {
    fun fixLine(fix: GnssFixSnapshot): String = when {
        fix.source != "real" -> "无定位数据（尚未收到合法 NMEA）"
        !fix.hasFix -> "串口在收 NMEA，但没有有效定位（GGA quality=0 / RMC V；不拿旧坐标顶替）"
        else -> {
            val parts = ArrayList<String>()
            parts.add(
                String.format(Locale.US, "%.4f, %.4f", fix.latitudeDeg, fix.longitudeDeg),
            )
            fix.altitudeM?.let { parts.add(String.format(Locale.US, "高度 %.0f m", it)) }
            fix.satellites?.let { parts.add("卫星 $it") }
            fix.hdop?.let { parts.add(String.format(Locale.US, "HDOP %.1f", it)) }
            parts.joinToString(" · ")
        }
    }

    const val SOURCE_NOTE = "来源：本地 GNSS 直插 · 仅进程内存，不落盘"
}
