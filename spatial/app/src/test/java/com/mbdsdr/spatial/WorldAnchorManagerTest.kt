package com.mbdsdr.spatial

import com.mbdsdr.spatial.anchor.*
import com.pico.spatial.core.math.Quat
import com.pico.spatial.core.math.Vector3
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test
import java.util.UUID

class WorldAnchorManagerTest {
    private class Store : AnchorUuidStore {
        var value: String? = null
        override fun load() = value
        override fun save(uuid: UUID) { value = uuid.toString() }
        override fun clear() { value = null }
    }
    class Handle(private val id: UUID) { fun getUuid() = id }
    private class FakeBridge : WorldAnchorBridge {
        val id = UUID.randomUUID()
        var fail = false
        var removed = false
        var closed = false
        var listener: ((WorldAnchorUpdate) -> Unit)? = null
        override fun create(position: Vector3, rotation: Quat, callback: (Result<Any>) -> Unit) {
            if (fail) callback(Result.failure(AnchorSdkException("denied"))) else callback(Result.success(Handle(id)))
        }
        override fun load(uuid: UUID, callback: (Result<Any>) -> Unit) {
            if (fail || uuid != id) callback(Result.failure(AnchorSdkException("not found")))
            else callback(Result.success(Handle(id)))
        }
        override fun remove(handle: Any): Result<Unit> { removed = true; return Result.success(Unit) }
        override fun subscribe(handle: Any, listener: (WorldAnchorUpdate) -> Unit): AutoCloseable {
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
}
