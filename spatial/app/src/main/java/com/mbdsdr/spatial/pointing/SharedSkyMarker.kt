package com.mbdsdr.spatial.pointing

import com.google.gson.Gson
import com.google.gson.GsonBuilder

/**
 * 一条可传递的「指向标记」。
 *
 * 只做结构与序列化，不假装已联机：
 * [SharedMarkerTransport] 当前只有 [LocalOnlyTransport]，永远返回 [TransportResult.LocalOnly]。
 *
 * 为什么同时存方位/高度与赤经赤纬：
 * - 方位/高度是当场给身边人对照「就在那儿」；
 * - 赤经赤纬用于跨时刻/跨站址重算，第二台设备不能直接套用我的高度角；
 * - 站址与时间一起存，避免把「我这里的 42°」误当成「你那里的 42°」。
 */
data class SharedSkyMarker(
    val schemaVersion: Int = CURRENT_SCHEMA,
    val id: String,
    val targetName: String,
    val displayName: String,
    val kind: TargetKind,
    val azDeg: Double,
    val altDeg: Double,
    val raDeg: Double? = null,
    val decDeg: Double? = null,
    val mag: Double? = null,
    val capturedAtUnix: Long,
    val siteLatDeg: Double,
    val siteLonDeg: Double,
    val sourceHand: Hand,
    val note: String? = null,
) {
    companion object {
        const val CURRENT_SCHEMA = 1
    }
}

/** 解码结果：要么完整合法，要么整包拒绝并给原因，不生成半合法对象。 */
sealed interface MarkerDecodeResult {
    data class Ok(val marker: SharedSkyMarker) : MarkerDecodeResult
    data class Rejected(val reason: String) : MarkerDecodeResult
}

object SharedMarkerCodec {
    private val gson: Gson = GsonBuilder()
        .serializeNulls()
        .disableHtmlEscaping()
        .create()

    /** 传输用 DTO：全部可空，避免字段缺失时 Gson 构造出非空类型的假值。 */
    private data class Dto(
        val schemaVersion: Int? = null,
        val id: String? = null,
        val targetName: String? = null,
        val displayName: String? = null,
        val kind: String? = null,
        val azDeg: Double? = null,
        val altDeg: Double? = null,
        val raDeg: Double? = null,
        val decDeg: Double? = null,
        val mag: Double? = null,
        val capturedAtUnix: Long? = null,
        val siteLatDeg: Double? = null,
        val siteLonDeg: Double? = null,
        val sourceHand: String? = null,
        val note: String? = null,
    )

    fun encode(marker: SharedSkyMarker): String {
        val dto = Dto(
            schemaVersion = marker.schemaVersion,
            id = marker.id,
            targetName = marker.targetName,
            displayName = marker.displayName,
            kind = marker.kind.name,
            azDeg = marker.azDeg,
            altDeg = marker.altDeg,
            raDeg = marker.raDeg,
            decDeg = marker.decDeg,
            mag = marker.mag,
            capturedAtUnix = marker.capturedAtUnix,
            siteLatDeg = marker.siteLatDeg,
            siteLonDeg = marker.siteLonDeg,
            sourceHand = marker.sourceHand.name,
            note = marker.note,
        )
        return gson.toJson(dto)
    }

    fun decode(json: String): MarkerDecodeResult {
        if (json.isBlank()) return MarkerDecodeResult.Rejected("空 JSON")
        val dto = runCatching { gson.fromJson(json, Dto::class.java) }.getOrNull()
            ?: return MarkerDecodeResult.Rejected("JSON 解析失败")
        return validate(dto)
    }

