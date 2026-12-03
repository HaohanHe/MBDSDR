package com.mbdsdr.spatial.anchor

import com.pico.spatial.core.math.Quat
import com.pico.spatial.core.math.Vector3
import java.util.UUID
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeout
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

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

data class WorldAnchorRecord(val uuid: UUID, val stagePose: StagePose?)
data class WorldAnchorUpdate(val uuid: UUID, val stagePose: StagePose?, val rawState: String?)

/** SDK 边界可在 JVM 测试中替换；生产实现见下方反射适配器。 */
interface WorldAnchorBridge {
    fun create(position: Vector3, rotation: Quat, callback: (Result<Any>) -> Unit)
    fun load(uuid: UUID, callback: (Result<Any>) -> Unit)
    fun remove(handle: Any): Result<Unit>
    fun subscribe(handle: Any, listener: (WorldAnchorUpdate) -> Unit): AutoCloseable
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
    private val handles = mutableMapOf<UUID, Any>()
    private val subscriptions = mutableMapOf<UUID, AutoCloseable>()
    private val listeners = CopyOnWriteArrayList<(WorldAnchorUpdate) -> Unit>()
    @Volatile var latest: WorldAnchorRecord? = null
        private set

    suspend fun create(position: Vector3, rotation: Quat): Result<WorldAnchorRecord> {
        val pose = StagePose(position, rotation)
        return try {
            withTimeout(SDK_TIMEOUT_MS) {
                val handle = suspendCancellableCoroutine<Any> { continuation ->
                    bridge.create(position, rotation) { result ->
                        result.onSuccess { if (continuation.isActive) continuation.resume(it) }
                            .onFailure { if (continuation.isActive) continuation.resumeWithException(it) }
                    }
                }
                val uuid = uuidOf(handle)
                handles[uuid] = handle
                store.save(uuid)
                WorldAnchorRecord(uuid, pose).also { latest = it }
            }.let { Result.success(it) }
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) { Result.failure(e) }
    }

    suspend fun load(uuid: UUID = storedUuid()): Result<WorldAnchorRecord> {
        if (handles[uuid] != null) return Result.success(WorldAnchorRecord(uuid, latest?.stagePose))
        return try {
            withTimeout(SDK_TIMEOUT_MS) {
                val handle = suspendCancellableCoroutine<Any> { continuation ->
                    bridge.load(uuid) { result ->
                        result.onSuccess { if (continuation.isActive) continuation.resume(it) }
                            .onFailure { if (continuation.isActive) continuation.resumeWithException(it) }
                    }
                }
                if (uuidOf(handle) != uuid) throw AnchorSdkException("loadAnchor 返回了不同 UUID")
                handles[uuid] = handle
                WorldAnchorRecord(uuid, null).also { latest = it }
            }.let { Result.success(it) }
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) { Result.failure(e) }
    }

    fun storedUuid(): UUID = store.load()?.let {
        try { UUID.fromString(it) } catch (_: Exception) {
            throw AnchorSdkException("已保存的锚点 UUID 非法，需要重新创建")
        }
    } ?: throw AnchorSdkException("没有已保存的锚点 UUID")

    suspend fun subscribe(uuid: UUID, listener: (WorldAnchorUpdate) -> Unit): Result<AutoCloseable> {
        listeners.add(listener)
        return runCatching {
            val handle = handles[uuid] ?: load(uuid).getOrThrow().let { handles.getValue(uuid) }
            val existing = subscriptions[uuid]
            if (existing != null) return Result.success(existing)
            val subscription = bridge.subscribe(handle) { update -> listeners.forEach { it(update) } }
            subscriptions[uuid] = subscription
            subscription
        }.onFailure { listeners.remove(listener) }
    }

    fun remove(uuid: UUID): Result<Unit> = runCatching {
        subscriptions.remove(uuid)?.close()
        val handle = handles.remove(uuid) ?: throw AnchorSdkException("锚点尚未加载，不能执行 removeAnchor")
        bridge.remove(handle).getOrThrow()
        if (store.load() == uuid.toString()) store.clear()
        if (latest?.uuid == uuid) latest = null
    }

