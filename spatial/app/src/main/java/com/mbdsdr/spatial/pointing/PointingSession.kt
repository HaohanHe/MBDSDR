package com.mbdsdr.spatial.pointing

/** 没有高亮时，最后一次输入给出的原因；HUD 用它解释「为什么没指到」。 */
enum class IdleReason {
    NONE,
    NO_TARGET,
    BELOW_HORIZON,
    AMBIGUOUS,
    INPUT_UNAVAILABLE,
    HOLD_EXPIRED,
}

/**
 * 指向状态机。
 *
 * ```
 * IDLE --Aim 命中--> TRACKING --Release/丢样本/无目标--> HELD(3s) --到期--> IDLE
 *   ^                    |                                   |
 *   +---- Aim 未命中 -----+                                   +-- Aim 再命中 --> TRACKING
 * ```
 *
 * 约定：
 * - 只认事件时间与 [tick] 传入的时间，不读系统时钟，单测可直接注入毫秒；
 * - [PointingState.Held] 的到期时间在进入保持那一刻写死，后续 tick **不延长**；
 * - 右手优先：两只手分别指向不同目标时，采用右手，并暴露左手目标用于提示；
 * - 丢样本（手离开视野）按松开处理，保持窗口从「最后样本 + 宽限」起算。
 */
sealed interface PointingState {
    data object Idle : PointingState

    data class Tracking(
        val hand: Hand,
        val target: PointingTarget,
        val sinceMillis: Long,
    ) : PointingState

    data class Held(
        val target: PointingTarget,
        val releasedAtMillis: Long,
        val holdUntilMillis: Long,
    ) : PointingState
}

/** 状态机对外快照。 */
data class PointingOutcome(
    val state: PointingState,
    val reason: IdleReason = IdleReason.NONE,
    val conflict: Boolean = false,
    val otherHandTarget: PointingTarget? = null,
    val otherHand: Hand? = null,
) {
    val activeTarget: PointingTarget?
        get() = when (val s = state) {
            is PointingState.Tracking -> s.target
            is PointingState.Held -> s.target
            PointingState.Idle -> null
        }

    fun remainingHoldMillis(nowMillis: Long): Long = when (val s = state) {
        is PointingState.Held -> (s.holdUntilMillis - nowMillis).coerceAtLeast(0L)
        else -> 0L
    }
}

/** 指向输入事件。选中结果由 [PointingController] 或调用方先算好。 */
sealed interface PointingEvent {
    data class Aim(
        val hand: Hand,
        val selection: PointingSelection,
        val atMillis: Long,
    ) : PointingEvent

    data class Release(val hand: Hand, val atMillis: Long) : PointingEvent

    /** 手部追踪整体不可用（权限/设备/退后台）；等价于当前手松开。 */
    data class InputLost(val atMillis: Long) : PointingEvent
}

class PointingSession(private val config: PointingConfig = PointingConfig()) {

    private class HandTrack(var target: PointingTarget? = null, var lastSampleAt: Long = Long.MIN_VALUE)

    private val right = HandTrack()
    private val left = HandTrack()

    var state: PointingState = PointingState.Idle
        private set
    var reason: IdleReason = IdleReason.NONE
        private set
    private var conflict = false
    private var otherHandTarget: PointingTarget? = null
    private var otherHand: Hand? = null

    fun outcome(): PointingOutcome = PointingOutcome(
        state = state,
        reason = reason,
        conflict = conflict,
        otherHandTarget = otherHandTarget,
        otherHand = otherHand,
    )

    fun onEvent(event: PointingEvent): PointingOutcome {
        when (event) {
            is PointingEvent.Aim -> {
                val track = track(event.hand)
                track.lastSampleAt = event.atMillis
                when (val selection = event.selection) {
                    is PointingSelection.Selected -> {
                        track.target = selection.target
                        reason = IdleReason.NONE
                    }
                    else -> {
                        track.target = null
                        reason = selection.reason()
                    }
                }
                recompute(event.atMillis)
            }

            is PointingEvent.Release -> {
                val track = track(event.hand)
                track.target = null
                track.lastSampleAt = event.atMillis
                val wasTrackingHand = (state as? PointingState.Tracking)?.hand == event.hand
                recompute(event.atMillis, lostAt = if (wasTrackingHand) event.atMillis else null)
            }

            is PointingEvent.InputLost -> {
                right.target = null
                left.target = null
                reason = IdleReason.INPUT_UNAVAILABLE
                recompute(event.atMillis, lostAt = event.atMillis)
            }
        }
        return outcome()
    }

