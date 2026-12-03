package com.mbdsdr.spatial.audio

import com.pico.spatial.core.container.SpatialViewContent
import com.pico.spatial.core.ecs.Entity
import com.pico.spatial.core.ecs.ObjectAudioComponent
import com.pico.spatial.core.ecs.TransformComponent
import com.pico.spatial.core.ecs.audio.Directivity
import com.pico.spatial.core.ecs.audio.DistanceAttenuationMode
import com.pico.spatial.core.math.Vector3
import java.util.Locale

/**
 * 进程级空间音频锚点：一个真实挂在 PICO Spatial 场景里的 Entity。
 *
 * 「听见」的实时 [LiveAudioSink] 与包内录音回放都通过 [entity] 绑定到这颗节点；
 * 节点位置来自 [SpatialPlacement.engineDirection]（方向由
 * [SpatialPlacement.worldDirection] 决定），因此转头时声源保持世界方向。
 *
 * **主线程约定**：SDK 的 `attachToEntityWithBuilder` 明确检查主线程；
 * [bind] / [updateDirection] 都必须在 Compose 主线程调用。
 *
 * **诚实降级**：没有场景（例如只开了平面工作台、或空间音频节点创建失败）时
 * [isSpatialReady] 为 false，[fallbackReason] 给出一句可显示的原因，调用方据此
 * 退回 2D 播放并在界面上写明，不假装已经空间化。
 */
class SpatialAudioAnchor {

    private var contentRef: SpatialViewContent? = null
    private var entityRef: Entity? = null
    private var sceneLabelRef: String? = null
    private var priorityRef: Int = 0
    private var lastErrorRef: String? = null

    /** 最近一次方向（度）；null 表示未知，节点放在正前方并如实标注。 */
    var directionAzDeg: Double? = null
        private set
    var directionAltDeg: Double? = null
        private set
    var directionLabel: String? = null
        private set

    val entity: Entity? get() = entityRef
    val isSpatialReady: Boolean get() = entityRef != null
    val sceneLabel: String? get() = sceneLabelRef
    val lastError: String? get() = lastErrorRef

    /**
     * 当前为什么不能做空间化；[isSpatialReady] 为 true 时返回 null。
     * 文案直接给用户看，不写内部类名。
     */
    val fallbackReason: String?
        get() = if (entityRef != null) {
            null
        } else {
            lastErrorRef ?: "当前没有可挂载的 3D 场景（空间音频节点未就绪），已按 2D 播放。"
        }

    /** 方向的一句话摘要，供界面显示「声音来自哪里」。 */
    val directionText: String
        get() {
            val label = directionLabel
            val az = directionAzDeg
            val alt = directionAltDeg
            if (az == null || alt == null) {
                return label ?: "方向未知（声源固定在正前方）"
            }
            val azText = String.format(Locale.US, "%.0f°", az)
            val altText = String.format(Locale.US, "%.0f°", alt)
            return (label?.let { "$it · " } ?: "") + "方位 $azText / 高度 $altText"
        }

    /**
     * 把锚点绑定到某个 SpatialView 的内容里；同一内容重复调用是幂等的。
     * 换场景时销毁旧节点，避免一个 Entity 同时挂在两个场景。
     *
     * [priority] 用于工作台与沉浸天球同时存在时保高优先级的场景（沉浸 = 1），
     * 低优先级绑定不会把高优先级节点抢走。
     */
    fun bind(content: SpatialViewContent, sceneLabel: String, priority: Int = 0): Entity {
        val current = entityRef
        if (current != null) {
            if (contentRef === content) {
                sceneLabelRef = sceneLabel
                if (priority > priorityRef) priorityRef = priority
                return current
            }
            if (priorityRef > priority) return current
        }
        unbind()
        val created = Entity()
        created.components.set(TransformComponent())
        created.components.set(
            ObjectAudioComponent(
                1.0f,
                Directivity(0.235f, 0.675f),
                DistanceAttenuationMode.FIXED,
                0.0f,
                1.0f,
            ),
        )
        content.addEntity(created)
        contentRef = content
        entityRef = created
        sceneLabelRef = sceneLabel
        priorityRef = priority
        lastErrorRef = null
        applyDirection()
        return created
    }

    /** 只解绑指定场景，避免工作台销毁时把沉浸场景的新节点一起拆掉。 */
    fun unbindScene(sceneLabel: String) {
        if (sceneLabelRef != sceneLabel) return
        unbind()
    }

    fun unbind() {
        val current = entityRef ?: return
        entityRef = null
        contentRef = null
        sceneLabelRef = null
        priorityRef = 0
        runCatching { current.destroy(true) }
            .onFailure { lastErrorRef = "空间音频节点销毁失败：${it.message ?: it.javaClass.simpleName}" }
    }

    /**
     * 更新声源方向。`az/alt` 为 null 或非法时退回正前方，并保留原因；
     * 不沿用上一次的卫星方向，避免过境结束后声音还停在旧方位。
     */
    fun updateDirection(azDeg: Double?, altDeg: Double?, label: String?) {
        directionAzDeg = azDeg?.takeIf { it.isFinite() }
        directionAltDeg = altDeg?.takeIf { it.isFinite() && it >= -90.0 && it <= 90.0 }
        directionLabel = label
        applyDirection()
    }

    private fun applyDirection() {
        val entity = entityRef ?: return
        val direction = SpatialPlacement.engineDirection(directionAltDeg, directionAzDeg)
        val distance = SpatialPlacement.NODE_DISTANCE_M.toFloat()
        val position = if (direction != null) {
            Vector3(
                (direction.x * distance).toFloat(),
                (direction.y * distance).toFloat(),
                (direction.z * distance).toFloat(),
            )
        } else {
            // 引擎 -Z 是正前方；未知方向不静音，但界面会写「方向未知」。
            Vector3(0f, 0f, -distance)
        }
        runCatching {
            entity.components.get(TransformComponent::class.java)?.position = position
        }.onFailure {
            lastErrorRef = "空间音频节点定位失败：${it.message ?: it.javaClass.simpleName}"
        }
    }

    /** 空间化失败时给 UI 的一行说明；成功时说明方向。 */
    fun statusLine(): String {
        val reason = fallbackReason
        if (reason != null) return reason
        return "空间音频：${sceneLabelRef ?: "3D 场景"} · ${directionText}"
    }
}
