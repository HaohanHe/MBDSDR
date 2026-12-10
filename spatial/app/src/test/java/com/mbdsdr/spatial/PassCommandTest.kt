package com.mbdsdr.spatial

import com.mbdsdr.spatial.net.PassCommand
import com.mbdsdr.spatial.net.PassTarget
import com.mbdsdr.spatial.net.TrackPoint
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** `headset.start_pass` 本地解析：只对准/预填，不启动接收，歧义必须拒绝。 */
class PassCommandTest {

    private fun pass(
        name: String = "ISS",
        rise: Long = 1_000L,
        peak: Long = 1_300L,
        riseAz: Double = 120.0,
        maxAlt: Double = 45.0,
        downlinkHz: Double? = 145_800_000.0,
        mode: String = "sstv",
        track: List<TrackPoint> = emptyList(),
    ) = PassTarget(name, rise, peak, riseAz, maxAlt, downlinkHz, mode, track)

    private fun ok(result: PassCommand.Result): PassCommand.Action =
        (result as PassCommand.Result.Ok).action

    private fun fail(result: PassCommand.Result): PassCommand.Rejection =
        (result as PassCommand.Result.Fail).rejection

    @Test
    fun canonicalIdResolvesAosWithoutFakeAltitude() {
        val target = pass()
        val action = ok(PassCommand.resolve("ISS@1000", listOf(target), nowUnix = 900))
        assertEquals("ISS@1000", action.passId)
        assertEquals("ISS", action.name)
        assertEquals(120.0, action.azDeg, 1e-9)
        // 没有轨迹：只提示 AOS 方位，高度用固定的 5° 视轴，不假装真实高度。
        assertEquals(PassCommand.DEFAULT_AOS_ALT_DEG, action.altDeg, 1e-9)
        assertEquals(145.8, action.presetMhz!!, 1e-9)
        assertEquals("sstv", action.downlinkMode)
    }

    @Test
    fun bareNameResolvesOnlyWhenUnique() {
        val unique = ok(PassCommand.resolve("iss", listOf(pass()), nowUnix = 900))
        assertEquals("ISS@1000", unique.passId)

        val ambiguous = listOf(
            pass(name = "ISS", rise = 1_000L),
            pass(name = "ISS", rise = 4_000L, peak = 4_300L),
        )
        val rejected = fail(PassCommand.resolve("ISS", ambiguous, nowUnix = 900))
        assertEquals("pass_ambiguous", rejected.code)
        assertTrue(rejected.message.contains("ISS@1000"))
        assertTrue(rejected.message.contains("ISS@4000"))
    }

    @Test
    fun nextPicksEarliestEntry() {
        val passes = listOf(
            pass(name = "NOAA-19", rise = 2_000L, peak = 2_300L),
            pass(name = "ISS", rise = 1_000L, peak = 1_300L),
        )
        val action = ok(PassCommand.resolve("next", passes, nowUnix = 900))
        assertEquals("ISS@1000", action.passId)
    }

    @Test
    fun unknownIdListsChoicesAndEndedPassIsRejected() {
        val target = pass()
        val notFound = fail(PassCommand.resolve("FOO", listOf(target), nowUnix = 900))
        assertEquals("pass_not_found", notFound.code)
        assertTrue(notFound.message.contains("ISS@1000"))

        val ended = fail(PassCommand.resolve("ISS", listOf(target), nowUnix = 1_500))
        assertEquals("pass_ended", ended.code)
    }

    @Test
    fun trackInterpolatesCurrentPoint() {
        val track = listOf(
            TrackPoint(1_000L, 10.0, 5.0),
            TrackPoint(1_120L, 20.0, 30.0),
            TrackPoint(1_240L, 30.0, 60.0),
        )
        val action = ok(
            PassCommand.resolve("ISS@1000", listOf(pass(track = track)), nowUnix = 1_120),
        )
        assertEquals(20.0, action.azDeg, 1e-6)
        assertEquals(30.0, action.altDeg, 1e-6)
    }

    @Test
    fun missingDownlinkStillPointsButPresetIsNull() {
        val action = ok(
            PassCommand.resolve(
                "ISS",
                listOf(pass(downlinkHz = null, mode = "")),
                nowUnix = 900,
            ),
        )
        assertNull(action.presetMhz)
        assertNull(action.downlinkHz)
        assertEquals("", action.downlinkMode)
    }

    @Test
    fun invalidGeometryIsRejected() {
        val bad = pass(riseAz = 400.0)
        val rejection = fail(PassCommand.resolve("ISS", listOf(bad), nowUnix = 900))
        assertEquals("pass_bad_geometry", rejection.code)
    }

    @Test
    fun stalePassDataIsRejectedBeforeUse() {
        val rejection = fail(
            PassCommand.resolve(
                "ISS", listOf(pass()), nowUnix = 900, passesFresh = false,
            ),
        )
        assertEquals("passes_stale", rejection.code)
        assertTrue(rejection.message.contains("刷新过境"))
        // 没有数据时仍优先说「没有过境」，不说成「过期」。
        assertEquals(
            "no_passes",
            fail(PassCommand.resolve(
                "ISS", emptyList(), nowUnix = 900, passesFresh = false,
            )).code,
        )
    }

    @Test
    fun emptyArgumentsAndEmptyPassesHaveDistinctReasons() {
        assertEquals("missing_pass_id",
            fail(PassCommand.resolve("  ", listOf(pass()), nowUnix = 900)).code)
        assertEquals("no_passes",
            fail(PassCommand.resolve("ISS", emptyList(), nowUnix = 900)).code)
    }
}
