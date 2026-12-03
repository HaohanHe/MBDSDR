package com.mbdsdr.spatial

import com.mbdsdr.spatial.equipment.EquipmentYaw
import com.mbdsdr.spatial.equipment.Vec3d
import com.mbdsdr.spatial.equipment.angularSeparationDeg
import com.mbdsdr.spatial.equipment.antennaArrayYawQuat
import com.mbdsdr.spatial.equipment.equatorialPose
import com.mbdsdr.spatial.equipment.rotatorPose
import com.mbdsdr.spatial.equipment.satellitePlacement
import com.mbdsdr.spatial.equipment.worldDirection
import com.mbdsdr.spatial.sky.SkyOrientation
import com.mbdsdr.spatial.sky.StageYaw
import com.pico.spatial.core.math.Vector3
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 3D 设备/卫星与天球的一致性：stage yaw 残差必须两边同源。
 *
 * 天球侧已经按 `StageYaw` 补偿，这里钉住 3D 侧（云台、赤道仪、天线阵、卫星）
 * 在同一残差下指向同一个世界方向；残差清除/失效后回到未补偿状态。
 * 只用生产路径上的 [EquipmentYaw.stageAzDeg]，不在这里重写角度换算。
 */
class EquipmentYawCompensationTest {

    @After
    fun clearStageYaw() {
        StageYaw.offsetDeg = 0.0
    }

    private fun toVec(d: Vector3) = Vec3d(d.x.toDouble(), d.y.toDouble(), d.z.toDouble())

    private fun separation(a: Vec3d, b: Vec3d): Double =
        angularSeparationDeg(a, b) ?: error("零向量无法比较方向")

    private val targets = listOf(
        0.0 to 5.0,
        37.0 to 20.0,
        90.0 to 45.0,
        180.0 to 10.0,
        271.0 to 70.0,
    )

    @Test
    fun fiveDegreeYawPuts3dDevicesOnTheSameSkyDirection() {
        StageYaw.offsetDeg = 5.0

        for ((az, alt) in targets) {
            val sky = toVec(SkyOrientation.worldDir(az, alt))
            val stageAz = EquipmentYaw.stageAzDeg(az)

            val rotator = rotatorPose(stageAz, alt).pointing
            assertTrue(
                "云台 az=$az alt=$alt 与天球误差 ${separation(rotator, sky)}° 应 <0.2°",
                separation(rotator, sky) < 0.2,
            )

            val equatorial = equatorialPose(stageAz, alt, 40.0).pointing
            assertTrue(
                "赤道仪 az=$az alt=$alt 与天球误差 ${separation(equatorial, sky)}° 应 <0.2°",
                separation(equatorial, sky) < 0.2,
            )

            val satellite = satellitePlacement(
                stageAz,
                alt,
                EquipmentYaw.stageAzDeg(az - 2.0) to alt - 1.0,
                EquipmentYaw.stageAzDeg(az + 2.0) to alt + 1.0,
                shellRadiusM = 54.0,
            ).position
            assertTrue(
                "卫星 az=$az alt=$alt 与天球误差 ${separation(satellite, sky)}° 应 <0.2°",
                separation(satellite, sky) < 0.2,
            )
        }
    }

    @Test
    fun antennaArrayYawFollowsTheSameCompensation() {
        StageYaw.offsetDeg = 5.0
        for (az in doubleArrayOf(0.0, 45.0, 90.0, 180.0, 271.0)) {
            val sky = toVec(SkyOrientation.worldDir(az, 0.0))
            val array = antennaArrayYawQuat(EquipmentYaw.stageAzDeg(az)).rotate(Vec3d.FORWARD)
            assertTrue(
                "天线阵 az=$az 与天球误差 ${separation(array, sky)}° 应 <0.2°",
                separation(array, sky) < 0.2,
            )
        }
    }

    @Test
    fun clearingOrInvalidatingResidualReturnsToUncompensated() {
        val az = 123.0
        val alt = 30.0
        val uncompensated = worldDirection(az, alt)

        // 有残差时必须真的偏出去，否则下面的「回到未补偿」是空断言。
        StageYaw.offsetDeg = 5.0
        val compensated = rotatorPose(EquipmentYaw.stageAzDeg(az), alt).pointing
        assertTrue("+5° 残差应让 3D 指向偏开 >1°", separation(compensated, uncompensated) > 1.0)

        // 清除校准：3D 回到真方位直出，与天球 offset=0 完全一致。
        StageYaw.offsetDeg = 0.0
        val cleared = rotatorPose(EquipmentYaw.stageAzDeg(az), alt).pointing
        assertTrue("清除残差后应回到未补偿方向", separation(cleared, uncompensated) < 1e-9)
        assertTrue(
            "清除残差后应与天球 offset=0 一致",
            separation(cleared, toVec(SkyOrientation.worldDir(az, alt))) < 1e-9,
        )

        // 残差失效（NaN）也不能把它当有效值塞进三角函数。
        StageYaw.offsetDeg = Double.NaN
        val invalid = rotatorPose(EquipmentYaw.stageAzDeg(az), alt).pointing
        assertTrue("NaN 残差应按 0 处理", separation(invalid, uncompensated) < 1e-9)
    }
}
