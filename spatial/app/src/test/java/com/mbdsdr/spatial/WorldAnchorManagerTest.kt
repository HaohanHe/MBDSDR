package com.mbdsdr.spatial

import com.mbdsdr.spatial.anchor.*
import com.pico.spatial.core.math.Quat
import com.pico.spatial.core.math.Vector3
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test
import java.util.UUID

class WorldAnchorManagerTest {
    private class Store(initial: String? = null) : AnchorUuidStore {
        var value: String? = initial
        override fun load() = value
        override fun save(uuid: UUID) { value = uuid.toString() }
        override fun clear() { value = null }
    }
    private class FakeBridge : WorldAnchorBridge {
        val id = UUID.randomUUID()
        var fail = false
        var removed = false
        var removeResult: Result<Unit> = Result.success(Unit)
        var closed = false
        var listener: ((WorldAnchorUpdate) -> Unit)? = null
        override suspend fun create(position: Vector3, rotation: Quat): Result<UUID> =
            if (fail) Result.failure(AnchorSdkException("denied")) else Result.success(id)
        override suspend fun load(uuid: UUID): Result<Unit> =
            if (fail || uuid != id) Result.failure(AnchorSdkException("not found")) else Result.success(Unit)
        override suspend fun remove(uuid: UUID): Result<Unit> { removed = true; return removeResult }
        override fun subscribe(listener: (WorldAnchorUpdate) -> Unit): AutoCloseable {
            this.listener = listener
            return AutoCloseable { closed = true }
        }
    }

    @Test fun createPersistsOnlyAfterSdkSuccess() = runBlocking {
        val store = Store(); val bridge = FakeBridge()
        val manager = WorldAnchorManager(store, bridge)
        assertNull(store.value)
        val result = manager.create(Vector3(1f, 2f, 3f), Quat(0f, 0f, 0f, 1f))
        assertTrue(result.isSuccess)
        assertEquals(bridge.id.toString(), store.value)
        bridge.fail = true
        assertTrue(WorldAnchorManager(Store(), bridge).create(Vector3(0f, 0f, 0f), Quat(0f, 0f, 0f, 1f)).isFailure)
    }

    @Test fun malformedStoredUuidIsNotTreatedAsMissing() = runBlocking {
        val manager = WorldAnchorManager(Store().apply { value = "not-a-uuid" }, FakeBridge())
        assertTrue(manager.load().isFailure)
        val empty = WorldAnchorManager(Store(), FakeBridge())
        assertTrue(empty.load().isFailure)
    }

    @Test fun failedLoadNeverCreatesFallback() = runBlocking {
        val bridge = FakeBridge().apply { fail = true }
        val manager = WorldAnchorManager(Store().apply { value = UUID.randomUUID().toString() }, bridge)
        assertTrue(manager.load(bridge.id).isFailure)
        assertNull(manager.latest)
    }

    @Test fun subscribeRemoveClosesAndClearsPersistedUuid() = runBlocking {
        val store = Store(); val bridge = FakeBridge()
        val manager = WorldAnchorManager(store, bridge)
        val anchor = manager.create(Vector3(0f, 0f, 0f), Quat(0f, 0f, 0f, 1f)).getOrThrow()
        var update: WorldAnchorUpdate? = null
        manager.subscribe(anchor.uuid) { update = it }.getOrThrow()
        bridge.listener?.invoke(WorldAnchorUpdate(anchor.uuid, null, "locating"))
        assertNull(update?.stagePose)
        manager.remove(anchor.uuid).getOrThrow()
        assertTrue(bridge.closed)
        assertTrue(bridge.removed)
        assertNull(store.value)
    }

    @Test fun closingSubscriptionStopsManagerCallbacks() = runBlocking {
        val bridge = FakeBridge()
        val manager = WorldAnchorManager(Store(), bridge)
        val anchor = manager.create(Vector3(0f, 0f, 0f), Quat(0f, 0f, 0f, 1f)).getOrThrow()
        var calls = 0
        val subscription = manager.subscribe(anchor.uuid) { calls++ }.getOrThrow()
        val update = WorldAnchorUpdate(anchor.uuid, null, "UPDATED")
        bridge.listener?.invoke(update)
        assertEquals(1, calls)

        subscription.close()
        bridge.listener?.invoke(update)
        assertEquals(1, calls)
    }

    @Test fun storedUuidCanBeRemovedWithoutPriorSuccessfulLoad() = runBlocking {
        val uuid = UUID.randomUUID()
        val store = Store(uuid.toString())
        val bridge = FakeBridge()
        val manager = WorldAnchorManager(store, bridge)

        manager.remove(uuid).getOrThrow()

        assertTrue(bridge.removed)
        assertNull(store.value)
    }

    @Test fun failedRemoveKeepsHandleSubscriptionAndStoredUuidForRetry() = runBlocking {
        val store = Store(); val bridge = FakeBridge()
        val manager = WorldAnchorManager(store, bridge)
        val anchor = manager.create(Vector3(0f, 0f, 0f), Quat(0f, 0f, 0f, 1f)).getOrThrow()
        val subscription = manager.subscribe(anchor.uuid) {}.getOrThrow()
        bridge.removeResult = Result.failure(AnchorSdkException("remove denied"))

        assertTrue(manager.remove(anchor.uuid).isFailure)
        assertSame(subscription, manager.subscribe(anchor.uuid) {}.getOrThrow())
        assertEquals(anchor.uuid.toString(), store.value)
        assertEquals(anchor.uuid, manager.latest?.uuid)
        assertFalse(bridge.closed)

        bridge.removeResult = Result.success(Unit)
        manager.remove(anchor.uuid).getOrThrow()
        assertTrue(bridge.closed)
        assertNull(store.value)
    }
}