    /** 时间推进：只做过期与丢样本判定，不延长已开始的保持窗口。 */
    fun tick(nowMillis: Long): PointingOutcome {
        when (val current = state) {
            is PointingState.Tracking -> {
                val track = track(current.hand)
                val stale = nowMillis - track.lastSampleAt > config.sampleTimeoutMillis
                if (stale) {
                    val other = current.hand.other()
                    if (isUsable(track(other), nowMillis)) {
                        recompute(nowMillis)
                    } else {
                        val lostAt = track.lastSampleAt + config.sampleTimeoutMillis
                        state = PointingState.Held(
                            target = current.target,
                            releasedAtMillis = lostAt,
                            holdUntilMillis = lostAt + config.holdMillis,
                        )
                        reason = IdleReason.INPUT_UNAVAILABLE
                        otherHandTarget = track(other).target?.takeIf { it.id != current.target.id }
                        otherHand = if (otherHandTarget != null) other else null
                        conflict = false
                    }
                }
            }

            is PointingState.Held -> {
                if (nowMillis >= current.holdUntilMillis) {
                    state = PointingState.Idle
                    reason = IdleReason.HOLD_EXPIRED
                    conflict = false
                    otherHandTarget = null
                    otherHand = null
                }
            }

            PointingState.Idle -> Unit
        }
        return outcome()
    }

    private fun recompute(nowMillis: Long, lostAt: Long? = null) {
        val previous = state
        val rightUsable = isUsable(right, nowMillis)
        val leftUsable = isUsable(left, nowMillis)
        val active = when {
            rightUsable -> Hand.RIGHT
            leftUsable -> Hand.LEFT
            else -> null
        }

        // 只有两只手都在有效样本宽限内、且目标是不同对象，才算「双手冲突」；
        // 闲置超过 500ms 的旧目标不能把冲突状态一直挂住。
        conflict = rightUsable && leftUsable &&
            right.target?.id != left.target?.id
        if (conflict) {
            otherHand = if (active == Hand.RIGHT) Hand.LEFT else Hand.RIGHT
            otherHandTarget = track(otherHand!!).target
        } else {
            otherHand = null
            otherHandTarget = null
        }

        if (active != null) {
            val target = track(active).target ?: return
            state = when {
                previous is PointingState.Tracking && previous.target.id == target.id ->
                    previous.copy(hand = active, target = target)
                else -> PointingState.Tracking(active, target, nowMillis)
            }
            return
        }

        state = when (previous) {
            is PointingState.Tracking -> PointingState.Held(
                target = previous.target,
                releasedAtMillis = lostAt ?: nowMillis,
                holdUntilMillis = (lostAt ?: nowMillis) + config.holdMillis,
            )
            is PointingState.Held -> previous
            PointingState.Idle -> PointingState.Idle
        }
    }

    private fun isUsable(track: HandTrack, nowMillis: Long): Boolean {
        val target = track.target ?: return false
        if (target.altDeg < 0.0) return false
        if (track.lastSampleAt == Long.MIN_VALUE) return false
        return nowMillis - track.lastSampleAt <= config.sampleTimeoutMillis
    }

    private fun track(hand: Hand): HandTrack = if (hand == Hand.RIGHT) right else left

    private fun PointingSelection.reason(): IdleReason = when (this) {
        is PointingSelection.Selected -> IdleReason.NONE
        is PointingSelection.Ambiguous -> IdleReason.AMBIGUOUS
        PointingSelection.BelowHorizon -> IdleReason.BELOW_HORIZON
        PointingSelection.NoTarget -> IdleReason.NO_TARGET
        PointingSelection.Invalid -> IdleReason.INPUT_UNAVAILABLE
    }
}

/**
 * 把「手部方位/高度 + 当前目标表」拼成状态机事件。
 *
 * 单测与真机走同一条路径：真机由手部回调调用 [aim]/[release]/[tick]，
 * 单测直接注入，不需要 PICO 运行时或 sleep。
 */
class PointingController(private val config: PointingConfig = PointingConfig()) {
    private val session = PointingSession(config)

    val outcome: PointingOutcome get() = session.outcome()

    fun aim(
        hand: Hand,
        azDeg: Double,
        altDeg: Double,
        targets: List<PointingTarget>,
        atMillis: Long = System.currentTimeMillis(),
    ): PointingOutcome = session.onEvent(
        PointingEvent.Aim(
            hand = hand,
            selection = PointingSelector.select(azDeg, altDeg, targets, config),
            atMillis = atMillis,
        )
    )

    fun release(hand: Hand, atMillis: Long = System.currentTimeMillis()): PointingOutcome =
        session.onEvent(PointingEvent.Release(hand, atMillis))

    fun inputLost(atMillis: Long = System.currentTimeMillis()): PointingOutcome =
        session.onEvent(PointingEvent.InputLost(atMillis))

    fun tick(nowMillis: Long = System.currentTimeMillis()): PointingOutcome =
        session.tick(nowMillis)
}
