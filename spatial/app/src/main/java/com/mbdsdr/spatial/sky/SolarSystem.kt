package com.mbdsdr.spatial.sky

import kotlin.math.asin
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.sqrt
import kotlin.math.tan

/**
 * 太阳/月亮/五大行星的低精度地心赤道坐标（J2000 赤道系）。
 *
 * 口径：太阳用 Meeus 低精度公式（约 0.05°）；月亮只保留主周期项（约 1–2°）；
 * 行星用 Schlyter 低精度轨道要素（约 0.1–0.5°）。用于天球上的亮标记，
 * 不用于掩星/交点/精密指向。未含视差、折射、光行差。
 */
object SolarSystem {
    private const val D2R = Math.PI / 180.0
    private const val R2D = 180.0 / Math.PI

    /** 一颗可画在天球上的亮天体（J2000 RA/Dec，度；地心距可选）。 */
    data class BodyPosition(
        val id: String,
        val zh: String,
        val raDeg: Double,
        val decDeg: Double,
        /** 地心距（AU）；太阳/月亮/行星才有，缺测为 null。 */
        val distanceAu: Double? = null,
    )

    private data class Elements(
        val n: Double,
        val i: Double,
        val w: Double,
        val a: Double,
        val e: Double,
        val m: Double,
    )

    private fun norm360(v: Double): Double = ((v % 360.0) + 360.0) % 360.0

    /**
     * 把「当日平春分点」黄经拉回 J2000：星表与 altAz 都用 J2000 赤道系，
     * 不修正会让 2026 年的太阳 RA 偏约 0.4°（岁差）。
     */
    private fun j2000Lambda(lambdaOfDateDeg: Double, daysSinceJ2000: Double): Double =
        lambdaOfDateDeg - 3.82394e-5 * daysSinceJ2000

    /** 太阳视位置（RA/Dec，度，J2000）；低精度，约 0.05°。 */
    fun sunRaDec(unixSec: Long): Pair<Double, Double> {
        val jd = unixSec / 86400.0 + 2440587.5
        val n = jd - 2451545.0
        val meanLon = 280.460 + 0.9856474 * n
        val meanAnom = (357.528 + 0.9856003 * n) * D2R
        val lambdaOfDate = meanLon + 1.915 * sin(meanAnom) + 0.020 * sin(2 * meanAnom)
        val lambda = j2000Lambda(lambdaOfDate, n) * D2R
        val eps = (23.439 - 0.0000004 * n) * D2R
        val ra = norm360(atan2(cos(eps) * sin(lambda), cos(lambda)) * R2D)
        val dec = asin(sin(eps) * sin(lambda)) * R2D
        return ra to dec
    }

    /** 月亮地心位置（RA/Dec，度，J2000）；只保留主周期项，约 1–2°。 */
    fun moonRaDec(unixSec: Long): Pair<Double, Double> {
        val jd = unixSec / 86400.0 + 2440587.5
        val d = jd - 2451545.0
        val meanLon = 218.316 + 13.176396 * d
        val meanAnom = (134.963 + 13.064993 * d) * D2R
        val argLat = (93.272 + 13.229350 * d) * D2R
        val lambda = j2000Lambda(meanLon + 6.289 * sin(meanAnom), d) * D2R
        val beta = 5.128 * sin(argLat) * D2R
        val eps = (23.439 - 0.0000004 * d) * D2R
        val sinDec = sin(beta) * cos(eps) + cos(beta) * sin(eps) * sin(lambda)
        val dec = asin(sinDec.coerceIn(-1.0, 1.0))
        val ra = atan2(
            sin(lambda) * cos(eps) - tan(beta) * sin(eps),
            cos(lambda),
        )
        return norm360(ra * R2D) to dec * R2D
    }

    /** 月亮相位（照亮比例 + 中文相名）；用日月角距近似，约 2% 量级。 */
    data class MoonPhase(
        val illumination: Double,
        val zh: String,
        val waxing: Boolean,
    )

    fun moonPhase(unixSec: Long): MoonPhase {
        val (sunRa, sunDec) = sunRaDec(unixSec)
        val (moonRa, moonDec) = moonRaDec(unixSec)
        val elongation = separationDeg(moonRa, moonDec, sunRa, sunDec)
        val illumination = (1.0 - cos(elongation * D2R)) / 2.0
        val waxing = norm360(moonRa - sunRa) < 180.0
        val zh = when {
            elongation < 7.0 -> "新月"
            elongation > 173.0 -> "满月"
            kotlin.math.abs(elongation - 90.0) < 7.0 ->
                if (waxing) "上弦" else "下弦"
            waxing && elongation < 90.0 -> "娥眉月"
            waxing -> "盈凸月"
            elongation < 90.0 -> "残月"
            else -> "亏凸月"
        }
        return MoonPhase(illumination.coerceIn(0.0, 1.0), zh, waxing)
    }

