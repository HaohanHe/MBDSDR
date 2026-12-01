package com.mbdsdr.spatial.equipment

/** 设备在场景里如何被指向驱动。 */
enum class EquipmentPointing { NONE, ALT_AZ, EQUATORIAL }

/**
 * 第一批设备的摆放与交互参数（design 3.9）。
 *
 * 坐标：天顶 `+Y`、北 `-Z`、东 `+X`；地面设备原点在底面中心。
 * `position` 是模型根节点的世界位置；云台根节点在 2.0 m 桅杆顶端，
 * 桅杆是场景附属件，不属于设备 GLB。
 */
data class EquipmentPlacement(
    val id: String,
    val asset: String,
    val label: String,
    val position: Vec3d,
    val pointing: EquipmentPointing,
    /** 状态灯相对模型原点的局部偏移；无灯为 null。 */
    val statusOffset: Vec3d?,
    /** 工作台讲解尺度；沉浸场景一律 1.0（真实尺度）。 */
    val previewScale: Float,
    /** 仅用于标签的示意说明。 */
    val note: String,
)

object EquipmentLayout {
    const val ROTATOR_MAST_HEIGHT_M = 2.0
    const val SATELLITE_SHELL_RADIUS_M = 54.0
    const val EQUATORIAL_LATITUDE_DEG = 40.0

    val rotator = EquipmentPlacement(
        id = "rotator",
        asset = "models/equipment/rotator.glb",
        label = "云台（方位-俯仰旋转器）",
        position = Vec3d(0.9, ROTATOR_MAST_HEIGHT_M, -1.8),
        pointing = EquipmentPointing.ALT_AZ,
        statusOffset = Vec3d(0.24, 0.10, 0.02),
        previewScale = 2.5f,
        note = "装在 2.0 m 桅杆上；示意旋转器，不表示负载或指向精度。",
    )

    val equatorial = EquipmentPlacement(
        id = "equatorial-mount",
        asset = "models/equipment/equatorial-mount.glb",
        label = "赤道仪",
        position = Vec3d(-0.9, 0.0, -1.8),
        pointing = EquipmentPointing.EQUATORIAL,
        statusOffset = Vec3d(0.18, 1.16, 0.0),
        previewScale = 0.8f,
        note = "极轴按北纬 40° 示意；不表示对极轴精度或跟踪误差。",
    )

    val antennaArray = EquipmentPlacement(
        id = "antenna-array",
        asset = "models/equipment/antenna-array.glb",
        label = "天线阵 / 三脚架",
        position = Vec3d(-1.6, 0.0, -2.3),
        pointing = EquipmentPointing.ALT_AZ,
        statusOffset = Vec3d(0.0, 2.405, 0.0),
        previewScale = 0.55f,
        note = "室内压缩桅杆 2.4 m；真实桅杆 3–6 m，不表示阵列增益或相位一致性。",
    )

    val spectrum = EquipmentPlacement(
        id = "spectrum-analyzer",
        asset = "models/equipment/spectrum-analyzer.glb",
        label = "频谱仪",
        position = Vec3d(-0.5, 0.75, -0.95),
        pointing = EquipmentPointing.NONE,
        statusOffset = Vec3d(0.22, 0.16, 0.266),
        previewScale = 4.0f,
        note = "工作台件；屏幕为示意，不表示幅度精度、RBW 或相位噪声。",
    )

    val sdrChain = EquipmentPlacement(
        id = "sdr-chain",
        asset = "models/equipment/sdr-chain.glb",
        label = "SDR 主机与线缆",
        position = Vec3d(-0.2, 0.75, -0.85),
        pointing = EquipmentPointing.NONE,
        statusOffset = Vec3d(0.05, 0.03, 0.03),
        previewScale = 8.0f,
        note = "工作台件；场景放大 2× 示意，线缆走向不是真实布线。",
    )

    val satellite = EquipmentPlacement(
        id = "satellite-icon",
        asset = "models/equipment/satellite-icon.glb",
        label = "卫星（过境弧）",
        position = Vec3d.ZERO,
        pointing = EquipmentPointing.NONE,
        statusOffset = Vec3d(0.0, 0.15, 0.0),
        previewScale = 1.2f,
        note = "图标级示意，不占用真实卫星尺寸；过境弧为 12 点降采样。",
    )

    val immersive: List<EquipmentPlacement> = listOf(rotator, equatorial, antennaArray)
    val workbench: List<EquipmentPlacement> = listOf(spectrum, sdrChain)
    val all: List<EquipmentPlacement> = immersive + workbench + satellite

    fun findById(id: String?): EquipmentPlacement? = all.firstOrNull { it.id == id }
}
