package com.mbdsdr.spatial.tracking

import android.os.SystemClock
import com.mbdsdr.spatial.anchor.StagePose
import com.pico.spatial.tracking.DataProvider
import com.pico.spatial.tracking.controller.ControllerPose
import com.pico.spatial.tracking.controller.ControllerTrackingData
import com.pico.spatial.tracking.controller.ControllerTrackingProvider
import com.pico.spatial.tracking.hmd.HMDTrackingData
import com.pico.spatial.tracking.hmd.HMDTrackingProvider

data class TrackingDeviceStatus(
    val support: String,
    val lifecycle: String,
    val receivedElapsedMs: Long? = null,
)

data class TrackingHubSnapshot(
    val hmd: StagePose? = null,
    val left: StagePose? = null,
    val right: StagePose? = null,
    val hmdStatus: TrackingDeviceStatus,
    val controllerStatus: TrackingDeviceStatus,
    val receivedElapsedMs: Long? = null,
) {
    val hasFreshPose: Boolean
        get() {
            val received = receivedElapsedMs ?: return false
            val age = SystemClock.elapsedRealtime() - received
            return age in 0..TrackingHub.FRESH_MS
        }
}

/** 每帧到达时记录的单调时钟，不用可回拨墙钟判断新鲜度。 */
data class TrackedStagePose(val pose: StagePose, val receivedElapsedMs: Long)

/** provider 的 Stage 位姿经调用方提供的 ECS convert* 转换；转换失败即无位姿。 */
class TrackingHub(
    hmdSource: () -> TrackingSource = { HmdTrackingSource() },
    controllerSource: () -> TrackingSource = { ControllerTrackingSource() },
    private val toEcs: (StagePose) -> StagePose?,
    private val onChange: () -> Unit = {},
) {
    private val hmd = hmdSource()
    private val controllers = controllerSource()
    private val lock = Any()
    private var hmdPose: TrackedStagePose? = null
    private var leftPose: TrackedStagePose? = null
    private var rightPose: TrackedStagePose? = null
    private var hmdStatus = statusOf(hmd)
    private var controllerStatus = statusOf(controllers)
    private var hmdListener: ((StagePose) -> Unit)? = null
    private var controllerListener: ((StagePose?, StagePose?) -> Unit)? = null

    @Volatile
    var started = false
        private set

    fun start() {
        synchronized(lock) {
            if (started) return
            val hmdCallback: (StagePose) -> Unit = { pose -> updateHmd(pose) }
            hmdListener = hmdCallback
            hmd.addListener(hmdCallback)
            val callback: (StagePose?, StagePose?) -> Unit = { left, right ->
                synchronized(lock) {
                    leftPose = left?.let { converted(it) }
                    rightPose = right?.let { converted(it) }
                }
                notifyChanged()
            }
            controllerListener = callback
            controllers.addPairListener(callback)
            hmdStatus = startOne(hmd, hmdStatus)
            controllerStatus = startOne(controllers, controllerStatus)
            started = true
            notifyChanged()
        }
    }

    private fun updateHmd(pose: StagePose) {
        synchronized(lock) { hmdPose = converted(pose) }
        notifyChanged()
    }

    private fun converted(pose: StagePose): TrackedStagePose? = try {
        toEcs(pose)?.let { TrackedStagePose(it, SystemClock.elapsedRealtime()) }
    } catch (_: Exception) { null }

    private fun startOne(source: TrackingSource, previous: TrackingDeviceStatus): TrackingDeviceStatus {
        if (!source.supported) return previous.copy(lifecycle = "NOT_SUPPORTED")
        return try {
            when (val result = source.start()) {
                DataProvider.StartResult.SUCCESS -> previous.copy(lifecycle = "RUNNING")
                DataProvider.StartResult.PENDING -> previous.copy(lifecycle = "PENDING")
                else -> previous.copy(lifecycle = "START_REJECTED")
            }
        } catch (e: Exception) { previous.copy(lifecycle = "START_FAILED: ${e.message}") }
    }

    fun snapshot(): TrackingHubSnapshot = synchronized(lock) {
        fun status(device: TrackingDeviceStatus) = if (!started) device.copy(lifecycle = "STOPPED") else device
        TrackingHubSnapshot(
            hmdPose?.pose, leftPose?.pose, rightPose?.pose, status(hmdStatus), status(controllerStatus),
            listOfNotNull(hmdPose, leftPose, rightPose).maxOfOrNull { it.receivedElapsedMs },
        )
    }

    fun stop() {
        synchronized(lock) {
            if (!started) return
            started = false
            hmdListener?.let { runCatching { hmd.removeListener(it) } }
            controllerListener?.let { runCatching { controllers.removePairListener(it) } }
            hmdListener = null; controllerListener = null
            runCatching { hmd.stop() }
            runCatching { controllers.stop() }
            hmdPose = null; leftPose = null; rightPose = null
            hmdStatus = hmdStatus.copy(lifecycle = "STOPPED", receivedElapsedMs = null)
            controllerStatus = controllerStatus.copy(lifecycle = "STOPPED", receivedElapsedMs = null)
        }
        notifyChanged()
    }

    private fun notifyChanged() = onChange()

    companion object {
        const val FRESH_MS = 1_000L
        private fun statusOf(source: TrackingSource) = TrackingDeviceStatus(
            source.supportState?.name ?: "UNKNOWN", "STOPPED")
        private val TrackingSource.supported: Boolean
            get() = supportState == DataProvider.SupportState.SUPPORTED
    }
}

