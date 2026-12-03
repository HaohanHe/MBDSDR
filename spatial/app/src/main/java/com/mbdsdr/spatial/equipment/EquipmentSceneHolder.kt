package com.mbdsdr.spatial.equipment

import com.mbdsdr.spatial.sky.PointingCalibrationMath
import com.mbdsdr.spatial.sky.StageYaw
import com.pico.spatial.core.container.SpatialViewContent
import com.pico.spatial.core.ecs.Entity
import com.pico.spatial.core.ecs.ModelEntity
import com.pico.spatial.core.ecs.TransformComponent
import com.pico.spatial.core.ecs.resource.MeshResource
import com.pico.spatial.core.ecs.resource.UnlitMaterial
import com.pico.spatial.core.math.Color4
import com.pico.spatial.core.math.Quat
import com.pico.spatial.core.math.Vector3
import kotlinx.coroutines.CancellationException

/**
 * 3D 设备/卫星的唯一方位补偿入口：真方位 → stage 方位。
 *
 * 与沉浸天球（`SkyOrientation.worldDir`）、空间音频（`SpatialPlacement.worldDirection`）
 * 同读 [StageYaw]，且换算只走 [PointingCalibrationMath.stageAzForTrueAz] 一处，
 * 不在设备侧另写一套 `az + yaw`。未校准/残差失效时 [StageYaw.safeOffsetDeg] 为 0，
 * 行为与未补偿状态完全一致。
 */
object EquipmentYaw {
    fun stageAzDeg(trueAzDeg: Double): Double =
        PointingCalibrationMath.stageAzForTrueAz(trueAzDeg, StageYaw.safeOffsetDeg())
}

/**
 * 沉浸场景里的第一批设备环。
 *
 * 只负责“把状态机的输出落到节点变换与状态灯颜色”：
 * - 云台/天线阵：方位关节绕 Y，云台再叠加俯仰关节绕 X；
 * - 赤道仪：赤经关节绕极轴，赤纬关节绕局部 X；
 * - 卫星：放到 54 m 天球壳，+Z 为飞行切线方向。
 *
 * 模型本身不含状态色，状态灯是运行时 Unlit 小球，颜色来自
 * [EquipmentStatusColors]，因此五态可切换而不改资产。
 */
class EquipmentSceneHolder {
    private class Rig(
        val placement: EquipmentPlacement,
        val root: Entity,
        val azimuth: TransformComponent?,
        val elevation: TransformComponent?,
        val ra: TransformComponent?,
        val dec: TransformComponent?,
        val lamp: UnlitMaterial,
        val motion: MountMotion,
        val guidance: GuidanceStateMachine,
    ) {
        var poseAzDeg: Double = 0.0
        var poseAltDeg: Double = 0.0
        var poseAtMs: Long = 0
        var deviceState: DeviceState = DeviceState.IDLE
        var decision: GuidanceDecision? = null
    }

    private var content: SpatialViewContent? = null
    private val rigs = LinkedHashMap<String, Rig>()
    /** 望远镜/八木是教学道具，默认不放进夜空；打开教学开关才显示。 */
    private val decor = ArrayList<Entity>()
    private var visible = false
    private var satellite: Entity? = null
    private var satelliteTransform: TransformComponent? = null
    /** 观测站常驻陈设：右侧折射镜 + 左侧八木，不受教学开关控制。 */
    private val stationProps = mutableListOf<Entity>()
    private var stationLoaded = false
    private var stationVisible = true
    private var loading = false
    private var loadedModels = false

    var loadError: String? = null
        private set

    /** 在 SpatialView 的 builder 里同步调用：建灯、建桅杆，不加载 GLB。 */
    fun attach(content: SpatialViewContent) {
        if (this.content === content) return
        this.content = content
        if (loadedModels) return
        // 云台桅杆只在云台进入沉浸场景时才需要；现在星空里只放望远镜与八木，
        // 不再凭空立一根 2 m 的杆子。
        if (EquipmentLayout.immersive.any { it.id == EquipmentLayout.rotator.id }) {
            val mastMaterial = UnlitMaterial.create().apply {
                setBaseColor(Color4(0.42f, 0.478f, 0.522f, 1f))
            }
            val mast = ModelEntity(MeshResource.createCylinder(radius = 0.03f, height = 2.0f), mastMaterial)
            mast.components.get(TransformComponent::class.java)?.position =
                Vector3(EquipmentLayout.rotator.position.x.toFloat(), 1.0f, EquipmentLayout.rotator.position.z.toFloat())
            mast.enabled = visible
            content.addEntity(mast)
            decor.add(mast)
        }
        for (placement in EquipmentLayout.immersive) {
            createStatusLamp(content, placement)
        }
    }

