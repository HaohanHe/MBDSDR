package com.mbdsdr.spatial.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.unit.dp
import com.pico.spatial.core.ecs.Entity
import com.pico.spatial.core.ecs.TransformComponent
import com.pico.spatial.core.math.Vector3
import com.pico.spatial.ui.design.Button
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text
import com.pico.spatial.ui.foundation.content.SpatialView
import java.util.concurrent.CancellationException

internal data class HardwareModel(
    val id: String,
    val label: String,
    val assetPath: String,
    val description: String,
    val previewScale: Float = 1.0f,
    val previewPosition: Vector3 = Vector3(0f, -0.5f, -1.2f),
) {
    val assetUri: String
        get() = "asset://$assetPath"
}

/** Six local procedural demo models; none is a measurement or simulation input. */
internal object HardwareModelCatalog {
    val models: List<HardwareModel> = listOf(
        HardwareModel(
            id = "astronomical-telescope",
            label = "天文望远镜",
            assetPath = "models/astronomical-telescope.glb",
            description = "示意光学望远镜；仅展示外形，不提供焦距、集光能力或星等极限计算。",
        ),
        HardwareModel(
            id = "yagi-antenna",
            label = "八木天线",
            assetPath = "models/yagi-antenna.glb",
            description = "示意定向天线；阵元尺寸与方向图未校准，不用于测角或覆盖预测。",
        ),
        HardwareModel(
            id = "radio-station",
            label = "无线电台",
            assetPath = "models/radio-station.glb",
            description = "示意收发信设备；不表示真实频段、发射功率或链路预算。",
        ),
        HardwareModel(
            id = "phone",
            label = "手机",
            assetPath = "models/phone.glb",
            description = "示意移动终端；不表示真实传感器精度、接收性能或定位结果。",
        ),
        HardwareModel(
            id = "parabolic-antenna",
            label = "抛物面天线",
            assetPath = "models/parabolic-antenna.glb",
            description = "示意抛物面天线；未标定口径与效率，不用于增益或波束计算。",
        ),
        HardwareModel(
            id = "radio-telescope",
            label = "射电望远镜",
            assetPath = "models/radio-telescope.glb",
            description = "示意射电接收系统；不提供灵敏度、噪声温度或观测能力计算。",
        ),
    )

    val defaultModelId: String = models.first().id

    fun findById(id: String?): HardwareModel? = models.firstOrNull { it.id == id }
}

private const val DEMO_BOUNDARY = "示意模型，不参与天文/射频/测绘计算"

/** Compact selection rows plus one preview; no scrolling list or panel. */
@Composable
internal fun HardwareModelGallery(
    modifier: Modifier = Modifier,
    initialModelId: String? = HardwareModelCatalog.defaultModelId,
    models: List<HardwareModel> = HardwareModelCatalog.models,
    title: String = "硬件模型演示画廊",
) {
    var selectedId by remember { mutableStateOf(initialModelId) }
    val selectedModel = models.firstOrNull { it.id == selectedId }

    Column(
        modifier = modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            text = title,
            style = PicoTheme.typography.bodyLarge,
            color = PicoTheme.colorScheme.labelPrimary,
        )
        Text(
            text = DEMO_BOUNDARY,
            style = PicoTheme.typography.bodySmall,
            color = PicoTheme.colorScheme.labelSecondary,
        )
        BoxWithConstraints(modifier = Modifier.fillMaxWidth()) {
            val columns = if (maxWidth >= 480.dp) 3 else 2
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                models.chunked(columns).forEach { rowModels ->
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        rowModels.forEach { model ->
                            val isSelected = model.id == selectedModel?.id
                            Button(
                                onClick = { selectedId = model.id },
                                modifier = Modifier
                                    .weight(1f)
                                    .semantics {
                                        contentDescription = "选择${model.label}示意模型"
                                        selected = isSelected
                                        stateDescription = if (isSelected) "当前模型" else "未选中"
                                    },
                            ) {
                                Text(
                                    text = if (isSelected) "当前 · ${model.label}" else model.label,
                                    style = PicoTheme.typography.bodySmall,
                                )
                            }
                        }
                    }
                }
            }
        }
        if (selectedModel == null) {
            Text(
                text = if (selectedId.isNullOrEmpty()) {
                    "未选择硬件模型，请从上方选择一项。"
                } else {
                    "未找到所选硬件模型，请重新选择。"
                },
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorScheme.labelSecondary,
                modifier = Modifier.semantics {
                    contentDescription = "当前没有可显示的硬件模型"
                },
            )
        } else {
            Text(
                text = selectedModel.label,
                style = PicoTheme.typography.bodyMedium,
                color = PicoTheme.colorScheme.labelPrimary,
            )
            Text(
                text = selectedModel.description,
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorScheme.labelSecondary,
            )
            // A new key disposes the old owner/entity before the next preview starts.
            key(selectedModel.id) {
                HardwareModelPreview(model = selectedModel)
            }
        }
    }
}

@Composable
internal fun HardwareModelPreview(model: HardwareModel) {
    val owner = remember { ModelEntityOwner<Entity>() }
    var loadError by remember { mutableStateOf<String?>(null) }
    var loaded by remember { mutableStateOf(false) }
    DisposableEffect(owner) {
        onDispose { owner.dispose { it.destroy() } }
    }

    val previewDescription = loadError?.let {
        "${model.label}三维预览加载失败：$it"
    } ?: "${model.label}三维示意预览，$DEMO_BOUNDARY"
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .height(260.dp)
            .semantics { contentDescription = previewDescription },
    ) {
        if (loadError != null) {
            Text(
                text = "${model.label}加载失败：$loadError",
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorScheme.error,
                modifier = Modifier
                    .align(Alignment.Center)
                    .padding(16.dp)
                    .semantics { liveRegion = LiveRegionMode.Polite },
            )
        } else {
            SpatialView(
                modifier = Modifier.fillMaxSize(),
                initial = { content, _ ->
                    runCatching {
                        val entity = Entity.loadSuspend(model.assetUri)
                        entity.components[TransformComponent::class.java]?.apply {
                            scaleBy(model.previewScale)
                            setPosition(model.previewPosition)
                        }
                        owner.attach(
                            value = entity,
                            add = { content.addEntity(it) },
                            destroy = { it.destroy() },
                        )
                    }.getOrElse {
                        if (it is CancellationException) throw it
                        if (!owner.isDisposed) {
                            loadError = it.message ?: "GLB 无法加载"
                        }
                        return@SpatialView
                    }
                    if (!owner.isDisposed) loaded = true
                },
            )
            Text(
                text = if (loaded) "模型已加载" else "正在加载本地模型…",
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorScheme.labelSecondary,
                modifier = Modifier
                    .align(Alignment.TopStart)
                    .padding(8.dp),
            )
        }
    }
}
