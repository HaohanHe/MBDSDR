package com.mbdsdr.spatial.anchor

import com.pico.spatial.core.math.Quat
import com.pico.spatial.core.math.Vector3
import com.pico.spatial.sense.base.AnchorUpdateSubscriber
import com.pico.spatial.sense.world.WorldAnchor
import com.pico.spatial.sense.world.WorldTrackingManager
import com.pico.spatial.sense.world.WorldTrackingResult
import java.util.UUID
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.withTimeout

data class StagePose(val position: Vector3, val rotation: Quat) {
    init {
        require(listOf(position.x, position.y, position.z, rotation.x, rotation.y, rotation.z, rotation.w).all { it.isFinite() }) {
            "锚点位姿必须是有限数值"
        }
    }
}

/** 只存服务端签发的 UUID；不把 ECS 相机锚点伪装成持久锚点。 */
interface AnchorUuidStore {
    fun load(): String?
    fun save(uuid: UUID)
    fun clear()
}

class PrefsAnchorUuidStore(private val prefs: android.content.SharedPreferences) : AnchorUuidStore {
    override fun load(): String? = prefs.getString("observation_station_uuid", null)
    override fun save(uuid: UUID) {
        check(prefs.edit().putString("observation_station_uuid", uuid.toString()).commit()) { "锚点 UUID 落盘失败" }
    }
    override fun clear() {
        prefs.edit().remove("observation_station_uuid").commit()
    }
}

data class WorldAnchorRecord(
    val uuid: UUID,
    val stagePose: StagePose?,
    val persistenceWarning: String? = null,
)
data class WorldAnchorUpdate(val uuid: UUID, val stagePose: StagePose?, val rawState: String?)

/** SDK 边界可在 JVM 测试中替换；生产实现见 [PicoWorldAnchorBridge]。 */
interface WorldAnchorBridge {
    suspend fun create(position: Vector3, rotation: Quat): Result<UUID>
    suspend fun load(uuid: UUID): Result<Unit>
    suspend fun remove(uuid: UUID): Result<Unit>
    fun subscribe(listener: (WorldAnchorUpdate) -> Unit): AutoCloseable
}

class AnchorSdkException(message: String, cause: Throwable? = null) : Exception(message, cause)

/**
 * 持久 WorldAnchor 生命周期。UUID 只在 SDK 明确回成功后落盘。
 * load/subscribe 失败不会退回 create，也不会把普通 Entity 当作恢复成功。
 */