    /** 教学模式开关：默认 false，星空里不出现任何教学设备剪影。 */
    fun setVisible(visible: Boolean) {
        this.visible = visible
        decor.forEach { it.enabled = visible }
        satellite?.enabled = visible
        // 教学设备与观测站陈设互斥：两个望远镜叠在同一位置会变成一团。
        stationProps.forEach { it.enabled = stationVisible && !visible }
    }

    /**
     * 观测站陈设单独控制：进「只听 SDR」时收起，回到星空再出现。
     * 与 [setVisible] 的教学开关互不影响。
     */
    fun setStationVisible(visible: Boolean) {
        stationVisible = visible
        stationProps.forEach { it.enabled = visible && !this.visible }
    }

    private fun createStatusLamp(content: SpatialViewContent, placement: EquipmentPlacement) {
        val offset = placement.statusOffset ?: return
        val material = UnlitMaterial.create().apply {
            setBaseColor(Color4(0.349f, 0.890f, 1.000f, 1f))
        }
        val lamp = ModelEntity(MeshResource.createSphere(0.014f), material)
        lamp.components.get(TransformComponent::class.java)?.position = Vector3(
            (placement.position.x + offset.x).toFloat(),
            (placement.position.y + offset.y).toFloat(),
            (placement.position.z + offset.z).toFloat(),
        )
        lamp.enabled = visible
        content.addEntity(lamp)
        decor.add(lamp)
        // 占位灯在加载模型后由对应 Rig 接管；这里先把材质和位置留给 attach 结束后的注册表。
        pendingLamps[placement.id] = material
    }

    private val pendingLamps = HashMap<String, UnlitMaterial>()

    /** 在 LaunchedEffect 中调用；失败只记录原因，不让整个场景崩。 */
    suspend fun loadModels() {
        if (loadedModels || loading) return
        val content = content ?: return
        loading = true
        try {
            for (placement in EquipmentLayout.immersive) {
                val root = try {
                    Entity.loadSuspend("asset://${placement.asset}")
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    loadError = "${placement.label}加载失败：${e.message ?: e.javaClass.simpleName}"
                    continue
                }
                root.enabled = visible
                content.addEntity(root)
                decor.add(root)
                root.components.get(TransformComponent::class.java)?.apply {
                    position = Vector3(
                        placement.position.x.toFloat(),
                        placement.position.y.toFloat(),
                        placement.position.z.toFloat(),
                    )
                }
                val azimuth = root.findEntity("azimuth")?.components?.get(TransformComponent::class.java)
                val elevation = root.findEntity("elevation")?.components?.get(TransformComponent::class.java)
                val ra = root.findEntity("ra")?.components?.get(TransformComponent::class.java)
                val dec = root.findEntity("dec")?.components?.get(TransformComponent::class.java)
                val lamp = pendingLamps[placement.id] ?: UnlitMaterial.create()
                rigs[placement.id] = Rig(
                    placement = placement,
                    root = root,
                    azimuth = azimuth,
                    elevation = elevation,
                    ra = ra,
                    dec = dec,
                    lamp = lamp,
                    motion = MountMotion(),
                    guidance = GuidanceStateMachine(),
                )
            }
            val satelliteRoot = try {
                Entity.loadSuspend("asset://${EquipmentLayout.satellite.asset}")
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                loadError = "卫星加载失败：${e.message ?: e.javaClass.simpleName}"
                null
            }
            if (satelliteRoot != null) {
                satelliteRoot.enabled = visible
                content.addEntity(satelliteRoot)
                satellite = satelliteRoot
                satelliteTransform = satelliteRoot.components.get(TransformComponent::class.java)
            }
            // 观测站陈设：右侧折射镜 + 左侧八木。默认可见，只受「只听 SDR」收起控制。
            if (!stationLoaded) {
                stationLoaded = true
                for (placement in EquipmentLayout.stationProps) {
                    val stationRoot = try {
                        Entity.loadSuspend("asset://${placement.asset}")
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        loadError = "${placement.label}加载失败：${e.message ?: e.javaClass.simpleName}"
                        null
                    } ?: continue
                    stationRoot.enabled = stationVisible && !visible
                    content.addEntity(stationRoot)
                    stationRoot.components.get(TransformComponent::class.java)?.apply {
                        position = Vector3(
                            placement.position.x.toFloat(),
                            placement.position.y.toFloat(),
                            placement.position.z.toFloat(),
                        )
                        quaternion = when (placement.id) {
                            // 镜筒朝西北、目镜朝人：站在南侧看过去是三分之四侧背。
                            "observatory-refractor" ->
                                Quat(Vector3(0f, 1f, 0f), Math.toRadians(132.0).toFloat())
                            // 八木转 52°，从站位能看到「横杆 + 一排振子」的鱼骨剪影；
                            // 26° 时五根振子在视线上叠成一块白色格栅，像一张摊开的桌子。
                            "station-yagi" ->
                                Quat(Vector3(0f, 1f, 0f), Math.toRadians(52.0).toFloat())
                            else -> quaternion
                        }
                    }
                    if (placement.id == "observatory-refractor") {
                        // 镜筒抬到约 34°，像正对银河；只转光学组，不把三脚架一起掀斜。
                        stationRoot.findEntity("telescope_optic")
                            ?.components?.get(TransformComponent::class.java)?.apply {
                                quaternion = Quat(Vector3(0f, 0f, 1f), Math.toRadians(34.0).toFloat())
                            }
                    }
                    stationProps += stationRoot
                }
            }
            loadedModels = true
        } finally {
            loading = false
        }
    }