/** 小型测试接缝：生产 provider 只是适配器，不会改变数据语义。 */
interface TrackingSource {
    val supportState: DataProvider.SupportState?
    fun start(): DataProvider.StartResult
    fun stop()
    fun addListener(listener: (StagePose) -> Unit)
    fun removeListener(listener: (StagePose) -> Unit)
    fun addPairListener(listener: (StagePose?, StagePose?) -> Unit) {
        addListener { listener(it, null) }
    }
    fun removePairListener(listener: (StagePose?, StagePose?) -> Unit) = Unit
}

class HmdTrackingSource(
    private val provider: DataProvider<HMDTrackingData> = HMDTrackingProvider(),
) : TrackingSource {
    private data class HmdRegistration(val local: (StagePose) -> Unit, val sdk: DataProvider.DataListener<HMDTrackingData>)
    private val registrations = mutableListOf<HmdRegistration>()
    override val supportState: DataProvider.SupportState? get() = provider.supportState
    override fun start() = provider.start()
    override fun stop() = provider.stop()
    override fun addListener(listener: (StagePose) -> Unit) {
        val sdkListener = DataProvider.DataListener<HMDTrackingData> { data ->
            val pose = data.hmdPose
            val stagePose = StagePose(pose.position, pose.rotation)
            synchronized(registrations) { registrations.map { it.local } }.forEach { it(stagePose) }
        }
        synchronized(registrations) { registrations.add(HmdRegistration(listener, sdkListener)) }
        provider.addListener(sdkListener)
    }
    override fun removeListener(listener: (StagePose) -> Unit) {
        val registration = synchronized(registrations) {
            val index = registrations.indexOfLast { it.local === listener }
            if (index >= 0) registrations.removeAt(index) else null
        } ?: return
        provider.removeListener(registration.sdk)
    }
}

class ControllerTrackingSource(
    private val provider: DataProvider<ControllerTrackingData> = ControllerTrackingProvider(),
) : TrackingSource {
    override val supportState: DataProvider.SupportState? get() = provider.supportState
    override fun start() = provider.start()
    override fun stop() = provider.stop()
    private val singleListeners = mutableListOf<Pair<(StagePose) -> Unit, (StagePose?, StagePose?) -> Unit>>()
    override fun addListener(listener: (StagePose) -> Unit) {
        val pair: (StagePose?, StagePose?) -> Unit = { left, _ -> if (left != null) listener(left) }
        synchronized(singleListeners) { singleListeners.add(listener to pair) }
        addPairListener(pair)
    }
    private data class ControllerRegistration(
        val local: (StagePose?, StagePose?) -> Unit,
        val sdk: DataProvider.DataListener<ControllerTrackingData>,
    )
    private val registrations = mutableListOf<ControllerRegistration>()
    override fun addPairListener(listener: (StagePose?, StagePose?) -> Unit) {
        val sdkListener = DataProvider.DataListener<ControllerTrackingData> { data ->
            val left = data.left?.stagePose()
            val right = data.right?.stagePose()
            synchronized(registrations) { registrations.map { it.local } }.forEach { it(left, right) }
        }
        synchronized(registrations) { registrations.add(ControllerRegistration(listener, sdkListener)) }
        provider.addListener(sdkListener)
    }
    override fun removeListener(listener: (StagePose) -> Unit) {
        val pair = synchronized(singleListeners) {
            val index = singleListeners.indexOfLast { it.first === listener }
            if (index >= 0) singleListeners.removeAt(index).second else null
        }
        if (pair != null) removePairListener(pair)
    }
    override fun removePairListener(listener: (StagePose?, StagePose?) -> Unit) {
        val registration = synchronized(registrations) {
            val index = registrations.indexOfLast { it.local === listener }
            if (index >= 0) registrations.removeAt(index) else null
        } ?: return
        provider.removeListener(registration.sdk)
    }
    private fun ControllerPose.stagePose() =
        StagePose(position, rotation)
}
