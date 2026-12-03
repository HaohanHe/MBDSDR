package com.mbdsdr.spatial.sdr

import com.google.gson.Gson
import com.google.gson.JsonParser
import com.google.gson.annotations.SerializedName
import com.mbdsdr.spatial.net.RtlTcpProtocol

/** 一条用户主动保存的常用频率；增益 null 表示 AGC。 */
data class SdrBookmark(
    @SerializedName("label") val label: String,
    @SerializedName("center_hz") val centerHz: Long,
    @SerializedName("gain_tenth_db") val gainTenthDb: Int?,
    @SerializedName("ppm") val ppm: Int,
    @SerializedName("created_ms") val createdMs: Long,
)

/**
 * 常用频率的持久化编解码（SDR++ Frequency Manager 的对应物）。
 *
 * * 带 schema 版本；不认识/损坏/越界的条目逐条丢弃，不猜、不补默认频率。
 * * [add] 按中心频率去重：同频重存只把那条移到最前。
 * * 最多保留 [MAX_ITEMS] 条，避免面板被无限撑长。
 */
object SdrBookmarkCodec {
    const val SCHEMA = "mbdsdr.sdr-bookmarks/1"
    const val MAX_ITEMS = 8

    private const val MAX_LABEL_CHARS = 32
    private val gson = Gson()

    fun encode(items: List<SdrBookmark>): String {
        val payload = mapOf(
            "schema" to SCHEMA,
            "items" to items.take(MAX_ITEMS),
        )
        return gson.toJson(payload)
    }

    /** 解析失败/版本不符/全部条目非法都返回空列表，不抛异常。 */
    fun decode(raw: String?): List<SdrBookmark> {
        if (raw.isNullOrBlank()) return emptyList()
        val root = runCatching { JsonParser.parseString(raw).asJsonObject }.getOrNull()
            ?: return emptyList()
        if (root.get("schema")?.takeIf { it.isJsonPrimitive }?.asString != SCHEMA) {
            return emptyList()
        }
        val array = root.getAsJsonArray("items") ?: return emptyList()
        return array.asSequence()
            .mapNotNull { element ->
                runCatching { gson.fromJson(element, SdrBookmark::class.java) }.getOrNull()
            }
            .mapNotNull { runCatching { sanitize(it) }.getOrNull() }
            .distinctBy { it.centerHz }
            .take(MAX_ITEMS)
            .toList()
    }

    /** 新条目放最前；同中心频率的旧条目被替换；非法条目原样忽略。 */
    fun add(current: List<SdrBookmark>, item: SdrBookmark): List<SdrBookmark> {
        val valid = runCatching { sanitize(item) }.getOrNull()
            ?: return current.take(MAX_ITEMS)
        return (listOf(valid) + current.filter { it.centerHz != valid.centerHz })
            .take(MAX_ITEMS)
    }

    private fun sanitize(bookmark: SdrBookmark?): SdrBookmark? {
        if (bookmark == null) return null
        if (bookmark.centerHz !in RtlTcpProtocol.MIN_FREQUENCY_HZ..
            RtlTcpProtocol.MAX_FREQUENCY_HZ
        ) {
            return null
        }
        if (bookmark.ppm !in RtlTcpProtocol.MIN_PPM..RtlTcpProtocol.MAX_PPM) return null
        val gain = bookmark.gainTenthDb
        if (gain != null && gain !in 0..RtlTcpProtocol.MAX_GAIN_TENTH_DB) return null
        val label = bookmark.label.trim()
        if (label.length > MAX_LABEL_CHARS) return null
        return bookmark.copy(
            label = label.ifEmpty { SdrFormat.formatCenterMhz(bookmark.centerHz) },
        )
    }
}
