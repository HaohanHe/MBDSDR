package com.mbdsdr.spatial

import com.mbdsdr.spatial.equipment.DeviceState
import com.mbdsdr.spatial.equipment.EquipmentStatusColors
import com.mbdsdr.spatial.equipment.GuidancePhase
import com.mbdsdr.spatial.equipment.GuidanceSample
import com.mbdsdr.spatial.equipment.GuidanceStateMachine
import com.mbdsdr.spatial.equipment.MountMotion
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 指引状态机与云台模拟的无真机测试矩阵（design 2.10--2.13）。
 *
 * 关键契约：设备锁定 ≠ 几何已对准；失锁用金色，不用红色。
 */
class GuidanceStateMachineTest {

    private fun sample(
        nowMs: Long,
        targetAz: Double? = 120.0,
        targetAlt: Double? = 40.0,
        poseAz: Double? = 120.0,
        poseAlt: Double? = 40.0,
        poseAtMs: Long = nowMs,
        toleranceDeg: Double? = 0.5,
        deviceState: DeviceState = DeviceState.LOCKED,
        deviceStateAtMs: Long = nowMs,
    ) = GuidanceSample(
        nowMs = nowMs,
        targetAzDeg = targetAz,
        targetAltDeg = targetAlt,
        poseAzDeg = poseAz,
        poseAltDeg = poseAlt,
        poseAtMs = poseAtMs,
        toleranceDeg = toleranceDeg,
        deviceState = deviceState,
        deviceStateAtMs = deviceStateAtMs,
    )

    @Test
    fun alignedRequiresThreeHundredMillisecondsInsideTolerance() {
        val machine = GuidanceStateMachine()
        assertEquals(GuidancePhase.POINTING, machine.update(sample(0)).phase)
        assertEquals(GuidancePhase.POINTING, machine.update(sample(299)).phase)
        val aligned = machine.update(sample(300))
        assertEquals(GuidancePhase.ALIGNED, aligned.phase)
        assertTrue("已对准必须带误差数值", aligned.label.contains("±0.5"))
    }

    @Test
    fun deviceLockedAndGeometryAlignedAreReportedSeparately() {
        val locked = GuidanceStateMachine()
        locked.update(sample(0, deviceState = DeviceState.LOCKED))
        assertTrue(
            "设备锁定且几何对准应同时保留两个结论",
            locked.update(sample(300, deviceState = DeviceState.LOCKED)).label.contains("云台锁定"),
        )

        val idle = GuidanceStateMachine()
        idle.update(sample(0, deviceState = DeviceState.IDLE))
        assertTrue(
            "几何对准不能推导设备锁定",
            idle.update(sample(300, deviceState = DeviceState.IDLE)).label.contains("设备未锁定"),
        )
    }

    @Test
    fun deviceLockedWithGeometryOffsetIsNotAligned() {
        val machine = GuidanceStateMachine()
        val decision = machine.update(sample(0, poseAz = 125.0, deviceState = DeviceState.LOCKED))
        assertEquals(GuidancePhase.DEVICE_LOCK_GEOMETRY_OFFSET, decision.phase)
        assertTrue(decision.label.contains("云台锁定"))
        assertTrue(decision.label.contains("几何偏差"))
    }

    @Test
    fun nullToleranceNeverEntersAligned() {
        val machine = GuidanceStateMachine()
        val decision = machine.update(sample(1_000, toleranceDeg = null))
        assertEquals(GuidancePhase.POINTING, decision.phase)
        assertTrue(decision.label.contains("无精度指标"))
        assertEquals(null, decision.normalizedError)
    }

    @Test
    fun stalePoseAndStaleDeviceDataDoNotReuseOldAlignment() {
        val poseStale = GuidanceStateMachine()
        assertEquals(GuidancePhase.ALIGNED, run {
            poseStale.update(sample(0))
            poseStale.update(sample(300)).phase
        })
        val stale = poseStale.update(sample(520, poseAtMs = 300))
        assertEquals(GuidancePhase.POSE_UNKNOWN, stale.phase)

        val deviceStale = GuidanceStateMachine()
        assertEquals(GuidancePhase.TARGET_OFFLINE,
            deviceStale.update(sample(0, deviceStateAtMs = -3_000)).phase)
    }

    @Test
    fun targetBelowHorizonIsLostWithReason() {
        val machine = GuidanceStateMachine()
        val decision = machine.update(sample(0, targetAlt = -5.0))
        assertEquals(GuidancePhase.LOST, decision.phase)
        assertTrue(decision.label.contains("目标低于地平线"))
    }