    private fun validate(dto: Dto): MarkerDecodeResult {
        if (dto.schemaVersion != SharedSkyMarker.CURRENT_SCHEMA) {
            return MarkerDecodeResult.Rejected("schemaVersion 必须是 ${SharedSkyMarker.CURRENT_SCHEMA}")
        }
        val id = dto.id?.trim().orEmpty()
        if (id.isEmpty()) return MarkerDecodeResult.Rejected("id 为空")
        val targetName = dto.targetName?.trim().orEmpty()
        if (targetName.isEmpty()) return MarkerDecodeResult.Rejected("targetName 为空")
        val displayName = dto.displayName?.trim().orEmpty()
        if (displayName.isEmpty()) return MarkerDecodeResult.Rejected("displayName 为空")
        val kind = runCatching { TargetKind.valueOf(dto.kind.orEmpty()) }.getOrNull()
            ?: return MarkerDecodeResult.Rejected("kind 未知")
        val hand = runCatching { Hand.valueOf(dto.sourceHand.orEmpty()) }.getOrNull()
            ?: return MarkerDecodeResult.Rejected("sourceHand 未知")

        val az = dto.azDeg ?: return MarkerDecodeResult.Rejected("azDeg 缺失")
        val alt = dto.altDeg ?: return MarkerDecodeResult.Rejected("altDeg 缺失")
        val lat = dto.siteLatDeg ?: return MarkerDecodeResult.Rejected("siteLatDeg 缺失")
        val lon = dto.siteLonDeg ?: return MarkerDecodeResult.Rejected("siteLonDeg 缺失")
        val at = dto.capturedAtUnix ?: return MarkerDecodeResult.Rejected("capturedAtUnix 缺失")

        if (!az.isFinite() || az < 0.0 || az >= 360.0) {
            return MarkerDecodeResult.Rejected("azDeg 必须在 [0,360)")
        }
        if (!alt.isFinite() || alt < 0.0 || alt > 90.0) {
            return MarkerDecodeResult.Rejected("altDeg 必须在 [0,90]（捕获时已在地平线下不接受）")
        }
        if (!lat.isFinite() || lat < -90.0 || lat > 90.0) {
            return MarkerDecodeResult.Rejected("siteLatDeg 必须在 [-90,90]")
        }
        if (!lon.isFinite() || lon < -180.0 || lon > 180.0) {
            return MarkerDecodeResult.Rejected("siteLonDeg 必须在 [-180,180]")
        }
        if (at <= 0L) return MarkerDecodeResult.Rejected("capturedAtUnix 必须 > 0")

        val ra = dto.raDeg
        if (ra != null && (!ra.isFinite() || ra < 0.0 || ra >= 360.0)) {
            return MarkerDecodeResult.Rejected("raDeg 必须在 [0,360)")
        }
        val dec = dto.decDeg
        if (dec != null && (!dec.isFinite() || dec < -90.0 || dec > 90.0)) {
            return MarkerDecodeResult.Rejected("decDeg 必须在 [-90,90]")
        }
        val mag = dto.mag
        if (mag != null && !mag.isFinite()) {
            return MarkerDecodeResult.Rejected("mag 不是有限数")
        }

        return MarkerDecodeResult.Ok(
            SharedSkyMarker(
                schemaVersion = SharedSkyMarker.CURRENT_SCHEMA,
                id = id,
                targetName = targetName,
                displayName = displayName,
                kind = kind,
                azDeg = az,
                altDeg = alt,
                raDeg = ra,
                decDeg = dec,
                mag = mag,
                capturedAtUnix = at,
                siteLatDeg = lat,
                siteLonDeg = lon,
                sourceHand = hand,
                note = dto.note,
            )
        )
    }
}

/** 传输结果。当前实现绝不返回 [Delivered]；没有联机就不能假装送到。 */
sealed interface TransportResult {
    data object LocalOnly : TransportResult
    data object Delivered : TransportResult
    data class Failed(val reason: String) : TransportResult
}

/** 共享标记传输接口；第二台设备/房间实现留给后续切片。 */
interface SharedMarkerTransport {
    fun publish(marker: SharedSkyMarker): TransportResult
}

/** 只落本机：如实报告「未联机」。 */
class LocalOnlyTransport : SharedMarkerTransport {
    override fun publish(marker: SharedSkyMarker): TransportResult = TransportResult.LocalOnly
}
