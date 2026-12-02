package com.mbdsdr.spatial

import com.mbdsdr.spatial.pointing.NameplateOrientation
import com.mbdsdr.spatial.pointing.SkyAngles
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class NameplateOrientationTest {

    @Test
    fun plateAlwaysFacesObserverAtOrigin() {
        val samples = listOf(
            0.0 to 10.0,
            45.0 to 30.0,
            100.0 to 45.0,
            180.0 to 80.0,
            271.0 to 5.0,
        )
        for ((az, alt) in samples) {
            val placement = NameplateOrientation.place(az, alt, distanceMeters = 2.4)
                ?: error("az=$az alt=$alt 应有位姿")
            val forward = NameplateOrientation.rotatedPlusZ(placement)
            val dot = forward.first * placement.forwardX +
                forward.second * placement.forwardY +
                forward.third * placement.forwardZ
            assertEquals("az=$az alt=$alt 面板 +Z 应指向观察者", 1.0, dot, 1e-6)
            // 位置确实在目标方向上。
            val dir = SkyAngles.unitVector(az, alt)
            val length = kotlin.math.sqrt(
                placement.x * placement.x + placement.y * placement.y + placement.z * placement.z
            )
            assertEquals(2.4, length, 1e-9)
            assertEquals(dir.first * 2.4, placement.x, 1e-9)
            assertEquals(dir.second * 2.4, placement.y, 1e-9)
            assertEquals(dir.third * 2.4, placement.z, 1e-9)
        }
    }

    @Test
    fun belowHorizonPlateIsHidden() {
        assertNull(NameplateOrientation.place(120.0, -0.01, distanceMeters = 2.4))
        assertNull(NameplateOrientation.place(120.0, -30.0, distanceMeters = 2.4))
    }

    @Test
    fun plateAtHorizonIsLiftedAboveGround() {
        val placement = NameplateOrientation.place(90.0, 0.0, distanceMeters = 2.0)!!
        assertEquals(NameplateOrientation.DEFAULT_MIN_ALT_DEG, placement.liftedDeg, 1e-9)
        assertTrue("抬高后 y 必须在地平线以上", placement.y > 0.0)
        assertTrue(placement.y >= 2.0 * kotlin.math.sin(Math.toRadians(2.9999)))
    }

    @Test
    fun plateJustAboveHorizonStillLifted() {
        val placement = NameplateOrientation.place(180.0, 1.0, distanceMeters = 2.0)!!
        assertEquals(2.0, placement.liftedDeg, 1e-9)
        assertTrue(placement.y > 0.0)
    }

    @Test
    fun plateAboveMinimumIsNotLifted() {
        val placement = NameplateOrientation.place(180.0, 20.0, distanceMeters = 2.0)!!
        assertEquals(0.0, placement.liftedDeg, 1e-9)
    }

    @Test
    fun invalidInputsAreRejected() {
        assertNull(NameplateOrientation.place(Double.NaN, 10.0, 2.0))
        assertNull(NameplateOrientation.place(10.0, Double.NaN, 2.0))
        assertNull(NameplateOrientation.place(10.0, 10.0, 0.0))
        assertNull(NameplateOrientation.place(10.0, 10.0, -1.0))
        assertNull(NameplateOrientation.place(10.0, 10.0, Double.POSITIVE_INFINITY))
    }

    @Test
    fun zenithPlateIsValid() {
        val placement = NameplateOrientation.place(0.0, 90.0, distanceMeters = 1.5)!!
        assertEquals(0.0, placement.x, 1e-9)
        assertEquals(1.5, placement.y, 1e-9)
        assertEquals(0.0, placement.z, 1e-9)
        val forward = NameplateOrientation.rotatedPlusZ(placement)
        assertEquals(0.0, forward.first, 1e-6)
        assertEquals(-1.0, forward.second, 1e-6)
    }
}
