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
    // 40 m：Stage 远裁剪约 50 m；54 m 的卫星/过境弧会被整段裁掉。
    const val SATELLITE_SHELL_RADIUS_M = 40.0
    const val EQUATORIAL_LATITUDE_DEG = 40.0

    val rotator = EquipmentPlacement(
        id = "rotator",
        asset = "models/equipment/rotator.glb",
        label = "云台（方位-俯仰旋转器）",
        // 云台移到左后方，避免和右侧主望远镜抢视觉中心。
        position = Vec3d(-3.0, ROTATOR_MAST_HEIGHT_M, -8.6),
        pointing = EquipmentPointing.ALT_AZ,
        statusOffset = Vec3d(0.24, 0.10, 0.02),
        previewScale = 2.5f,
        note = "装在 2.0 m 桅杆上；示意旋转器，不表示负载或指向精度。",
    )

    val equatorial = EquipmentPlacement(
        id = "equatorial-mount",
        asset = "models/equipment/equatorial-mount.glb",
        label = "赤道仪",
        // 右侧主望远镜：距人约 4.2 m、偏右 27°，镜筒高度接近视线，
        // 抬头看星空时它在余光里，不挡脸，也不是脚下的玩具。
        position = Vec3d(2.15, 0.0, -3.7),
        pointing = EquipmentPointing.EQUATORIAL,
        statusOffset = Vec3d(0.18, 1.16, 0.0),
        previewScale = 0.8f,
        note = "极轴按北纬 40° 示意；不表示对极轴精度或跟踪误差。",
    )

    val antennaArray = EquipmentPlacement(
        id = "antenna-array",
        asset = "models/equipment/antenna-array.glb",
        label = "天线阵 / 三脚架",
        position = Vec3d(-4.5, 0.0, -9.4),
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

    /**
     * 观测站主陈设：右侧约 4 m 的折射望远镜。
     *
     * 它不是教学模型，不随「显示教学设备」开关；默认常驻星空，
     * 负责把「有人在这里观星」的空间感撑起来。
     * 资产为 CC0 程序化折射镜（Grab3D，1.53 m，约 1.1 万三角面），
     * 只声明是陈设，不表示正在跟踪、也不表示光学性能。
     */
    val observatory = EquipmentPlacement(
        id = "observatory-refractor",
        asset = "models/observation/refractor.glb",
        label = "折射望远镜（观测站）",
        // 距人约 4.0 m、偏右 24°：在余光里，不挡脸，也不像脚下的玩具。
        position = Vec3d(1.62, 0.0, -3.68),
        pointing = EquipmentPointing.NONE,
        statusOffset = null,
        previewScale = 1.0f,
        note = "观测站陈设；1.5 m 折射镜，示意摆放，不表示跟踪或光学性能。",
    )

    /**
     * 观测站左侧的八木天线：和右侧折射镜一起构成「射电观测站」的现场感。
     *
     * 资产是本地程序化 2 m 波段示意图（2.35 m 桅杆，752 三角面，无贴图），
     * 远景只作为剪影，不冒充真实天线增益或指向。
     */
    val stationYagi = EquipmentPlacement(
        id = "station-yagi",
        asset = "models/yagi-antenna.glb",
        label = "八木天线（观测站）",
        // 左侧约 8.7 m、偏左 20°：退到中景做剪影，和 4 m 处的望远镜形成纵深，
        // 不再像一根贴脸的电视天线。它只是现场氛围，不是第二件主角。
        position = Vec3d(-3.0, 0.0, -8.2),
        pointing = EquipmentPointing.NONE,
        statusOffset = null,
        previewScale = 1.0f,
        note = "观测站陈设；2 m 波段示意天线，不表示真实增益或指向。",
    )

    /** 默认常驻的观测站陈设：右侧折射镜 + 左侧八木。 */
    val stationProps: List<EquipmentPlacement> = listOf(observatory, stationYagi)

    /**
     * 陈设脚下的一圈月光地照，交给地面贴图烘焙。
     *
     * 半径比三脚架略大：地照要给出“接触地面的回光”，
     * 而不是在设备底部画一个清晰的光斑。
     */
    fun stationGroundGlows(): List<com.mbdsdr.spatial.sky.GroundPool> = listOf(
        com.mbdsdr.spatial.sky.GroundPool(
            observatory.position.x.toFloat(),
            observatory.position.z.toFloat(),
            1.7f,
        ),
        com.mbdsdr.spatial.sky.GroundPool(
            stationYagi.position.x.toFloat(),
            stationYagi.position.z.toFloat(),
            1.25f,
        ),
    )

    // 沉浸教学场景只留两件：右侧赤道仪、左后方八木天线。
    // 云台（rotator）仍保留在工作台/模型库里，但不再往星空里加第三根桅杆。
    val immersive: List<EquipmentPlacement> = listOf(equatorial, antennaArray)
    val workbench: List<EquipmentPlacement> = listOf(spectrum, sdrChain)
    val all: List<EquipmentPlacement> = immersive + workbench + satellite

    fun findById(id: String?): EquipmentPlacement? = all.firstOrNull { it.id == id }
}
