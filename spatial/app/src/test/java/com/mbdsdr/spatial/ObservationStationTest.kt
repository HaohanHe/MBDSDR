package com.mbdsdr.spatial

import com.mbdsdr.spatial.anchor.AnchorUuidStore
import com.mbdsdr.spatial.anchor.ObservationStation
import com.mbdsdr.spatial.anchor.WorldAnchorBridge
import com.mbdsdr.spatial.anchor.WorldAnchorManager
import com.mbdsdr.spatial.anchor.WorldAnchorUpdate
import com.mbdsdr.spatial.tracking.TrackingDeviceStatus
import com.mbdsdr.spatial.tracking.TrackingHubSnapshot
import com.pico.spatial.core.math.Quat
import com.pico.spatial.core.math.Vector3
import java.util.UUID
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ObservationStationTest {
    private class Store(var value: String? = null) : AnchorUuidStore {
        var saves = 0
        var failSave = false
        override fun load() = value
        override fun save(uuid: UUID) {
            saves++
            if (failSave) throw IllegalStateException("disk full")
            value = uuid.toString()
        }
        override fun clear() { value = null }
    }

    private class Bridge : WorldAnchorBridge {
        var creates = 0
        override suspend fun create(position: Vector3, rotation: Quat): Result<UUID> {
            creates++
            return Result.success(UUID.randomUUID())
        }
        override suspend fun load(uuid: UUID) = Result.success(Unit)
        override suspend fun remove(uuid: UUID) = Result.success(Unit)
        override fun subscribe(listener: (WorldAnchorUpdate) -> Unit) = AutoCloseable {}
    }

    private val hmdPose = com.mbdsdr.spatial.anchor.StagePose(
        Vector3(0f, 0f, 0f), Quat(0f, 0f, 0f, 1f),
    )

    private val noPose = TrackingHubSnapshot(
        hmdStatus = TrackingDeviceStatus("unsupported", "stopped"),
        controllerStatus = TrackingDeviceStatus("unsupported", "stopped"),
    )

    @Test fun uuidSurvivesPersistenceFailureWithinProcessWithoutRecreating() = runBlocking {
        val store = Store().apply { failSave = true }
        val bridge = Bridge()
        val manager = WorldAnchorManager(store, bridge)
        val messages = mutableListOf<String>()
        val station = ObservationStation(manager, toWorld = { it }, onStatus = { messages += it }, onPose = {})
        station.request()
        val withHmd = noPose.copy(hmd = hmdPose)

        station.ensure(withHmd)
        station.ensure(withHmd)

        assertEquals(1, bridge.creates)
        assertEquals(1, store.saves)
        assertTrue(manager.latest != null)
        assertTrue(messages.any { it.contains("持久化失败") })
    }

    @Test fun malformedStoredUuidStopsBeforeCreatingOrOverwriting() = runBlocking {
        val store = Store("not-a-uuid")
        val bridge = Bridge()
        val messages = mutableListOf<String>()
        val station = ObservationStation(
            WorldAnchorManager(store, bridge), toWorld = { it },
            onStatus = { messages += it }, onPose = {},
        )
        station.request()

        station.ensure(noPose)

        assertEquals(0, bridge.creates)
        assertEquals(0, store.saves)
        assertEquals("not-a-uuid", store.value)
        assertTrue(messages.last().contains("UUID 非法"))
    }
}
