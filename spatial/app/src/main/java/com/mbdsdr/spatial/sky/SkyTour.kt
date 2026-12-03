package com.mbdsdr.spatial.sky

import kotlin.math.roundToInt

/**
 * 「今夜导览」：把此刻地平线以上的亮目标排成一条可依次对准的路线。
 *
 * 只做**看见**，不做教学断言：顺序是月亮 → 五大行星（按固定亮序）→
 * 亮于 1.6 等的命名星（按星等、再按高度）。高度门槛：月亮 5°、行星 10°、
 * 恒星 20°；低于门槛的不进导览，不拿地平线下的目标凑数。
 *
 * [compose] 是纯选择逻辑（可用合成候选单测）；[tonight] 才去碰星表/太阳系。
 */
object SkyTour {
    const val MOON_MIN_ALT = 5.0
    const val PLANET_MIN_ALT = 10.0
    const val STAR_MIN_ALT = 20.0
    const val DEFAULT_MAX_STOPS = 6

    data class Candidate(
        val name: String,
        val zh: String,
        val kind: String,
        val altDeg: Double,
        val azDeg: Double,
        val mag: Double? = null,
        val order: Int,
    )

    data class Stop(
        val name: String,
        val zh: String,
        val kind: String,
        val altDeg: Double,
        val azDeg: Double,
    )

    /** 过滤高度门槛、按 [Candidate.order] 排序（同序取更高者），最多 [maxStops] 站。 */
    fun compose(candidates: List<Candidate>, maxStops: Int = DEFAULT_MAX_STOPS): List<Stop> {
        if (maxStops <= 0) return emptyList()
        return candidates.asSequence()
            .filter { it.altDeg.isFinite() && it.altDeg >= minAlt(it.kind) }
            .sortedWith(
                compareBy<Candidate> { it.order }.thenByDescending { it.altDeg },
            )
            .take(maxStops)
            .map { Stop(it.name, it.zh, it.kind, it.altDeg, it.azDeg) }
            .toList()
    }

    /** 用当前时刻/站址生成导览；星表未加载时至少给月亮与行星，不编造恒星。 */
    fun tonight(
        unixSec: Long,
        latDeg: Double,
        lonDeg: Double,
        maxStops: Int = DEFAULT_MAX_STOPS,
    ): List<Stop> {
        if (!latDeg.isFinite() || !lonDeg.isFinite()) return emptyList()
        val candidates = mutableListOf<Candidate>()

        val (moonRa, moonDec) = SolarSystem.moonRaDec(unixSec)
        val (moonAlt, moonAz) =
            BaseSky.altAz(moonRa, moonDec, latDeg, lonDeg, unixSec)
        candidates += Candidate("moon", "月亮", "月亮", moonAlt, moonAz, order = 0)

        val planetOrder = listOf("venus", "jupiter", "mars", "saturn", "mercury")
        val planets = SolarSystem.planets(unixSec)
        planetOrder.forEachIndexed { index, id ->
            val planet = planets.firstOrNull { it.id == id }
            if (planet != null) {
                val (alt, az) = BaseSky.altAz(
                    planet.raDeg, planet.decDeg, latDeg, lonDeg, unixSec)
                candidates += Candidate(
                    name = planet.id,
                    zh = planet.zh,
                    kind = "行星",
                    altDeg = alt,
                    azDeg = az,
                    order = 10 + index,
                )
            }
        }

        for ((name, info) in BaseSky.namedInfo) {
            val mag = info.mag ?: continue
            if (mag > 1.6) continue
            val altAz = BaseSky.namedAltAz(name, latDeg, lonDeg, unixSec) ?: continue
            candidates += Candidate(
                name = name,
                zh = info.zh ?: BaseSky.namedZh[name] ?: name,
                kind = "恒星",
                altDeg = altAz.first,
                azDeg = altAz.second,
                mag = mag,
                order = 100 + (mag * 20.0).roundToInt(),
            )
        }
        return compose(candidates, maxStops)
    }

    /**
     * 按同一站址/时刻重算某一站的位置。目标身份由 [Stop.name]/[Stop.kind] 决定：
     * 月亮、行星 id（venus/jupiter/…）、其余按星名查星表。
     *
     * 查不到（星表未加载、行星 id 不存在）或站址非有限值时返回 `null`，
     * **不拿上一站的旧坐标冒充当前位置**。高度仍是几何值，不含折射。
     */
    fun reposition(
        stop: Stop,
        unixSec: Long,
        latDeg: Double,
        lonDeg: Double,
    ): Stop? {
        if (!latDeg.isFinite() || !lonDeg.isFinite()) return null
        val (alt, az) = when (stop.kind) {
            "月亮" -> {
                val (ra, dec) = SolarSystem.moonRaDec(unixSec)
                BaseSky.altAz(ra, dec, latDeg, lonDeg, unixSec)
            }
            "行星" -> {
                val planet = SolarSystem.planets(unixSec).firstOrNull { it.id == stop.name }
                    ?: return null
                BaseSky.altAz(planet.raDeg, planet.decDeg, latDeg, lonDeg, unixSec)
            }
            else -> BaseSky.namedAltAz(stop.name, latDeg, lonDeg, unixSec) ?: return null
        }
        if (!alt.isFinite() || !az.isFinite()) return null
        return stop.copy(altDeg = alt, azDeg = az)
    }

    private fun minAlt(kind: String): Double = when (kind) {
        "月亮" -> MOON_MIN_ALT
        "行星" -> PLANET_MIN_ALT
        else -> STAR_MIN_ALT
    }
}
