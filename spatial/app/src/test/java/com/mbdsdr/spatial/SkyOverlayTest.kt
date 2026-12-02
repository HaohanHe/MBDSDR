package com.mbdsdr.spatial

import com.mbdsdr.spatial.sky.DomeBlending
import com.mbdsdr.spatial.sky.DomeOverlayParams
import com.mbdsdr.spatial.sky.HorizonFade
import com.mbdsdr.spatial.sky.SkyDisplayMode
import com.mbdsdr.spatial.sky.SkyModeStateMachine
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 显示模式状态机：模式只能在下一次 openStage 生效，切换必须留下可回滚的 pending。 */
class SkyModeStateMachineTest {

    @Test
    fun defaultModeIsPassthrough() {
        val machine = SkyModeStateMachine()
        assertEquals(SkyDisplayMode.PASSTHROUGH, machine.current)
        assertNull(machine.pending)
        assertFalse(machine.switching)
    }

    @Test
    fun toggleSwitchesBothWays() {
        assertEquals(SkyDisplayMode.VR, SkyDisplayMode.PASSTHROUGH.toggled())
        assertEquals(SkyDisplayMode.PASSTHROUGH, SkyDisplayMode.VR.toggled())
        assertEquals(
            SkyDisplayMode.PASSTHROUGH,
            SkyDisplayMode.PASSTHROUGH.toggled().toggled(),
        )
    }

    @Test
    fun requestingCurrentModeIsNoOp() {
        val machine = SkyModeStateMachine(SkyDisplayMode.VR)
        assertFalse(machine.request(SkyDisplayMode.VR))
        assertNull(machine.pending)
        assertEquals(SkyDisplayMode.VR, machine.current)
    }

    @Test
    fun requestDifferentModeNeedsReenterThenCommit() {
        val machine = SkyModeStateMachine(SkyDisplayMode.PASSTHROUGH)
        assertTrue(machine.request(SkyDisplayMode.VR))
        assertTrue(machine.switching)
        assertEquals(SkyDisplayMode.VR, machine.pending)
        // 未重进前，当前模式不能被提前改写。
        assertEquals(SkyDisplayMode.PASSTHROUGH, machine.current)

        assertEquals(SkyDisplayMode.VR, machine.commit())
        assertEquals(SkyDisplayMode.VR, machine.current)
        assertNull(machine.pending)
        assertFalse(machine.switching)
    }

    @Test
    fun cancelKeepsOldModeAfterReenterFailure() {
        val machine = SkyModeStateMachine(SkyDisplayMode.PASSTHROUGH)
        machine.request(SkyDisplayMode.VR)
        machine.cancel()
        assertEquals(SkyDisplayMode.PASSTHROUGH, machine.current)
        assertNull(machine.pending)
    }

    @Test
    fun stageStyleNumbersMatchPicoContract() {
        // 6.2.8 aar: StageStyle AUTOMATIC=0, MIXED=1, PROGRESSIVE=2, FULL=3.
        assertEquals(1, SkyDisplayMode.PASSTHROUGH.stageStyleValue)
        assertEquals(3, SkyDisplayMode.VR.stageStyleValue)
        assertEquals(SkyDisplayMode.PASSTHROUGH, SkyDisplayMode.fromStageStyleValue(1))
        assertEquals(SkyDisplayMode.VR, SkyDisplayMode.fromStageStyleValue(3))
        // 未知/空值按安全默认（透视）处理，不静默变成纯 VR。
        assertEquals(SkyDisplayMode.PASSTHROUGH, SkyDisplayMode.fromStageStyleValue(null))
        assertEquals(SkyDisplayMode.PASSTHROUGH, SkyDisplayMode.fromStageStyleValue(0))
    }

    @Test
    fun preferenceParsingFallsBackToPassthrough() {
        assertEquals(SkyDisplayMode.PASSTHROUGH, SkyDisplayMode.fromPref("passthrough"))
        assertEquals(SkyDisplayMode.VR, SkyDisplayMode.fromPref("vr"))
        assertEquals(SkyDisplayMode.PASSTHROUGH, SkyDisplayMode.fromPref(null))
        assertEquals(SkyDisplayMode.PASSTHROUGH, SkyDisplayMode.fromPref(""))
        assertEquals(SkyDisplayMode.PASSTHROUGH, SkyDisplayMode.fromPref("full"))
    }
}

/** 穹顶透明度参数：透视下不允许出现不透明全屏底板。 */
class DomeOverlayParamsTest {

    @Test
    fun passthroughHasNoOpaqueBackdrop() {
        val p = DomeOverlayParams.forMode(SkyDisplayMode.PASSTHROUGH)
        assertEquals(DomeBlending.ADD, p.skyBlending)
        assertFalse("透视下天球不能写深度挡住真实环境", p.skyDepthWrite)
        assertTrue("星点需要整体压一点亮度", p.skyOpacity in 0.8f..0.99f)
        assertEquals(DomeBlending.TRANSPARENT, p.groundBlending)
        assertTrue("地面仍在，只是透明度按高度渐变", p.groundVisible)
        assertFalse(p.horizonFogVisible)
        assertTrue(p.horizonFadeMaxAlpha > 0f)
    }

