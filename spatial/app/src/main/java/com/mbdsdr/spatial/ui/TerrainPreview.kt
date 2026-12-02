package com.mbdsdr.spatial.ui

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.pico.spatial.core.ecs.Entity
import com.pico.spatial.core.ecs.TransformComponent
import com.pico.spatial.core.math.Vector3
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text
import com.pico.spatial.ui.foundation.content.SpatialView
import java.util.concurrent.CancellationException

/**
 * Tripo 生成的示意地景三维预览。
 *
 * 科学边界：模型只提供空间感，不参与地平线、遮挡或天体位置计算。
 * PICO Spatial 6.2.8 官方模式：在 SpatialView.initial 中异步加载 GLB，
 * 成功后把返回的根 Entity 加入场景；坐标使用米，+Y 向上。
 */
@Composable
fun TerrainPreview(modifier: Modifier = Modifier) {
    val owner = remember { ModelEntityOwner<Entity>() }
    var loadError by remember { mutableStateOf<String?>(null) }
    DisposableEffect(owner) {
        onDispose { owner.dispose { it.destroy() } }
    }
    if (loadError != null) {
        Text(
            text = "地形加载失败：$loadError",
            style = PicoTheme.typography.bodySmall,
            color = PicoTheme.colorScheme.error,
        )
        return
    }
    SpatialView(
        modifier = modifier
            .fillMaxWidth()
            .height(240.dp)
            .semantics { contentDescription = "平缓地形三维预览，示意地景" },
        initial = { content, _ ->
            val terrain = runCatching {
                Entity.loadSuspend("asset://models/terrain-ground.glb")
            }.getOrElse {
                if (it is CancellationException) throw it
                if (!owner.isDisposed) {
                    loadError = it.message ?: "GLB 无法加载"
                }
                return@SpatialView
            }
            terrain.components[TransformComponent::class.java]?.apply {
                scaleBy(2.0f)
                setPosition(Vector3(0f, -0.35f, -1.2f))
            }
            owner.attach(
                value = terrain,
                add = { content.addEntity(it) },
                destroy = { it.destroy() },
            )
        },
    )
}