    @Test
    fun breakingAlignmentLatchesGeometryOffsetThenRecovers() {
        val machine = GuidanceStateMachine()
        machine.update(sample(0))
        assertEquals(GuidancePhase.ALIGNED, machine.update(sample(300)).phase)
        // 契约：设备已 LOCKED 且 5° = 10× 容差，立即判几何偏移，不走 200 ms 等待。
        assertEquals(
            GuidancePhase.DEVICE_LOCK_GEOMETRY_OFFSET,
            machine.update(sample(400, poseAz = 125.0)).phase,
        )
        assertEquals(
            GuidancePhase.DEVICE_LOCK_GEOMETRY_OFFSET,
            machine.update(sample(600, poseAz = 125.0)).phase,
        )
        // 重新对准：稳定 300 ms 后恢复 ALIGNED。
        assertEquals(GuidancePhase.POINTING, machine.update(sample(800)).phase)
        assertEquals(GuidancePhase.ALIGNED, machine.update(sample(1_100)).phase)
    }

    @Test
    fun hysteresisBandKeepsAlignedUntilItExceedsOnePointTwoFive() {
        val machine = GuidanceStateMachine()
        machine.update(sample(0))
        assertEquals(GuidancePhase.ALIGNED, machine.update(sample(300)).phase)
        // 设备未 LOCKED：0.6° 误差 = 1.2 倍容差，落在 1.25× 滞后带内，仍是已对准。
        assertEquals(
            GuidancePhase.ALIGNED,
            machine.update(sample(400, poseAlt = 40.6, deviceState = DeviceState.SLEWING)).phase,
        )
        // 设备未 LOCKED：0.7° = 1.4 倍容差，200 ms 后失锁。
        machine.update(sample(500, poseAlt = 40.7, deviceState = DeviceState.SLEWING))
        assertEquals(
            GuidancePhase.LOST,
            machine.update(sample(700, poseAlt = 40.7, deviceState = DeviceState.SLEWING)).phase,
        )
    }

    @Test
    fun lockedWithinHysteresisBandStillReportsGeometryOffsetImmediately() {
        val machine = GuidanceStateMachine()
        machine.update(sample(0))
        assertEquals(GuidancePhase.ALIGNED, machine.update(sample(300)).phase)
        // 设备已 LOCKED：0.6° = 1.2 倍容差，先判几何偏移，不被 1.25× 滞后带吸收。
        val decision = machine.update(sample(400, poseAlt = 40.6))
        assertEquals(GuidancePhase.DEVICE_LOCK_GEOMETRY_OFFSET, decision.phase)
        assertEquals(1.2, decision.normalizedError!!, 1e-6)
    }

    @Test
    fun mountMotionSlewsAtRateAndLocksOnArrival() {
        val mount = MountMotion(maxRateDegPerSec = 12.0, settleToleranceDeg = 0.3)
        mount.reset(0.0, 0.0)
        val first = mount.step(90.0, 30.0, dtMs = 1_000)
        assertEquals(12.0, first.azDeg, 1e-9)
        assertEquals(12.0, first.altDeg, 1e-9)
        assertEquals(DeviceState.SLEWING, first.state)
        assertTrue(!first.arrived)

        var step = first
        repeat(120) { step = mount.step(90.0, 30.0, dtMs = 1_000) }
        assertEquals(90.0, step.azDeg, 1e-6)
        assertEquals(30.0, step.altDeg, 1e-6)
        assertEquals(DeviceState.LOCKED, step.state)
        assertTrue(step.arrived)
    }

    @Test
    fun mountMotionReportsIdleLostAndOfflineWithoutMoving() {
        val mount = MountMotion()
        mount.reset(10.0, 20.0)
        assertEquals(DeviceState.IDLE, mount.step(null, null, 1_000).state)
        assertEquals(10.0, mount.azDeg, 1e-9)
        assertEquals(DeviceState.LOST, mount.step(90.0, -5.0, 1_000).state)
        assertEquals(10.0, mount.azDeg, 1e-9)
        assertEquals(DeviceState.OFFLINE, mount.step(90.0, 30.0, 1_000, offline = true).state)
        assertEquals(10.0, mount.azDeg, 1e-9)
    }

    @Test
    fun statusColorsUseCyanGoldGrayAndNeverRed() {
        val lost = EquipmentStatusColors.forDeviceState(DeviceState.LOST)
        assertEquals(EquipmentStatusColors.Gold, lost)
        assertEquals(EquipmentStatusColors.Gray, EquipmentStatusColors.forDeviceState(DeviceState.OFFLINE))
        assertEquals(EquipmentStatusColors.Cyan, EquipmentStatusColors.forDeviceState(DeviceState.SLEWING))
        assertEquals(0.6, EquipmentStatusColors.forDeviceState(DeviceState.IDLE).a.toDouble(), 1e-6)
        for (state in DeviceState.values()) {
            val color = EquipmentStatusColors.forDeviceState(state)
            assertFalse(
                "不得用大红色表示状态：$state",
                color.r > 0.7f && color.g < 0.25f && color.b < 0.2f,
            )
        }
    }
}