    @Test
    fun vrRestoresOpaqueDomeAndGround() {
        val p = DomeOverlayParams.forMode(SkyDisplayMode.VR)
        assertEquals(DomeBlending.OPAQUE, p.skyBlending)
        assertTrue(p.skyDepthWrite)
        assertEquals(1f, p.skyOpacity)
        assertEquals(DomeBlending.OPAQUE, p.groundBlending)
        assertTrue(p.groundVisible)
        assertTrue(p.horizonFogVisible)
        assertEquals(0f, p.horizonFadeMaxAlpha)
    }

    @Test
    fun passthroughGroundFadeUsesTheSameCurveAsTests() {
        val p = DomeOverlayParams.forMode(SkyDisplayMode.PASSTHROUGH)
        assertEquals(HorizonFade.HORIZON_DEG, p.horizonFadeStartDeg, 1e-9)
        assertEquals(HorizonFade.FULL_DEG, p.horizonFadeFullDeg, 1e-9)
        assertEquals(0f, HorizonFade.alphaAt(0.0, p.horizonFadeMaxAlpha), 1e-6f)
        assertEquals(
            p.horizonFadeMaxAlpha,
            HorizonFade.alphaAt(-18.0, p.horizonFadeMaxAlpha),
            1e-6f,
        )
    }

    @Test
    fun everyModeProducesFiniteParams() {
        SkyDisplayMode.entries.forEach { mode ->
            val p = DomeOverlayParams.forMode(mode)
            assertEquals(mode, p.mode)
            assertTrue(p.skyOpacity.isFinite() && p.skyOpacity in 0f..1f)
            assertTrue(p.horizonFadeMaxAlpha.isFinite())
        }
    }
}

/** 地平线淡出曲线：地平线上全透明，向下 smoothstep 到上限，单调、有界。 */
class HorizonFadeTest {

    private val max = 0.6f

    @Test
    fun aboveHorizonIsFullyTransparent() {
        assertEquals(0f, HorizonFade.alphaAt(0.0, max), 1e-6f)
        assertEquals(0f, HorizonFade.alphaAt(0.5, max), 1e-6f)
        assertEquals(0f, HorizonFade.alphaAt(89.0, max), 1e-6f)
    }

    @Test
    fun atOrBelowFullDepthClampsToMax() {
        assertEquals(max, HorizonFade.alphaAt(-18.0, max), 1e-6f)
        assertEquals(max, HorizonFade.alphaAt(-40.0, max), 1e-6f)
        assertEquals(max, HorizonFade.alphaAt(-90.0, max), 1e-6f)
    }

    @Test
    fun curveIsMonotonicNonDecreasingGoingDown() {
        var previous = HorizonFade.alphaAt(2.0, max)
        var alt = 1.5
        while (alt >= -22.0) {
            val current = HorizonFade.alphaAt(alt, max)
            assertTrue("alt=$alt alpha 应单调不减", current >= previous - 1e-6)
            previous = current
            alt -= 0.5
        }
    }

    @Test
    fun smoothstepMidpointIsHalfMax() {
        val mid = (HorizonFade.HORIZON_DEG + HorizonFade.FULL_DEG) / 2.0
        assertEquals(max / 2f, HorizonFade.alphaAt(mid, max), 1e-5f)
    }

    @Test
    fun alphaNeverExceedsConfiguredMax() {
        var alt = 5.0
        while (alt >= -30.0) {
            assertTrue(HorizonFade.alphaAt(alt, max) in 0f..max)
            alt -= 0.25
        }
    }

    @Test
    fun maxAlphaIsClampedAndInvalidValuesAreSafe() {
        assertEquals(0f, HorizonFade.alphaAt(-30.0, -1f), 1e-6f)
        assertEquals(1f, HorizonFade.alphaAt(-30.0, 2f), 1e-6f)
        assertEquals(0f, HorizonFade.alphaAt(Double.NaN, max), 1e-6f)
        // 参数写反时退化为以 fullDeg 为界的阶跃，不产生 NaN。
        assertEquals(max, HorizonFade.alphaAt(-1.0, max, startDeg = -10.0, fullDeg = 0.0), 1e-6f)
        assertEquals(0f, HorizonFade.alphaAt(1.0, max, startDeg = -10.0, fullDeg = 0.0), 1e-6f)
    }

    @Test
    fun equirectTextureVAndAltitudeRoundTrip() {
        assertEquals(90.0, HorizonFade.altitudeForTextureV(0.0), 1e-9)
        assertEquals(0.0, HorizonFade.altitudeForTextureV(0.5), 1e-9)
        assertEquals(-90.0, HorizonFade.altitudeForTextureV(1.0), 1e-9)
        val midV = HorizonFade.textureVForAltitude(30.0)
        assertEquals(30.0, HorizonFade.altitudeForTextureV(midV), 1e-9)
        // 超范围输入被夹紧，不产生越界行号。
        assertEquals(1.0, HorizonFade.textureVForAltitude(-120.0), 1e-9)
        assertEquals(0.0, HorizonFade.textureVForAltitude(120.0), 1e-9)
    }

    @Test
    fun fadeAtHorizonStartsExactlyAtZeroAndNoHardJump() {
        val justAbove = HorizonFade.alphaAt(0.01, max)
        val justBelow = HorizonFade.alphaAt(-0.01, max)
        assertEquals(0f, justAbove, 1e-6f)
        assertTrue("地平线下第一小步就应开始淡出，不能是阶跃", justBelow > 0f)
        assertTrue("第一步必须很小，避免硬边", justBelow < 0.01f)
    }
}
