package com.mbdsdr.spatial.gnss

/**
 * NMEA-0183 解析（本地站址所需子集）。
 *
 * 移植自本仓自有 MIT 实现 mbdsdr_ai/serial_gnss.py 的字段布局与校验和口径，
 * 只保留本地站址所需的经纬度/高度/卫星数/HDOP/定位质量/UTC；GSV 多帧聚合与
 * 天空图绘制留在桌面侧，不在这里重复造。
 *
 * 诚实口径与蓝本一致：
 * - 校验和不过、非已知 talker、非已知语句类型 → 直接丢弃（返回 null），不猜测；
 * - RMC status=V 时即使字段里还残留上一帧坐标也不采信（[NmeaSentence.valid] = false）；
 * - GGA fix_quality=0 同样不产生坐标。
 */
object NmeaParser {
    val TALKER_IDS = setOf("GP", "GL", "GA", "GB", "BD", "GN")
    val KNOWN_TYPES = setOf("GGA", "RMC", "GSA", "GSV", "VTG", "ZDA", "GLL", "GST", "TXT")

    /** NMEA XOR 校验和：'$' 与 '*' 之间所有字符逐字节异或。 */
    fun checksum(body: String): Int {
        var cs = 0
        for (ch in body) cs = cs xor ch.code
        return cs and 0xFF
    }

    fun parse(rawLine: String): NmeaSentence? {
        val line = rawLine.trim()
        if (!line.startsWith("$")) return null
        val star = line.indexOf('*')
        if (star < 0) return null
        val body = line.substring(1, star)
        val hex = line.substring(star + 1).trim().take(2)
        val expected = hex.toIntOrNull(16) ?: return null
        if (checksum(body) != expected) return null
        val f = body.split(",")
        val head = f[0]
        if (head.length < 5) return null
        val talker = head.substring(0, 2)
        val type = head.substring(2, 5)
        if (talker !in TALKER_IDS || type !in KNOWN_TYPES) return null
        return try {
            when (type) {
                "GGA" -> parseGga(talker, type, f)
                "RMC" -> parseRmc(talker, type, f)
                "GLL" -> parseGll(talker, type, f)
                "GSA" -> NmeaSentence(
                    talker = talker,
                    type = type,
                    fixType = f.getOrNull(2)?.trim()?.toIntOrNull() ?: 1,
                )
                "GSV" -> NmeaSentence(
                    talker = talker,
                    type = type,
                    satellites = f.getOrNull(3)?.trim()?.toIntOrNull() ?: 0,
                )
                "ZDA" -> NmeaSentence(talker = talker, type = type, utcTime = f.getOrNull(1) ?: "")
                else -> NmeaSentence(talker = talker, type = type)
            }
        } catch (e: RuntimeException) {
            null
        }
    }

    /** ddmm.mmmm / dddmm.mmmm → 十进制度；南纬 S / 西经 W 取负；空串或非法返回 null。 */
    fun ddmmToDeg(value: String, hemi: String, isLatitude: Boolean): Double? {
        if (value.isBlank()) return null
        return try {
            val degDigits = if (isLatitude) 2 else 3
            if (value.length <= degDigits) return null
            val deg = value.substring(0, degDigits).toInt()
            val minutes = value.substring(degDigits).toDouble()
            var d = deg + minutes / 60.0
            if (hemi == "S" || hemi == "W") d = -d
            d
        } catch (e: NumberFormatException) {
            null
        }
    }

    private fun parseGga(talker: String, type: String, f: List<String>): NmeaSentence {
        val quality = f.getOrNull(6)?.trim()?.toIntOrNull() ?: 0
        val lat = if (f.size > 3) ddmmToDeg(f[2], f[3].trim(), true) else null
        val lon = if (f.size > 5) ddmmToDeg(f[4], f[5].trim(), false) else null
        return NmeaSentence(
            talker = talker,
            type = type,
            utcTime = f.getOrNull(1) ?: "",
            latitudeDeg = if (quality > 0) lat else null,
            longitudeDeg = if (quality > 0) lon else null,
            altitudeM = f.getOrNull(9)?.trim()?.toDoubleOrNull(),
            satellites = f.getOrNull(7)?.trim()?.toIntOrNull() ?: 0,
            hdop = f.getOrNull(8)?.trim()?.toDoubleOrNull(),
            fixQuality = quality,
            valid = quality > 0,
        )
    }

    private fun parseRmc(talker: String, type: String, f: List<String>): NmeaSentence {
        val status = f.getOrNull(2)?.trim().orEmpty().ifEmpty { "V" }
        val valid = status == "A"
        val lat = if (valid && f.size > 4) ddmmToDeg(f[3], f[4].trim(), true) else null
        val lon = if (valid && f.size > 6) ddmmToDeg(f[5], f[6].trim(), false) else null
        return NmeaSentence(
            talker = talker,
            type = type,
            utcTime = f.getOrNull(1) ?: "",
            date = f.getOrNull(9) ?: "",
            latitudeDeg = lat,
            longitudeDeg = lon,
            valid = valid,
        )
    }

    private fun parseGll(talker: String, type: String, f: List<String>): NmeaSentence {
        val status = f.getOrNull(6)?.trim().orEmpty().ifEmpty { "V" }
        val valid = status == "A"
        val lat = if (f.size > 2) ddmmToDeg(f[1], f[2].trim(), true) else null
        val lon = if (f.size > 4) ddmmToDeg(f[3], f[4].trim(), false) else null
        return NmeaSentence(
            talker = talker,
            type = type,
            utcTime = f.getOrNull(5) ?: "",
            latitudeDeg = if (valid) lat else null,
            longitudeDeg = if (valid) lon else null,
            valid = valid,
        )
    }
}

/** 一条通过校验和与 talker/类型白名单的 NMEA 语句（字段缺失保持 null / 0）。 */
data class NmeaSentence(
    val talker: String,
    val type: String,
    val utcTime: String = "",
    val date: String = "",
    val latitudeDeg: Double? = null,
    val longitudeDeg: Double? = null,
    val altitudeM: Double? = null,
    val satellites: Int = 0,
    val hdop: Double? = null,
    val fixQuality: Int = 0,
    val valid: Boolean = false,
    val fixType: Int = 0,
)