    /** 五大行星（水金火木土）的地心 J2000 坐标；Schlyter 低精度。 */
    fun planets(unixSec: Long): List<BodyPosition> {
        val jd = unixSec / 86400.0 + 2440587.5
        val d0 = jd - 2451543.5          // Schlyter 要素的历元：2000 Jan 0.0
        val dJ = jd - 2451545.0
        val earth = Elements(
            0.0, 0.0,
            282.9404 + 4.70935e-5 * d0,
            1.000000,
            0.016709 - 1.151e-9 * d0,
            356.0470 + 0.9856002585 * d0,
        )
        val earthPos = helio(earth)
        val specs = listOf(
            "mercury" to "水星" to Elements(
                48.3313 + 3.24587e-5 * d0,
                7.0047 + 5.00e-8 * d0,
                29.1241 + 1.01444e-5 * d0,
                0.387098,
                0.205635 + 5.59e-10 * d0,
                168.6562 + 4.0923344368 * d0,
            ),
            "venus" to "金星" to Elements(
                76.6799 + 2.46590e-5 * d0,
                3.3946 + 2.75e-8 * d0,
                54.8910 + 1.38374e-5 * d0,
                0.723330,
                0.006773 - 1.302e-9 * d0,
                48.0052 + 1.6021302244 * d0,
            ),
            "mars" to "火星" to Elements(
                49.5574 + 2.11081e-5 * d0,
                1.8497 - 1.78e-8 * d0,
                286.5016 + 2.92961e-5 * d0,
                1.523688,
                0.093405 + 2.516e-9 * d0,
                18.6021 + 0.5240207766 * d0,
            ),
            "jupiter" to "木星" to Elements(
                100.4542 + 2.76854e-5 * d0,
                1.3030 - 1.557e-7 * d0,
                273.8777 + 1.64505e-5 * d0,
                5.20256,
                0.048498 + 4.469e-9 * d0,
                19.8950 + 0.0830853001 * d0,
            ),
            "saturn" to "土星" to Elements(
                113.6634 + 2.38980e-5 * d0,
                2.4886 - 1.081e-7 * d0,
                339.3939 + 2.97661e-5 * d0,
                9.55475,
                0.055546 - 9.499e-9 * d0,
                316.9670 + 0.0334442282 * d0,
            ),
        )
        return specs.map { (idZh, elements) ->
            val (id, zh) = idZh
            val p = helio(elements)
            // Schlyter 的地球要素给的是「太阳的地心向量」；地球日心 = 取反。
            val xg = p[0] + earthPos[0]
            val yg = p[1] + earthPos[1]
            val zg = p[2] + earthPos[2]
            val lon = atan2(yg, xg) - 3.82394e-5 * dJ * D2R
            val lat = atan2(zg, sqrt(xg * xg + yg * yg))
            val eps = (23.4393 - 3.563e-7 * dJ) * D2R
            val sinDec = sin(lat) * cos(eps) + cos(lat) * sin(eps) * sin(lon)
            val dec = asin(sinDec.coerceIn(-1.0, 1.0))
            val ra = atan2(
                sin(lon) * cos(eps) - tan(lat) * sin(eps),
                cos(lon),
            )
            val distanceAu = sqrt(xg * xg + yg * yg + zg * zg)
            BodyPosition(id, zh, norm360(ra * R2D), dec * R2D, distanceAu)
        }
    }

    /** 太阳/月亮/五大行星的合并列表（J2000）。 */
    fun allBodies(unixSec: Long): List<BodyPosition> {
        val (sunRa, sunDec) = sunRaDec(unixSec)
        val (moonRa, moonDec) = moonRaDec(unixSec)
        return buildList {
            add(BodyPosition("sun", "太阳", sunRa, sunDec, sunDistanceAu(unixSec)))
            add(BodyPosition(
                "moon", "月亮", moonRa, moonDec,
                moonDistanceKm(unixSec) / KM_PER_AU,
            ))
            addAll(planets(unixSec))
        }
    }

