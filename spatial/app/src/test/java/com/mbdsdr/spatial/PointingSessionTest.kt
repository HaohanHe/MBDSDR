package com.mbdsdr.spatial

import com.mbdsdr.spatial.pointing.Hand
import com.mbdsdr.spatial.pointing.IdleReason
import com.mbdsdr.spatial.pointing.PointingConfig
import com.mbdsdr.spatial.pointing.PointingController
import com.mbdsdr.spatial.pointing.PointingSelection
import com.mbdsdr.spatial.pointing.PointingSession
import com.mbdsdr.spatial.pointing.PointingState
import com.mbdsdr.spatial.pointing.PointingTarget
import com.mbdsdr.spatial.pointing.TargetKind
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PointingSessionTest {

    private val config = PointingConfig(
        coneDeg = 4.0,
        ambiguityGapDeg = 0.15,
        holdMillis = 3_000L,
        sampleTimeoutMillis = 500L,
    )

    private val vega = PointingTarget("star:Vega", "织女星", TargetKind.STAR, altDeg = 45.0, azDeg = 100.0)
    private val altair = PointingTarget("star:Altair", "牛郎星", TargetKind.STAR, altDeg = 50.0, azDeg = 140.0)

    private fun session() = PointingSession(config)

    private fun PointingSession.aim(hand: Hand, target: PointingTarget, at: Long) =
        onEvent(
            com.mbdsdr.spatial.pointing.PointingEvent.Aim(
                hand, PointingSelection.Selected(target, 0.5), at,
            )
        )

    private fun PointingSession.release(hand: Hand, at: Long) =
        onEvent(com.mbdsdr.spatial.pointing.PointingEvent.Release(hand, at))

    private fun PointingSession.miss(hand: Hand, at: Long) =
        onEvent(
            com.mbdsdr.spatial.pointing.PointingEvent.Aim(
                hand, PointingSelection.NoTarget, at,
            )
        )

    @Test
    fun releaseHoldsForThreeSecondsThenExpires() {
        val s = session()
        s.aim(Hand.RIGHT, vega, at = 0)
        assertTrue(s.state is PointingState.Tracking)
        s.release(Hand.RIGHT, at = 1_000)

        val held = s.state
        assertTrue(held is PointingState.Held)
        held as PointingState.Held
        assertEquals(4_000L, held.holdUntilMillis)

        s.tick(3_999)
        assertTrue(s.state is PointingState.Held)
        assertEquals(1L, s.outcome().remainingHoldMillis(3_999))

        s.tick(4_000)
        assertTrue(s.state is PointingState.Idle)
        assertEquals(IdleReason.HOLD_EXPIRED, s.reason)
        assertNull(s.outcome().activeTarget)
    }

    @Test
    fun repeatedNoTargetSamplesDoNotExtendHold() {
        val s = session()
        s.aim(Hand.RIGHT, vega, at = 0)
        s.miss(Hand.RIGHT, at = 1_000)
        s.miss(Hand.RIGHT, at = 2_000)
        s.miss(Hand.RIGHT, at = 3_000)
        s.tick(3_999)
        assertTrue(s.state is PointingState.Held)
        s.tick(4_000)
        assertTrue(s.state is PointingState.Idle)
    }

    @Test
    fun reAimingSameTargetCancelsHold() {
        val s = session()
        s.aim(Hand.RIGHT, vega, at = 0)
        s.release(Hand.RIGHT, at = 1_000)
        assertTrue(s.state is PointingState.Held)

        s.aim(Hand.RIGHT, vega, at = 2_000)
        val tracking = s.state
        assertTrue(tracking is PointingState.Tracking)
        tracking as PointingState.Tracking
        assertEquals("star:Vega", tracking.target.id)
        assertEquals(2_000L, tracking.sinceMillis)
    }

    @Test
    fun reAimingNewTargetReplacesHeldTarget() {
        val s = session()
        s.aim(Hand.RIGHT, vega, at = 0)
        s.release(Hand.RIGHT, at = 1_000)
        s.aim(Hand.RIGHT, altair, at = 2_000)
        val tracking = s.state as PointingState.Tracking
        assertEquals("star:Altair", tracking.target.id)
    }

    @Test
    fun rightHandWinsWhenBothHandsPointDifferentTargets() {
        val s = session()
        s.aim(Hand.RIGHT, vega, at = 0)
        val outcome = s.aim(Hand.LEFT, altair, at = 10)

        val tracking = outcome.state as PointingState.Tracking
        assertEquals(Hand.RIGHT, tracking.hand)
        assertEquals("star:Vega", tracking.target.id)
        assertTrue(outcome.conflict)
        assertEquals(Hand.LEFT, outcome.otherHand)
        assertEquals("star:Altair", outcome.otherHandTarget?.id)

        // 释放非活动手不影响右手指向。
        s.release(Hand.LEFT, at = 100)
        assertEquals("star:Vega", (s.state as PointingState.Tracking).target.id)
    }

    @Test
    fun releasingRightHandFallsBackToLeftIfStillAiming() {
        val s = session()
        s.aim(Hand.RIGHT, vega, at = 0)
        s.aim(Hand.LEFT, altair, at = 10)
        s.release(Hand.RIGHT, at = 20)
        val tracking = s.state as PointingState.Tracking
        assertEquals(Hand.LEFT, tracking.hand)
        assertEquals("star:Altair", tracking.target.id)
    }

    @Test
    fun staleOtherHandDoesNotKeepConflictFlag() {
        val s = session()
        s.aim(Hand.RIGHT, vega, at = 0)
        s.aim(Hand.LEFT, altair, at = 10)
        assertTrue(s.outcome().conflict)

        // 右手样本已超时、左手仍在宽限内：切到左手，冲突标记清零。
        val outcome = s.tick(505)
        val tracking = outcome.state as PointingState.Tracking
        assertEquals(Hand.LEFT, tracking.hand)
        assertFalse(outcome.conflict)
        assertNull(outcome.otherHandTarget)
    }

    @Test
    fun staleSamplesHoldFromLastSamplePlusTimeout() {
        val s = session()
        s.aim(Hand.RIGHT, vega, at = 0)
        s.tick(499)
        assertTrue(s.state is PointingState.Tracking)

        s.tick(501)
        val held = s.state as PointingState.Held
        assertEquals(500L, held.releasedAtMillis)
        assertEquals(3_500L, held.holdUntilMillis)

        s.tick(3_499)
        assertTrue(s.state is PointingState.Held)
        s.tick(3_500)
        assertTrue(s.state is PointingState.Idle)
    }

    @Test
    fun inputLostHoldsThenExpires() {
        val s = session()
        s.aim(Hand.RIGHT, vega, at = 0)
        s.onEvent(com.mbdsdr.spatial.pointing.PointingEvent.InputLost(atMillis = 100))
        val held = s.state as PointingState.Held
        assertEquals(3_100L, held.holdUntilMillis)
        assertEquals(IdleReason.INPUT_UNAVAILABLE, s.reason)
        s.tick(3_100)
        assertTrue(s.state is PointingState.Idle)
    }

    @Test
    fun noTargetAimWhileTrackingStartsHold() {
        val s = session()
        s.aim(Hand.RIGHT, vega, at = 0)
        val outcome = s.miss(Hand.RIGHT, at = 1_000)
        assertTrue(outcome.state is PointingState.Held)
        assertEquals(4_000L, (outcome.state as PointingState.Held).holdUntilMillis)
        assertEquals(IdleReason.NO_TARGET, outcome.reason)
    }

    @Test
    fun belowHorizonAimNeverHighlights() {
        val s = session()
        val outcome = s.onEvent(
            com.mbdsdr.spatial.pointing.PointingEvent.Aim(
                Hand.RIGHT, PointingSelection.BelowHorizon, atMillis = 0,
            )
        )
        assertTrue(outcome.state is PointingState.Idle)
        assertEquals(IdleReason.BELOW_HORIZON, outcome.reason)
    }

    @Test
    fun ambiguousAimNeverHighlights() {
        val s = session()
        val outcome = s.onEvent(
            com.mbdsdr.spatial.pointing.PointingEvent.Aim(
                Hand.RIGHT,
                PointingSelection.Ambiguous(vega, altair, 0.5, 0.55, 0.05),
                atMillis = 0,
            )
        )
        assertTrue(outcome.state is PointingState.Idle)
        assertEquals(IdleReason.AMBIGUOUS, outcome.reason)
        assertNull(outcome.activeTarget)
    }

    @Test
    fun controllerUsesSameStateMachine() {
        val controller = PointingController(config)
        val targets = listOf(vega)
        controller.aim(Hand.RIGHT, 100.0, 45.0, targets, atMillis = 0)
        assertTrue(controller.outcome.state is PointingState.Tracking)

        controller.release(Hand.RIGHT, atMillis = 1_000)
        assertTrue(controller.outcome.state is PointingState.Held)
        assertFalse(controller.outcome.conflict)

        controller.tick(4_000)
        assertTrue(controller.outcome.state is PointingState.Idle)
    }
}
