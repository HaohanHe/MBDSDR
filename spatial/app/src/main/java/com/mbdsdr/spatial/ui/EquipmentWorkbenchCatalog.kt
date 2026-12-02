package com.mbdsdr.spatial.ui

import com.mbdsdr.spatial.equipment.EquipmentLayout

/**
 * 第一批新增设备里的工作台件（频谱仪、SDR 与线缆）。
 *
 * GLB 按真实米制尺寸生成，桌面件只有几厘米到几十厘米，讲解窗口用
 * [com.mbdsdr.spatial.equipment.EquipmentPlacement.previewScale] 放大；
 * 沉浸场景仍按 1.0 的真实尺度摆放。
 */
internal object EquipmentWorkbenchCatalog {
    val models: List<HardwareModel> = EquipmentLayout.workbench.map { placement ->
        HardwareModel(
            id = placement.id,
            label = placement.label,
            assetPath = placement.asset,
            description = "${placement.note}（讲解视图按 ${placement.previewScale}× 放大）",
            previewScale = placement.previewScale,
            previewPosition = com.pico.spatial.core.math.Vector3(0f, -0.5f, -1.2f),
        )
    }

    val defaultModelId: String = models.first().id
}