    /**
     * 天体真实角径（度）：`2·atan(D / 2d)`。
     *
     * 太阳/月亮用当日地心距；行星用 [BodyPosition.distanceAu]。缺测或非法距离
     * 返回 0，不编一个「看起来差不多」的大小。行星真实角径通常只有几角秒，
     * 画在天球上会小于一个像素——显示层需要显式说明这是标记点而不是角径放大。
     */
    fun angularDiameterDeg(body: BodyPosition, unixSec: Long): Double {
        val diameterKm = PHYSICAL_DIAMETER_KM[body.id] ?: return 0.0
        val distanceKm = when (body.id) {
            "sun" -> sunDistanceAu(unixSec) * KM_PER_AU
            "moon" -> moonDistanceKm(unixSec)
            else -> (body.distanceAu ?: return 0.0) * KM_PER_AU
        }
        if (!distanceKm.isFinite() || distanceKm <= 0.0) return 0.0
        return 2.0 * kotlin.math.atan(diameterKm / (2.0 * distanceKm)) * R2D
    }

    fun sunAngularDiameterDeg(unixSec: Long): Double =
        2.0 * kotlin.math.atan(
            PHYSICAL_DIAMETER_KM.getValue("sun") / (2.0 * sunDistanceAu(unixSec) * KM_PER_AU),
        ) * R2D

    fun moonAngularDiameterDeg(unixSec: Long): Double =
        2.0 * kotlin.math.atan(
            PHYSICAL_DIAMETER_KM.getValue("moon") / (2.0 * moonDistanceKm(unixSec)),
        ) * R2D

    /** 日地距（AU）；低精度，约 0.01%。 */
    fun sunDistanceAu(unixSec: Long): Double {
        val jd = unixSec / 86400.0 + 2440587.5
        val n = jd - 2451545.0
        val m = Math.toRadians(norm360(357.528 + 0.9856003 * n))
        return 1.00014 - 0.01671 * cos(m) - 0.00014 * cos(2.0 * m)
    }

    /** 地月距（km）；只保留主周期项（±5%），用于角径而非精密历表。 */
    fun moonDistanceKm(unixSec: Long): Double {
        val jd = unixSec / 86400.0 + 2440587.5
        val d = jd - 2451545.0
        val m = Math.toRadians(norm360(134.963 + 13.064993 * d))
        return 385000.56 - 20905.0 * cos(m)
    }

    private const val KM_PER_AU = 149_597_870.7
    private val PHYSICAL_DIAMETER_KM = mapOf(
        "sun" to 1_392_700.0,
        "moon" to 3_474.8,
        "mercury" to 4_879.0,
        "venus" to 12_104.0,
        "mars" to 6_779.0,
        "jupiter" to 139_820.0,
        "saturn" to 116_460.0,
    )

    /** 角距（度）。 */
    fun separationDeg(ra1: Double, dec1: Double, ra2: Double, dec2: Double): Double {
        val r1 = ra1 * D2R; val d1 = dec1 * D2R
        val r2 = ra2 * D2R; val d2 = dec2 * D2R
        val cosSep = sin(d1) * sin(d2) + cos(d1) * cos(d2) * cos(r1 - r2)
        return kotlin.math.acos(cosSep.coerceIn(-1.0, 1.0)) * R2D
    }

    /** 瞄准方向最近的太阳/月亮/行星；超过 maxDeg 返回 null（不硬凑）。 */
    fun nearestBody(
        raDeg: Double,
        decDeg: Double,
        unixSec: Long,
        maxDeg: Double,
    ): BodyPosition? {
        var best: BodyPosition? = null
        var bestSep = maxDeg
        for (body in allBodies(unixSec)) {
            val sep = separationDeg(raDeg, decDeg, body.raDeg, body.decDeg)
            if (sep < bestSep) {
                bestSep = sep
                best = body
            }
        }
        return best
    }

    /** 日心黄道直角坐标（AU）；n/i/w 用度，m 用度。 */
    private fun helio(el: Elements): DoubleArray {
        val m = el.m * D2R
        var e = m
        repeat(6) {
            e -= (e - el.e * sin(e) - m) / (1.0 - el.e * cos(e))
        }
        val x = el.a * (cos(e) - el.e)
        val y = el.a * sqrt(1.0 - el.e * el.e) * sin(e)
        val r = sqrt(x * x + y * y)
        val v = atan2(y, x)
        val lon = v + el.w * D2R
        val n = el.n * D2R
        val inc = el.i * D2R
        val xh = r * (cos(n) * cos(lon) - sin(n) * sin(lon) * cos(inc))
        val yh = r * (sin(n) * cos(lon) + cos(n) * sin(lon) * cos(inc))
        val zh = r * (sin(lon) * sin(inc))
        return doubleArrayOf(xh, yh, zh)
    }
}