class WorldAnchorManager(
    private val store: AnchorUuidStore,
    private val bridge: WorldAnchorBridge,
) {
    private val handles = mutableMapOf<UUID, Unit>()
    private val subscriptions = mutableMapOf<UUID, AutoCloseable>()
    private class UuidListener(val uuid: UUID, val block: (WorldAnchorUpdate) -> Unit)
    private val listeners = CopyOnWriteArrayList<UuidListener>()
    private val subscriptionLock = Any()
    @Volatile var latest: WorldAnchorRecord? = null
        private set

    suspend fun create(position: Vector3, rotation: Quat): Result<WorldAnchorRecord> {
        val pose = StagePose(position, rotation)
        return try {
            withTimeout(SDK_TIMEOUT_MS) {
                val uuid = bridge.create(position, rotation).getOrThrow()
                handles[uuid] = Unit
                val warning = try {
                    store.save(uuid)
                    null
                } catch (e: Exception) {
                    "UUID 持久化失败（${e.message}）；仅当前进程保留，重启后需人工恢复，勿重复创建"
                }
                WorldAnchorRecord(uuid, pose, warning).also { latest = it }
            }.let { Result.success(it) }
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) { Result.failure(e) }
    }

    suspend fun load(uuid: UUID? = null): Result<WorldAnchorRecord> {
        return try {
            val requested = uuid ?: storedUuid()
            if (handles[requested] != null) {
                return Result.success(WorldAnchorRecord(requested, latest?.stagePose))
            }
            withTimeout(SDK_TIMEOUT_MS) {
                bridge.load(requested).getOrThrow()
                handles[requested] = Unit
                WorldAnchorRecord(requested, null).also { latest = it }
            }.let { Result.success(it) }
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) { Result.failure(e) }
    }

    fun readStoredUuid(): Result<UUID?> = runCatching {
        store.load()?.let {
            try { UUID.fromString(it) } catch (_: IllegalArgumentException) {
                throw AnchorSdkException("已保存的锚点 UUID 非法；为保留恢复线索，未自动创建或覆盖")
            }
        }
    }

    fun storedUuid(): UUID = readStoredUuid().getOrThrow()
        ?: throw AnchorSdkException("没有已保存的锚点 UUID")

    suspend fun subscribe(uuid: UUID, listener: (WorldAnchorUpdate) -> Unit): Result<AutoCloseable> {
        val registration = UuidListener(uuid, listener)
        listeners.add(registration)
        return try {
            if (handles[uuid] == null) load(uuid).getOrThrow()
            synchronized(subscriptionLock) {
                if (subscriptions[uuid] == null) {
                    subscriptions[uuid] = bridge.subscribe { update ->
                        listeners.filter { it.uuid == update.uuid }.forEach { it.block(update) }
                    }
                }
            }
            Result.success(AutoCloseable { closeSubscription(uuid, registration) })
        } catch (e: CancellationException) {
            listeners.remove(registration)
            throw e
        } catch (e: Exception) {
            listeners.remove(registration)
            Result.failure(e)
        }
    }

    private fun closeSubscription(uuid: UUID, registration: UuidListener) {
        if (!listeners.remove(registration)) return
        val sdkSubscription = synchronized(subscriptionLock) {
            if (listeners.any { it.uuid == uuid }) null else subscriptions.remove(uuid)
        }
        sdkSubscription?.close()
    }

    private fun closeAllSubscriptions(uuid: UUID) {
        listeners.removeAll { it.uuid == uuid }
        val sdkSubscription = synchronized(subscriptionLock) { subscriptions.remove(uuid) }
        sdkSubscription?.close()
    }

    suspend fun remove(uuid: UUID): Result<Unit> = try {
        withTimeout(SDK_TIMEOUT_MS) { bridge.remove(uuid).getOrThrow() }
        closeAllSubscriptions(uuid)
        handles.remove(uuid)
        if (store.load() == uuid.toString()) store.clear()
        if (latest?.uuid == uuid) latest = null
        Result.success(Unit)
    } catch (e: CancellationException) { throw e }
    catch (e: Exception) { Result.failure(e) }

    fun dispose() {
        val sdkSubscriptions = synchronized(subscriptionLock) {
            val values = subscriptions.values.toList()
            subscriptions.clear()
            values
        }
        listeners.clear()
        handles.clear()
        latest = null
        sdkSubscriptions.forEach { runCatching { it.close() } }
    }

    companion object { private const val SDK_TIMEOUT_MS = 15_000L }
}

/** SDK 6.2.8 的真实签名已由 AAR 字节码核实；错误码与消息原样上抛。 */
object PicoWorldAnchorBridge : WorldAnchorBridge {
    override suspend fun create(position: Vector3, rotation: Quat): Result<UUID> = sdkResult(
        WorldTrackingManager.createAnchor(position, rotation.toEulerAngles(), "MBDSDR observation station")
    ) { it.anchorUUID }

    override suspend fun load(uuid: UUID): Result<Unit> = sdkResult(
        WorldTrackingManager.loadAnchor(arrayOf(uuid))
    ) { anchors ->
        if (anchors.size != 1 || anchors[0].anchorUUID != uuid) {
            throw AnchorSdkException("loadAnchor 未返回唯一请求的 UUID")
        }
        Unit
    }

    override suspend fun remove(uuid: UUID): Result<Unit> = sdkResult(
        WorldTrackingManager.removeAnchor(uuid)
    ) { Unit }

    override fun subscribe(listener: (WorldAnchorUpdate) -> Unit): AutoCloseable {
        val cancellable = WorldTrackingManager.subscribeAnchorUpdate(
            AnchorUpdateSubscriber<WorldAnchor> { update ->
                val anchor = update.anchor
                val transform = anchor.transform
                val pose = transform?.let { StagePose(it.position, it.quaternion) }
                listener(WorldAnchorUpdate(anchor.anchorUUID, pose, update.event?.name))
            }
        )
        return AutoCloseable { cancellable.cancel() }
    }
}

private fun <T, R> sdkResult(result: WorldTrackingResult<T>, onSuccess: (T) -> R): Result<R> =
    when (result) {
        is WorldTrackingResult.Success -> runCatching {
            val data = result.data ?: throw AnchorSdkException("WorldTrackingResult.Success 缺少数据")
            onSuccess(data)
        }
        is WorldTrackingResult.Error -> Result.failure(
            AnchorSdkException("WorldTracking ${result.errorCode}: ${result.errorMessage}")
        )
        else -> Result.failure(AnchorSdkException("未知 WorldTrackingResult：${result.javaClass.name}"))
    }
