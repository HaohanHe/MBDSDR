package com.mbdsdr.spatial.sky

import kotlin.math.asin
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.tan

/**
 * 太阳/月亮的低精度地心赤道坐标（J2000 赤道系）。
 *
 * 口径：太阳用 Meeus 低精度公式（约 0.01°）；月亮只保留主周期项（约 1–2°），
 * 用于天球上的亮标记，不用于掩星/交点/精密指向。未含视差、折射、光行差。
 */
object SolarSystem {
    private const val D2R = Math.PI / 180.0
    private const val R2D = 180.0 / Math.PI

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
}