    fun dispose() {
        subscriptions.values.forEach { runCatching { it.close() } }
        subscriptions.clear()
        handles.clear()
        listeners.clear()
        latest = null
    }

    private fun uuidOf(handle: Any): UUID = sdkUuidOf(handle)
    companion object { private const val SDK_TIMEOUT_MS = 15_000L }
}

/**
 * 离线环境没有 sense AAR 可核对编译签名；仅在 SDK 边界用反射适配 SDK 6.2.8
 * 的同步回执/异步回调两种形态。缺失类、方法或回执都返回诚实错误，绝不用假 UUID。
 */
object PicoWorldAnchorBridge : WorldAnchorBridge {
    private val managerClass: Class<*> by lazy {
        try { Class.forName("com.pico.spatial.sense.world.WorldTrackingManager") }
        catch (e: ClassNotFoundException) {
            throw AnchorSdkException("缺少 Sense WorldTrackingManager（检查 sense:6.2.8 与设备 runtime）", e)
        }
    }
    private val manager: Any? by lazy {
        runCatching { managerClass.getField("INSTANCE").get(null) }.getOrNull()
    }

    override fun create(position: Vector3, rotation: Quat, callback: (Result<Any>) -> Unit) {
        invokeCreateLoad("createAnchor", arrayOf(position, rotation), callback)
    }

    override fun load(uuid: UUID, callback: (Result<Any>) -> Unit) {
        invokeCreateLoad("loadAnchor", arrayOf(uuid, uuid.toString()), callback)
    }

    private fun invokeCreateLoad(name: String, values: Array<Any>, callback: (Result<Any>) -> Unit) {
        val candidates = managerClass.methods.filter { it.name == name }
        if (candidates.isEmpty()) throw AnchorSdkException("Sense 缺少 $name")
        var lastError: Exception? = null
        for (method in candidates) {
            try {
                val args = arrayOfNulls<Any>(method.parameterCount)
                method.parameterTypes.forEachIndexed { index, param ->
                    if (!param.isInterface) {
                        args[index] = values.firstOrNull { param.isInstance(it) }
                    }
                }
                val callbackIndex = args.indexOfFirst { it == null }
                if (callbackIndex < 0) continue
                val callbackType = method.parameterTypes[callbackIndex]
                if (!callbackType.isInterface) continue
                args[callbackIndex] = java.lang.reflect.Proxy.newProxyInstance(callbackType.classLoader, arrayOf(callbackType)) { _, invoked, invokedArgs ->
                    val failure = invokedArgs?.firstOrNull { it is Throwable }
                    if (failure != null) callback(Result.failure(failure as Throwable))
                    else {
                        val value = invokedArgs?.firstOrNull { it != null && it !is Throwable }
                        if (value != null) callback(Result.success(value))
                        else callback(Result.failure(AnchorSdkException("$name 回调没有锚点回执")))
                    }
                    null
                }
                val returned = method.invoke(manager, *args)
                if (returned != null && returned != Unit) {
                    val id = returned.javaClass.methods.firstOrNull { it.name == "isDone" && it.parameterCount == 0 }
                        ?.invoke(returned) == true
                    if (id) callback(Result.success(returned))
                }
                return
            } catch (e: java.lang.reflect.InvocationTargetException) { lastError = e.targetException as? Exception ?: e }
            catch (e: Exception) { lastError = e }
        }
        throw AnchorSdkException("$name 调用签名不兼容：${lastError?.message}", lastError)
    }

    override fun remove(handle: Any): Result<Unit> = runCatching {
        val method = managerClass.methods.firstOrNull {
            it.name == "removeAnchor" && it.parameterTypes.any { p -> p.isInstance(handle) }
        } ?: throw AnchorSdkException("Sense 缺少 removeAnchor(UUID/WorldAnchor)")
        method.invoke(manager, handle)
    }

