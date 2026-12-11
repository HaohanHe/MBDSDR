package com.mbdsdr.spatial.gesture

import kotlin.math.sqrt

/**
 * 一只手的关键关节位置（Stage 坐标，单位米）。
 *
 * 只收识别器真正用到的点，避免把 SDK 的整套关节树拖进纯逻辑层。
 */
data class HandPoints(
    val wrist: Vec3,
    val palm: Vec3,
    val indexTip: Vec3,
    val thumbTip: Vec3,
    val middleTip: Vec3,
    val indexMetacarpal: Vec3,
    val littleMetacarpal: Vec3,
)

/**
 * 手部几何判定（M7.3b）：把 SDK 的关节位置翻成 [HandSample] 的布尔字段。
 *
 * 为什么单独一层
 * --------------
 * 阈值和法线方向必须有唯一出处、可离线单测；否则同一条手势会在
 * 「采样端」和「状态机」各有一套阈值，真机上永远说不清是谁误判。
 *
 * 纯函数：不做时间滤波（交给 [GestureRecognizer]），不依赖 Android。
 */
object HandGeometry {

    /** 捏合：拇指尖与食指尖距离 ≤ 2.5 cm。 */
    const val PINCH_MAX_M = 0.025f

    /** 食指伸出：食指尖离掌心至少 6 cm。 */
    const val POINT_MIN_INDEX_M = 0.06f

    /** 指出时中指尖必须比食指尖明显更靠近掌心（折叠）。 */
    const val POINT_MIDDLE_RATIO = 0.85f

    /** 双手捧合：两掌心距离 ≤ 25 cm。 */
    const val PRAYER_MAX_M = 0.25f

    /** 掌面朝相机：掌心法线与「掌心→相机」方向夹角余弦下限。 */
    const val FACING_MIN_COS = 0.5f

    fun distance(a: Vec3, b: Vec3): Float {
        val dx = a.x - b.x
        val dy = a.y - b.y
        val dz = a.z - b.z
        return sqrt(dx * dx + dy * dy + dz * dz)
    }

    /** 拇指与食指指尖靠近到阈值内即算捏合。 */
    fun pinching(p: HandPoints): Boolean = distance(p.thumbTip, p.indexTip) <= PINCH_MAX_M

    /**
     * 食指指出：食指尖离掌心够远，且中指尖相对折叠。
     *
     * 只看几何，不看朝向；「指向哪」由上层的手部瞄准射线负责。
     */
    fun pointing(p: HandPoints): Boolean {
        val dIndex = distance(p.indexTip, p.palm)
        val dMiddle = distance(p.middleTip, p.palm)
        return dIndex >= POINT_MIN_INDEX_M && dMiddle <= dIndex * POINT_MIDDLE_RATIO
    }

    /** 双手掌心距离够近即算捧合；任一手缺测返回 false。 */
    fun palmsClose(leftPalm: Vec3?, rightPalm: Vec3?): Boolean {
        if (leftPalm == null || rightPalm == null) return false
        return distance(leftPalm, rightPalm) <= PRAYER_MAX_M
    }

    /**
     * 掌心法线：腕→食指根 与 腕→小指根 的叉积。
     *
     * 左右手镜像会让叉积符号翻转，所以左手交换叉积顺序，保证「手心侧」
     * 在两只手上取到同一边。**手心侧还是手背侧取决于 SDK 关节左右手定义**，
     * 本机没有 PICO 真机可标定；若真机上方向相反，只会让「张开手掌」
     * 变成「手背朝相机」也触发，修复方式是翻转这里的顺序，不影响其他手势。
     */
    fun palmNormal(p: HandPoints, isLeftHand: Boolean): Vec3? {
        val a = Vec3(
            p.indexMetacarpal.x - p.wrist.x,
            p.indexMetacarpal.y - p.wrist.y,
            p.indexMetacarpal.z - p.wrist.z,
        )
        val b = Vec3(
            p.littleMetacarpal.x - p.wrist.x,
            p.littleMetacarpal.y - p.wrist.y,
            p.littleMetacarpal.z - p.wrist.z,
        )
        val n = if (isLeftHand) cross(b, a) else cross(a, b)
        return normalize(n)
    }

    /** 掌面是否朝向相机位置 [camera]（Stage 坐标）；退化输入一律 false。 */
    fun palmFacingCamera(p: HandPoints, camera: Vec3, isLeftHand: Boolean): Boolean {
        val n = palmNormal(p, isLeftHand) ?: return false
        val toCamera = normalize(
            Vec3(camera.x - p.palm.x, camera.y - p.palm.y, camera.z - p.palm.z),
        ) ?: return false
        return dot(n, toCamera) >= FACING_MIN_COS
    }

    private fun cross(a: Vec3, b: Vec3): Vec3 = Vec3(
        a.y * b.z - a.z * b.y,
        a.z * b.x - a.x * b.z,
        a.x * b.y - a.y * b.x,
    )

    private fun dot(a: Vec3, b: Vec3): Float = a.x * b.x + a.y * b.y + a.z * b.z

    private fun normalize(v: Vec3): Vec3? {
        val len = sqrt(v.x * v.x + v.y * v.y + v.z * v.z)
        if (len <= 1e-6f) return null
        return Vec3(v.x / len, v.y / len, v.z / len)
    }
}
