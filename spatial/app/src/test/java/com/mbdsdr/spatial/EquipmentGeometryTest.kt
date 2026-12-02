package com.mbdsdr.spatial

import com.mbdsdr.spatial.equipment.EquatorialPose
import com.mbdsdr.spatial.equipment.Quatd
import com.mbdsdr.spatial.equipment.Vec3d
import com.mbdsdr.spatial.equipment.angularSeparationDeg
import com.mbdsdr.spatial.equipment.antennaArrayYawQuat
import com.mbdsdr.spatial.equipment.downsampleArc
import com.mbdsdr.spatial.equipment.equatorialPose
import com.mbdsdr.spatial.equipment.passArcWorldPoints
import com.mbdsdr.spatial.equipment.rotatorPose
import com.mbdsdr.spatial.equipment.satellitePlacement
import com.mbdsdr.spatial.equipment.shortestAzDeltaDeg
import com.mbdsdr.spatial.equipment.worldDirection
import kotlin.math.abs
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 第一批设备几何契约：天顶 +Y、北 -Z、东 +X，地面设备 +Z 为指向轴。
 * 这些用例不依赖 PICO SDK 或真机，坐标写反会在这里直接失败。
 */
class EquipmentGeometryTest {

    private val eps = 1e-6

    @Test
    fun cardinalWorldDirectionsFollowZenithPlusYNorthMinusZEastPlusX() {
        assertVec(Vec3d(0.0, 0.0, -1.0), worldDirection(0.0, 0.0))
        assertVec(Vec3d(1.0, 0.0, 0.0), worldDirection(90.0, 0.0))
        assertVec(Vec3d(0.0, 0.0, 1.0), worldDirection(180.0, 0.0))
        assertVec(Vec3d(-1.0, 0.0, 0.0), worldDirection(270.0, 0.0))
        assertVec(Vec3d(0.0, 1.0, 0.0), worldDirection(123.0, 90.0))
    }

    @Test
    fun rotatorQuaternionsPointLocalPlusZAtRequestedAzimuthAndAltitude() {
        for (az in doubleArrayOf(0.0, 37.0, 90.0, 180.0, 271.0, 359.5)) {
            for (alt in doubleArrayOf(0.0, 12.5, 45.0, 89.0)) {
                val pose = rotatorPose(az, alt)
                assertVec(worldDirection(az, alt), pose.pointing, 1e-9)
                assertVec(worldDirection(az, alt), pose.combinedQuat.rotate(Vec3d.FORWARD), 1e-9)
                assertQuatUnit(pose.azimuthQuat)
                assertQuatUnit(pose.elevationQuat)
            }
        }
    }

    @Test
    fun rotatorHomeKeepsPointingAxisOnNorthHorizon() {
        val pose = rotatorPose(0.0, 0.0)
        // 契约：home 姿态下方位组绕 Y 转 180°，俯仰组为单位阵；
        // 指向轴由方位/俯仰两组分解承担，俯仰组本身不把 +Z 转到北。
        assertVec(Vec3d(0.0, 0.0, -1.0), pose.azimuthQuat.rotate(Vec3d.FORWARD))
        assertEquals("home 姿态俯仰四元数必须是单位阵", 1.0, pose.elevationQuat.w, eps)
        assertEquals("home 姿态俯仰四元数必须是单位阵", 0.0, pose.elevationQuat.x, eps)
        assertEquals("home 姿态俯仰四元数必须是单位阵", 0.0, pose.elevationQuat.y, eps)
        assertEquals("home 姿态俯仰四元数必须是单位阵", 0.0, pose.elevationQuat.z, eps)
        assertVec(Vec3d(0.0, 0.0, 1.0), pose.elevationQuat.rotate(Vec3d.FORWARD))
    }

    @Test
    fun antennaArrayOnlyYawsAndKeepsElementsHorizontal() {
        val yaw = antennaArrayYawQuat(90.0)
        assertVec(Vec3d(1.0, 0.0, 0.0), yaw.rotate(Vec3d.FORWARD), 1e-9)
        // 横担沿局部 X，方位 90° 后应指向 -Z（北）。
        assertVec(Vec3d(0.0, 0.0, -1.0), yaw.rotate(Vec3d(1.0, 0.0, 0.0)), 1e-9)
    }

