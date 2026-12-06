package com.mbdsdr.spatial.anchor

import com.mbdsdr.spatial.tracking.TrackingHubSnapshot
import com.pico.spatial.core.container.SpatialViewContent
import com.pico.spatial.core.ecs.Entity
import com.pico.spatial.core.ecs.TransformComponent

/** 一个持久「观测站」实体；只有 SDK 创建/加载成功才允许挂进场景。 */
class ObservationStation(
    private val anchors: WorldAnchorManager,
    private val toWorld: (StagePose) -> StagePose?,
    private val onStatus: (String) -> Unit,
    private val onPose: (WorldAnchorUpdate) -> Unit,
) {
    private var root: SpatialViewContent? = null
    private var boundPanel: Entity? = null
    private var entity: Entity? = null
    private var subscription: AutoCloseable? = null
    private var uuid: java.util.UUID? = null
    private var busy = false
    private var requested = false

    fun request() { requested = true }

    suspend fun ensure(tracking: TrackingHubSnapshot) {
        if (!requested || busy) return
        val stored = uuid?.let { Result.success(it) } ?: anchors.readStoredUuid()
        val storedId = stored.getOrElse {
            onStatus("观测站：${it.message}")
            return
        }
        val id = storedId ?: run {
            val hmd = tracking.hmd
            if (hmd == null) {
                onStatus("观测站：等待 HMD 位姿，尚未创建")
                return
            }
            busy = true
            try {
                val result = anchors.create(hmd.position, hmd.rotation)
                val record = result.getOrElse {
                    onStatus("观测站：创建失败（${it.message}）；未保存 UUID")
                    return
                }
                uuid = record.uuid
                onStatus(
                    record.persistenceWarning?.let { "观测站：$it；等待定位" }
                        ?: "观测站：已创建，UUID 已持久化；等待定位",
                )
            } finally { busy = false }
        }
        val current = uuid ?: return
        if (anchors.latest?.uuid != current) {
            val result = anchors.load(current)
            if (result.isFailure) {
                onStatus("观测站：加载失败（${result.exceptionOrNull()?.message}）；未伪装成功")
                return
            }
            onStatus("观测站：已加载 UUID；等待位姿更新")
        }
        if (subscription == null) {
            val result = anchors.subscribe(current) { update ->
                onPose(update)
                // 回调线程不直接碰 ECS；由 ImmersiveRoot 的协程切回主线程。
                onStatus(if (update.stagePose == null) {
                    "观测站：UUID 已订阅，尚无有效位姿"
                } else "观测站：UUID 已订阅，收到位姿更新")
            }
            if (result.isFailure) onStatus("观测站：订阅失败（${result.exceptionOrNull()?.message}）")
            else subscription = result.getOrThrow()
        }
    }

    /** SpatialView 内容就绪后调用；失败路径不创建实体。 */
    fun bind(content: SpatialViewContent, panel: Entity?) {
        if (anchors.latest == null || entity != null) return
        root = content
        boundPanel = panel
        val station = Entity()
        station.components.set(TransformComponent())
        panel?.let { station.addChild(it) }
        content.addEntity(station)
        entity = station
        anchors.latest?.stagePose?.let { applyPose(it) }
        onStatus("观测站：已加载世界锚点（UUID ${anchors.latest?.uuid}）")
    }

    fun onAnchorUpdate(update: WorldAnchorUpdate) {
        if (entity != null && update.stagePose != null) applyPose(update.stagePose)
    }

    private fun applyPose(stagePose: StagePose) {
        val parent = root ?: return
        val converted = try { toWorld(stagePose) } catch (_: Exception) { null }
        if (converted == null) {
            entity?.enabled = false
            onStatus("观测站：Stage→ECS 转换失败，实体已隐藏")
            return
        }
        entity?.components?.get(TransformComponent::class.java)?.apply {
            position = converted.position
            quaternion = converted.rotation
        }
        entity?.enabled = true
    }

    fun detach() {
        subscription?.close(); subscription = null
        entity = null; boundPanel = null; root = null
    }
}
