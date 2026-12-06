package com.mbdsdr.spatial

import com.mbdsdr.spatial.anchor.StagePose
import com.mbdsdr.spatial.tracking.ControllerTrackingSource
import com.mbdsdr.spatial.tracking.HmdTrackingSource
import com.mbdsdr.spatial.tracking.TrackingHub
import com.mbdsdr.spatial.tracking.TrackingSource
import com.pico.spatial.core.math.Quat
import com.pico.spatial.core.math.Vector3
import com.pico.spatial.tracking.DataProvider
import com.pico.spatial.tracking.controller.ControllerTrackingData
import com.pico.spatial.tracking.hmd.HMDTrackingData
import com.pico.spatial.tracking.hmd.HMDTrackingProvider
import org.junit.Assert.*
import org.junit.Test

class TrackingHubTest {
    private class Source : TrackingSource {
        override val supportState = DataProvider.SupportState.SUPPORTED
        var starts = 0
        var stops = 0
        var listener: ((StagePose) -> Unit)? = null
        override fun start(): DataProvider.StartResult { starts++; return DataProvider.StartResult.PENDING }
        override fun stop() { stops++ }
        override fun addListener(listener: (StagePose) -> Unit) { this.listener = listener }
        override fun removeListener(listener: (StagePose) -> Unit) { this.listener = null }
    }

    @Test fun startIsIdempotentAndStopClearsPose() {
        val source = Source()
        val hub = TrackingHub({ source }, { Source() }, { it })
        hub.start(); hub.start()
        assertEquals(1, source.starts)
        assertEquals("PENDING", hub.snapshot().hmdStatus.lifecycle)
        source.listener?.invoke(StagePose(Vector3(1f, 2f, 3f), Quat(0f, 0f, 0f, 1f)))
        assertNotNull(hub.snapshot().hmd)
        hub.stop(); hub.stop()
        assertEquals(1, source.stops)
        assertNull(hub.snapshot().hmd)
        assertEquals("STOPPED", hub.snapshot().hmdStatus.lifecycle)
    }

    @Test fun conversionFailureDoesNotReuseOldPose() {
        val source = Source()
        var allow = true
        val hub = TrackingHub({ source }, { Source() }, { if (allow) it else null })
        hub.start()
        val pose = StagePose(Vector3(1f, 2f, 3f), Quat(0f, 0f, 0f, 1f))
        source.listener?.invoke(pose)
        assertNotNull(hub.snapshot().hmd)
        allow = false
        source.listener?.invoke(pose)
        assertNull(hub.snapshot().hmd)
    }

    @Test fun hmdAdapterUnregistersSameSdkListenerOnStop() {
        val provider = RecordingHmdProvider()
        val source = HmdTrackingSource(provider)
        repeat(3) {
            val local: (StagePose) -> Unit = {}
            source.addListener(local)
            assertEquals(1, provider.listeners.size)
            source.removeListener(local)
            assertTrue(provider.listeners.isEmpty())
        }
    }

    @Test fun repeatedSameCallbackRegistrationsEachHaveRemovableSdkListener() {
        val provider = RecordingHmdProvider()
        val source = HmdTrackingSource(provider)
        val local: (StagePose) -> Unit = {}
        source.addListener(local)
        source.addListener(local)
        assertEquals(2, provider.listeners.size)

        source.removeListener(local)
        assertEquals(1, provider.listeners.size)
        source.removeListener(local)
        assertTrue(provider.listeners.isEmpty())
    }

    @Test fun controllerAdapterUnregistersPairListenerBySameIdentity() {
        val provider = RecordingControllerProvider()
        val source = ControllerTrackingSource(provider)
        repeat(3) {
            val local: (StagePose?, StagePose?) -> Unit = { _, _ -> }
            source.addPairListener(local)
            assertEquals(1, provider.listeners.size)
            source.removePairListener(local)
            assertTrue(provider.listeners.isEmpty())
        }
    }

    private class RecordingHmdProvider : DataProvider<HMDTrackingData> {
        val listeners = mutableListOf<DataProvider.DataListener<HMDTrackingData>>()
        override val state = DataProvider.State.CREATED
        override val supportState = DataProvider.SupportState.SUPPORTED
        override val latestData: HMDTrackingData
            get() = throw UnsupportedOperationException("no latest pose in listener test")
        override val dataFlow = kotlinx.coroutines.flow.MutableSharedFlow<HMDTrackingData>()
        override fun start() = DataProvider.StartResult.SUCCESS
        override fun stop() = Unit
        override fun addListener(listener: DataProvider.DataListener<HMDTrackingData>) { listeners += listener }
        override fun removeListener(listener: DataProvider.DataListener<HMDTrackingData>) { listeners -= listener }
    }

    private class RecordingControllerProvider : DataProvider<ControllerTrackingData> {
        val listeners = mutableListOf<DataProvider.DataListener<ControllerTrackingData>>()
        override val state = DataProvider.State.CREATED
        override val supportState = DataProvider.SupportState.SUPPORTED
        override val latestData: ControllerTrackingData
            get() = throw UnsupportedOperationException("no latest pose in listener test")
        override val dataFlow = kotlinx.coroutines.flow.MutableSharedFlow<ControllerTrackingData>()
        override fun start() = DataProvider.StartResult.SUCCESS
        override fun stop() = Unit
        override fun addListener(listener: DataProvider.DataListener<ControllerTrackingData>) { listeners += listener }
        override fun removeListener(listener: DataProvider.DataListener<ControllerTrackingData>) { listeners -= listener }
    }

    @Test fun unsupportedProviderDoesNotStart() {
        val source = Source()
        val hub = TrackingHub({ source }, { Source() }, { it })
        // 用真实支持状态语义校验：非 SUPPORTED 的 provider 保持停止。
        val unsupported = object : TrackingSource by source {
            override val supportState = DataProvider.SupportState.DEVICE_NOT_SUPPORTED
        }
        val stopped = TrackingHub({ unsupported }, { unsupported }, { it })
        stopped.start()
        assertEquals("NOT_SUPPORTED", stopped.snapshot().hmdStatus.lifecycle)
        assertEquals(0, source.starts)
    }
}