    @Test
    fun equatorialCombinedQuaternionPointsAtTargetAndDeclinationMatchesPolarProjection() {
        for (lat in doubleArrayOf(0.0, 23.5, 31.2, 40.0, 60.0)) {
            for (az in doubleArrayOf(0.0, 35.0, 90.0, 180.0, 300.0)) {
                for (alt in doubleArrayOf(5.0, 30.0, 65.0, 88.0)) {
                    val pose = equatorialPose(az, alt, lat)
                    assertVec(worldDirection(az, alt), pose.pointing, 1e-6)
                    val polar = Vec3d(0.0, Math.sin(Math.toRadians(lat)), -Math.cos(Math.toRadians(lat)))
                    val target = worldDirection(az, alt)
                    val expectedDec = Math.toDegrees(Math.asin(polar.dot(target).coerceIn(-1.0, 1.0)))
                    assertEquals("az=$az alt=$alt lat=$lat", expectedDec, pose.declinationDeg, 1e-6)
                    assertQuatUnit(pose.raQuat)
                    assertQuatUnit(pose.decQuat)
                }
            }
        }
    }

    @Test
    fun equatorialPoseHandlesTheMeridianHomeAndPolarCases() {
        val home: EquatorialPose = equatorialPose(180.0, 50.0, 40.0)
        // 纬度 40°、赤纬 0 的赤道子午线在正南 50° 高。
        assertVec(Vec3d(0.0, Math.sin(Math.toRadians(50.0)), Math.cos(Math.toRadians(50.0))), home.pointing, 1e-6)
        assertEquals(0.0, home.declinationDeg, 1e-6)

        val nearPole = equatorialPose(0.0, 40.0, 40.0)
        assertEquals(90.0, nearPole.declinationDeg, 1e-4)
        assertVec(worldDirection(0.0, 40.0), nearPole.pointing, 1e-6)
    }

    @Test
    fun satelliteSitsOnTheShellWithFlightTangentAndRadialUp() {
        val placement = satellitePlacement(
            azDeg = 120.0,
            altDeg = 35.0,
            previous = 118.0 to 34.0,
            next = 122.0 to 36.0,
            shellRadiusM = 54.0,
        )
        assertEquals(54.0, placement.position.length(), 1e-6)
        val radial = placement.position.normalized()
        val forward = placement.orientation.rotate(Vec3d.FORWARD)
        val up = placement.orientation.rotate(Vec3d.UP)
        val right = placement.orientation.rotate(Vec3d(1.0, 0.0, 0.0))
        assertVec(radial, up, 1e-6)
        assertTrue("飞行方向必须与径向垂直", abs(forward.dot(radial)) < 1e-6)
        assertTrue("两翼方向必须与径向垂直", abs(right.dot(radial)) < 1e-6)
        assertVec(forward, right.cross(up), 1e-6)
        assertVec(right, up.cross(forward), 1e-6)
        assertQuatUnit(placement.orientation)
    }

    @Test
    fun passArcDownsamplesToTwelvePointsAndKeepsBothEnds() {
        val track = (0 until 40).map { i -> (10.0 + i * 2.0) to (5.0 + i) }
        val arc = downsampleArc(track, 12)
        assertEquals(12, arc.size)
        assertEquals(track.first(), arc.first())
        assertEquals(track.last(), arc.last())
        val world = passArcWorldPoints(track, 12)
        assertEquals(12, world.size)
        assertEquals(54.0, world.first().length(), 1e-6)
        assertEquals(54.0, world.last().length(), 1e-6)
    }

    @Test
    fun angularSeparationAndShortestAzimuthWrapAroundCorrectly() {
        val separation = angularSeparationDeg(worldDirection(0.0, 0.0), worldDirection(90.0, 0.0))
        assertNotNull(separation)
        assertEquals(90.0, separation!!, 1e-9)
        assertEquals(20.0, shortestAzDeltaDeg(350.0, 10.0), 1e-9)
        assertEquals(-20.0, shortestAzDeltaDeg(10.0, 350.0), 1e-9)
        assertEquals(180.0, abs(shortestAzDeltaDeg(0.0, 180.0)), 1e-9)
    }

    private fun assertVec(expected: Vec3d, actual: Vec3d, tolerance: Double = eps) {
        assertEquals("x", expected.x, actual.x, tolerance)
        assertEquals("y", expected.y, actual.y, tolerance)
        assertEquals("z", expected.z, actual.z, tolerance)
    }

    private fun assertQuatUnit(q: Quatd) {
        assertEquals(1.0, Math.sqrt(q.x * q.x + q.y * q.y + q.z * q.z + q.w * q.w), 1e-9)
    }
}