    /**
     * 20 Hz 步进：同一目标同时驱动云台、赤道仪和天线阵。
     * [targetAzDeg]/[targetAltDeg] 为 null 表示没有目标；[siteKnown] 为 false 视为离线。
     */
    fun update(
        targetAzDeg: Double?,
        targetAltDeg: Double?,
        dtMs: Long,
        nowMs: Long,
        siteKnown: Boolean = true,
    ) {
        for (rig in rigs.values) {
            val step = rig.motion.step(targetAzDeg, targetAltDeg, dtMs, offline = !siteKnown)
            applyPose(rig, step)
            rig.poseAzDeg = step.azDeg
            rig.poseAltDeg = step.altDeg
            rig.poseAtMs = nowMs
            rig.deviceState = step.state
            rig.decision = rig.guidance.update(
                GuidanceSample(
                    nowMs = nowMs,
                    targetAzDeg = if (!siteKnown) null else targetAzDeg,
                    targetAltDeg = if (!siteKnown) null else targetAltDeg,
                    poseAzDeg = step.azDeg,
                    poseAltDeg = step.altDeg,
                    poseAtMs = nowMs,
                    toleranceDeg = 0.5,
                    deviceState = step.state,
                    deviceStateAtMs = nowMs,
                ),
            )
            val color = EquipmentStatusColors.forDeviceState(step.state)
            rig.lamp.setBaseColor(Color4(color.r, color.g, color.b, color.a))
        }
    }

    private fun applyPose(rig: Rig, step: MountStep) {
        // 状态机内部（MountMotion/GuidanceStateMachine）始终用真方位互相比较；
        // 只有落到节点变换这一步才换成 stage 方位，避免「两处各补一次」。
        val stageAz = EquipmentYaw.stageAzDeg(step.azDeg)
        when (rig.placement.pointing) {
            EquipmentPointing.ALT_AZ -> {
                if (rig.placement.id == "antenna-array") {
                    rig.azimuth?.quaternion = toPico(antennaArrayYawQuat(stageAz))
                } else {
                    val pose = rotatorPose(stageAz, step.altDeg)
                    rig.azimuth?.quaternion = toPico(pose.azimuthQuat)
                    rig.elevation?.quaternion = toPico(pose.elevationQuat)
                }
            }
            EquipmentPointing.EQUATORIAL -> {
                val pose = equatorialPose(stageAz, step.altDeg, EquipmentLayout.EQUATORIAL_LATITUDE_DEG)
                rig.ra?.quaternion = toPico(pose.raQuat)
                rig.dec?.quaternion = toPico(pose.decQuat)
            }
            EquipmentPointing.NONE -> Unit
        }
    }

    /** 过境卫星：没有可见点时隐藏，不把旧卫星留在天上。 */
    fun placeSatellite(
        azDeg: Double?,
        altDeg: Double?,
        previous: Pair<Double, Double>?,
        next: Pair<Double, Double>?,
        scale: Float = 0.5f,
    ) {
        val entity = satellite
        val transform = satelliteTransform
        if (entity == null || transform == null) return
        if (azDeg == null || altDeg == null || !azDeg.isFinite() || !altDeg.isFinite() || altDeg < -1.0) {
            entity.enabled = false
            return
        }
        entity.enabled = true
        // 卫星与轨迹切线方向也必须和天球/音频同一条残差：只补位置不补切线，
        // 卫星虽在同一点，机头朝向仍会差同一个 yaw。
        val placement = satellitePlacement(
            EquipmentYaw.stageAzDeg(azDeg),
            altDeg,
            previous?.let { EquipmentYaw.stageAzDeg(it.first) to it.second },
            next?.let { EquipmentYaw.stageAzDeg(it.first) to it.second },
            EquipmentLayout.SATELLITE_SHELL_RADIUS_M,
        )
        transform.position = Vector3(
            placement.position.x.toFloat(),
            placement.position.y.toFloat(),
            placement.position.z.toFloat(),
        )
        transform.quaternion = toPico(placement.orientation)
        transform.scaleVector = Vector3(scale, scale, scale)
    }

    fun decisionFor(id: String): GuidanceDecision? = rigs[id]?.decision

    private fun toPico(q: Quatd) = Quat(q.x.toFloat(), q.y.toFloat(), q.z.toFloat(), q.w.toFloat())
}
