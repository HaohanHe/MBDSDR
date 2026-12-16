package com.mbdsdr.spatial.ui

import com.pico.spatial.core.math.Vector3

/**
 * Tripo 生成的硬件模型（image_to_model，含烘焙贴图）。
 *
 * 资产位于 assets/models/tripo/，每件附 `.provenance.json`（task_id / sha256 /
 * 三角面数 / 许可边界）。仅作「模型」面板里的可切换三维演示，不参与
 * 天文/射频/测绘计算，也不代表真实尺寸或性能。
 * 模型以原点为中心（不落地），所以预览位置 y=0 直接放在视线高度。
 */
internal object TripoHardwareCatalog {
    val models: List<HardwareModel> = listOf(
        HardwareModel(
            id = "tripo-pluto-sdr",
            label = "RTL-SDR 接收棒（Tripo）",
            assetPath = "models/tripo/pluto-sdr.glb",
            description = "Tripo 生成的示意模型：接收棒 + 伸缩天线 + USB 线；不表示真实接收性能、频率范围或灵敏度。",
            previewScale = 1.0f,
            previewPosition = Vector3(0f, 0f, -1.2f),
        ),
        HardwareModel(
            id = "tripo-dipole-antenna",
            label = "偶极天线套件（Tripo）",
            assetPath = "models/tripo/dipole-antenna.glb",
            description = "Tripo 生成的示意模型：双振子偶极天线；未标定尺寸与方向图，不用于增益或覆盖计算。",
            previewScale = 1.1f,
            previewPosition = Vector3(0f, 0f, -1.2f),
        ),
        HardwareModel(
            id = "tripo-gnss-antenna",
            label = "GNSS 蘑菇头天线（Tripo）",
            assetPath = "models/tripo/gnss-antenna.glb",
            description = "Tripo 生成的示意模型：磁吸 GNSS 蘑菇头天线 + 线缆；不表示增益、方向图或定位精度。",
            previewScale = 1.0f,
            previewPosition = Vector3(0f, 0f, -1.2f),
        ),
        HardwareModel(
            id = "tripo-sdr-host",
            label = "SDR 主机盒（Tripo）",
            assetPath = "models/tripo/sdr-host.glb",
            description = "Tripo 生成的示意模型：金属 SDR 主机盒与前面板；仅展示外形，不代表具体机型或指标。",
            previewScale = 0.9f,
            previewPosition = Vector3(0f, 0f, -1.3f),
        ),
    )
}
