package com.mbdsdr.spatial

import com.mbdsdr.spatial.net.PassTrack
import com.mbdsdr.spatial.net.TrackPoint
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.acos
import kotlin.math.asin
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * 过顶过境误差防线：旧「24 点 + 线性插值」必须红，新「自适应整秒 + 球面插值」必须绿。
 *
 * 用一条几乎过顶的合成大圆过境（400 s、最高 89°、方位从 271° 快速扫到 89°，跨正北）当基准，
 * 不依赖 SGP4/网络，专注锁住两件事：
 * 1) 方位/高度直接线性插值在天顶附近把圆弧当弦，误差远超 0.5°；
 * 2) 2° 角步长 + 整秒时间戳 + 球面插值后，全过境逐秒误差 <0.2°。
 *
 * 真实 TLE 的同一判据另见 `tests/test_pointing_fix.py`（调用网关生产采样函数）。
 */
class PassTrackAccuracyTest {

    private val riseUnix = 1_000_000L
    private val durationS = 400

    private fun vec(azDeg: Double, elDeg: Double): DoubleArray {
        val a = Math.toRadians(azDeg)
        val e = Math.toRadians(elDeg)
        return doubleArrayOf(sin(a) * cos(e), sin(e), -cos(a) * cos(e))
    }

    private fun azEl(v: DoubleArray): Pair<Double, Double> {
        val el = Math.toDegrees(asin(v[1].coerceIn(-1.0, 1.0)))
        val az = ((Math.toDegrees(atan2(v[0], -v[2])) % 360.0) + 360.0) % 360.0
        return az to el
    }

    private fun sepDeg(az1: Double, el1: Double, az2: Double, el2: Double): Double {
        val e1 = Math.toRadians(el1); val a1 = Math.toRadians(az1)
        val e2 = Math.toRadians(el2); val a2 = Math.toRadians(az2)
        val c = sin(e1) * sin(e2) + cos(e1) * cos(e2) * cos(a1 - a2)
        return Math.toDegrees(acos(max(-1.0, min(1.0, c))))
    }

    /**
     * 合成过境：大圆从 θ=-2.2 rad 走到 -0.9 rad，最高点约 89°。
     * 接近天顶时方位角在相邻采样点之间扫得最快，是线性插值最坏的形态。
     */
    private fun sampleAt(unix: Double): Pair<Double, Double> {
        val frac = (unix - riseUnix) / durationS
        val theta = -2.2 + frac * 1.3
        // 轴在正北地平线下 1°，大圆最高点 = 90° - 1° = 89°。
        val axis = vec(0.0, -1.0)
        val u = doubleArrayOf(1.0, 0.0, 0.0)
        val w = normalize(doubleArrayOf(
            axis[1] * u[2] - axis[2] * u[1],
            axis[2] * u[0] - axis[0] * u[2],
            axis[0] * u[1] - axis[1] * u[0],
        ))
        val v = doubleArrayOf(
            cos(theta) * u[0] + sin(theta) * w[0],
            cos(theta) * u[1] + sin(theta) * w[1],
            cos(theta) * u[2] + sin(theta) * w[2],
        )
        return azEl(normalize(v))
    }

    private fun normalize(v: DoubleArray): DoubleArray {
        val len = sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        return doubleArrayOf(v[0] / len, v[1] / len, v[2] / len)
    }

    /** 旧链：24 点等分 + 方位/高度线性插值 + App 侧 Long 截断。 */
    private fun legacyTrack(): List<TrackPoint> = (0 until 24).map { k ->
        val t = riseUnix + durationS.toDouble() * k / 23.0
        // 几何按真实分数秒算，时间标签按 App 的 Long 截断——这才是旧链的真实形态。
        val (az, el) = sampleAt(t)
        TrackPoint(t.toLong(), az, el)
    }

    /** 与旧版 `PassTrack.pointAt` 逐行等价的参考实现，只用于证明改前确实红。 */
    private fun legacyPointAt(track: List<TrackPoint>, unix: Long): Pair<Double, Double> {
        if (unix <= track.first().unix) return track.first().azDeg to track.first().elDeg
        if (unix >= track.last().unix) return track.last().azDeg to track.last().elDeg
        for (i in 1 until track.size) {
            val b = track[i]
            if (unix <= b.unix) {
                val a = track[i - 1]
                val span = (b.unix - a.unix).toDouble()
                if (span <= 0.0) return b.azDeg to b.elDeg
                val f = (unix - a.unix) / span
                var delta = b.azDeg - a.azDeg
                if (delta > 180.0) delta -= 360.0
                if (delta < -180.0) delta += 360.0
                val az = ((a.azDeg + delta * f) % 360.0 + 360.0) % 360.0
                return az to (a.elDeg + (b.elDeg - a.elDeg) * f)
            }
        }
        return track.last().azDeg to track.last().elDeg
    }

    /** 新链：整秒全量采样后按 ≤2° 角步长抽稀（与网关同一规则）。 */
    private fun adaptiveTrack(maxStepDeg: Double = 2.0): List<TrackPoint> {
        val fine = (0..durationS).map { offset ->
            val unix = riseUnix + offset
            val (az, el) = sampleAt(unix.toDouble())
            TrackPoint(unix, az, el)
        }
        val kept = ArrayList<TrackPoint>()
        kept.add(fine.first())
        var last = fine.first()
        var pending: TrackPoint? = null
        for (point in fine.subList(1, fine.size - 1)) {
            if (pending != null &&
                sepDeg(last.azDeg, last.elDeg, point.azDeg, point.elDeg) >= maxStepDeg
            ) {
                kept.add(pending)
                last = pending
            }
            pending = point
        }
        kept.add(fine.last())
        return kept
    }

    private fun maxError(sample: (Long) -> Pair<Double, Double>): Double {
        var worst = 0.0
        for (unix in riseUnix..(riseUnix + durationS)) {
            val (refAz, refEl) = sampleAt(unix.toDouble())
            val (az, el) = sample(unix)
            worst = max(worst, sepDeg(az, el, refAz, refEl))
        }
        return worst
    }

    @Test
    fun legacy24PointLinearOverheadIsRed() {
        val track = legacyTrack()
        val worst = maxError { legacyPointAt(track, it) }
        // 记录改前包络：这条断言证明「24 点 + 线性」确实过不了 0.5° 门槛。
        assertTrue("旧链过顶 max=$worst° 应 >0.5°（改前必须红）", worst > 0.5)
    }

    @Test
    fun adaptiveSphericalOverheadIsGreen() {
        val track = adaptiveTrack(2.0)
        assertTrue("新链至少要有过顶附近的加密采样", track.size in 30..200)
        val worst = maxError { PassTrack.pointAt(track, it)!!.let { p -> p.first to p.second } }
        assertTrue("新链过顶 max=$worst° 应 <0.2°", worst < 0.2)
    }

    @Test
    fun sampleTimesAreExactIntegersSoAppTruncationDoesNotShiftTime() {
        val track = adaptiveTrack(2.0)
        assertEquals(riseUnix, track.first().unix)
        assertEquals(riseUnix + durationS, track.last().unix)
        assertTrue(track.all { it.unix >= riseUnix && it.unix <= riseUnix + durationS })
    }
}