    override fun subscribe(handle: Any, listener: (WorldAnchorUpdate) -> Unit): AutoCloseable {
        val method = managerClass.methods.firstOrNull {
            it.name == "subscribeAnchorUpdate" && it.parameterTypes.any { p -> p.isInstance(handle) }
        } ?: throw AnchorSdkException("Sense 缺少 subscribeAnchorUpdate")
        val callbackIndex = method.parameterTypes.indexOfFirst { it.isInterface }
        val type = method.parameterTypes[callbackIndex]
        val args = arrayOfNulls<Any>(method.parameterCount)
        method.parameterTypes.forEachIndexed { index, p -> if (p.isInstance(handle)) args[index] = handle }
        val proxy = java.lang.reflect.Proxy.newProxyInstance(type.classLoader, arrayOf(type)) { _, _, invokedArgs ->
            val anchor = invokedArgs?.firstOrNull { it === handle } ?: handle
            val payload = invokedArgs?.firstOrNull { it != null && it !== handle }
            listener(WorldAnchorUpdate(sdkUuidOf(anchor), poseOf(payload), payload?.javaClass?.simpleName))
            null
        }
        args[callbackIndex] = proxy
        val returned = method.invoke(manager, *args)
        return AutoCloseable {
            managerClass.methods.firstOrNull {
                it.name in setOf("unsubscribeAnchorUpdate", "removeAnchorUpdateListener") &&
                    it.parameterTypes.any { p -> p.isInstance(handle) }
            }?.let { unsubscribe ->
                val unsubArgs = arrayOfNulls<Any>(unsubscribe.parameterCount)
                unsubscribe.parameterTypes.forEachIndexed { index, p -> if (p.isInstance(handle)) unsubArgs[index] = handle }
                if (unsubscribe.parameterTypes.any { it == type }) unsubArgs[unsubscribe.parameterTypes.indexOf(type)] = proxy
                unsubscribe.invoke(manager, *unsubArgs)
            }
            if (returned is AutoCloseable) returned.close()
            else returned?.javaClass?.methods?.firstOrNull { it.name == "close" && it.parameterCount == 0 }?.invoke(returned)
        }
    }

}

private fun poseOf(value: Any?): StagePose? {
    if (value == null) return null
        fun field(name: String): Any? = value.javaClass.methods.firstOrNull {
            it.parameterCount == 0 && it.name in setOf(name, "get" + name.replaceFirstChar(Char::uppercase))
        }?.invoke(value)
        val pose = field("pose")?.takeIf { it != value } ?: value
        fun p(name: String): Any? = pose.javaClass.methods.firstOrNull {
            it.parameterCount == 0 && it.name in setOf(name, "get" + name.replaceFirstChar(Char::uppercase))
        }?.invoke(pose)
        val position = p("position") ?: p("translation")
        val rotation = p("rotation") ?: p("orientation")
        if (position == null || rotation == null) return null
        return runCatching {
            StagePose(Vector3(number(position, "x"), number(position, "y"), number(position, "z")),
                Quat(number(rotation, "x"), number(rotation, "y"), number(rotation, "z"), number(rotation, "w")))
        }.getOrNull()
    }

private fun sdkUuidOf(handle: Any): UUID {
    val id = handle.javaClass.methods.firstOrNull {
        it.parameterCount == 0 && it.name in setOf("getUuid", "getId", "getAnchorId", "getUUID", "uuid")
    }?.invoke(handle)
    return when (id) {
        is UUID -> id
        is String -> try { UUID.fromString(id) } catch (_: Exception) { null }
        else -> null
    } ?: throw AnchorSdkException("锚点回执没有可识别的 UUID")
}

private fun number(value: Any, name: String): Float {
    val method = value.javaClass.methods.firstOrNull {
        it.parameterCount == 0 && it.name in setOf(name, "get" + name)
    } ?: throw AnchorSdkException("锚点位姿缺少 $name")
    return (method.invoke(value) as? Number)?.toFloat()
        ?: throw AnchorSdkException("锚点位姿 $name 不是数值")
}

