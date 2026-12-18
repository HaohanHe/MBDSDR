package com.mbdsdr.spatial

import com.mbdsdr.spatial.gesture.HandGeometry
import com.mbdsdr.spatial.gesture.HandPoints
import com.mbdsdr.spatial.gesture.Vec3
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 手部几何：捏合/指出/捧合阈值与掌面法线方向。
 *
 * 这些阈值是 [com.mbdsdr.spatial.gesture.HandSample] 布尔字段的唯一出处，
 * 真机若误判，先改这里再改采样端，不允许两处各有一套数值。
 */
class HandGeometryTest {

    /** 右手：食指根在 +X、小指根在 -X，掌心法线指向 +Z（手心朝 +Z）。 */
    private fun rightHand(
        indexTip: Vec3 = Vec3(0f, 0f, 0.09f),
        thumbTip: Vec3 = Vec3(0.03f, 0f, 0f),
        middleTip: Vec3 = Vec3(0f, 0f, 0.03f),
    ): HandPoints = HandPoints(
        wrist = Vec3(0f, 0f, 0f),
        palm = Vec3(0f, 0f, 0f),
        indexTip = indexTip,
        thumbTip = thumbTip,
        middleTip = middleTip,
        indexMetacarpal = Vec3(0.03f, 0.02f, 0f),
        littleMetacarpal = Vec3(-0.03f, 0.02f, 0f),
    )

    /** 左手是右手的镜像：食指根在 -X、小指根在 +X。 */
    private fun leftHand(): HandPoints = HandPoints(
        wrist = Vec3(0f, 0f, 0f),
        palm = Vec3(0f, 0f, 0f),
        indexTip = Vec3(0f, 0f, 0.09f),
        thumbTip = Vec3(-0.03f, 0f, 0f),
        middleTip = Vec3(0f, 0f, 0.03f),
        indexMetacarpal = Vec3(-0.03f, 0.02f, 0f),
        littleMetacarpal = Vec3(0.03f, 0.02f, 0f),
    )

    @Test
    fun pinchUsesThumbIndexDistanceThreshold() {
        assertTrue(HandGeometry.pinching(rightHand(thumbTip = Vec3(0.01f, 0f, 0.08f))))
        assertFalse(HandGeometry.pinching(rightHand(thumbTip = Vec3(0.10f, 0f, 0f))))
        // 指尖重合（退化）也算捏合：距离 0 小于阈值。
        assertTrue(HandGeometry.pinching(rightHand(thumbTip = Vec3(0f, 0f, 0.09f))))
    }

    @Test
    fun pointingRequiresExtendedIndexAndFoldedMiddle() {
        assertTrue(HandGeometry.pointing(rightHand()))
        // 食指收回：离掌心太近。
        assertFalse(HandGeometry.pointing(rightHand(indexTip = Vec3(0f, 0f, 0.04f))))
        // 中指也伸直：不是「指」而是「张手」。
        assertFalse(HandGeometry.pointing(rightHand(middleTip = Vec3(0f, 0f, 0.09f))))
    }

    @Test
    fun palmsCloseNeedsBothHandsWithinThreshold() {
        val a = Vec3(0f, 0f, 0f)
        assertTrue(HandGeometry.palmsClose(a, Vec3(0f, 0f, 0.2f)))
        assertFalse(HandGeometry.palmsClose(a, Vec3(0f, 0f, 0.3f)))
        assertFalse("单手不可判捧合", HandGeometry.palmsClose(a, null))
        assertFalse(HandGeometry.palmsClose(null, null))
    }

    @Test
    fun rightPalmFacesCameraWhenNormalPointsAtIt() {
        val camera = Vec3(0f, 0f, 1f)
        assertTrue(HandGeometry.palmFacingCamera(rightHand(), camera, isLeftHand = false))
        // 相机在背后：同一只手掌面朝 +Z，不应算朝相机。
        assertFalse(HandGeometry.palmFacingCamera(rightHand(), Vec3(0f, 0f, -1f), isLeftHand = false))
        // 相机在正侧方：夹角 90°，不算朝向。
        assertFalse(HandGeometry.palmFacingCamera(rightHand(), Vec3(1f, 0f, 0f), isLeftHand = false))
    }

    @Test
    fun leftHandUsesMirroredCrossOrderSoPalmSideStaysConsistent() {
        val camera = Vec3(0f, 0f, 1f)
        assertTrue(HandGeometry.palmFacingCamera(leftHand(), camera, isLeftHand = true))
        assertFalse(
            HandGeometry.palmFacingCamera(leftHand(), Vec3(0f, 0f, -1f), isLeftHand = true),
        )
        // 若误把左手当右手，符号翻转会判成不朝相机：这条钉住左右手分支真的不同。
        assertFalse(HandGeometry.palmFacingCamera(leftHand(), camera, isLeftHand = false))
    }

    @Test
    fun degenerateGeometryNeverClaimsAFacingPalm() {
        val collapsed = HandPoints(
            wrist = Vec3(0f, 0f, 0f),
            palm = Vec3(0f, 0f, 0f),
            indexTip = Vec3(0f, 0f, 0f),
            thumbTip = Vec3(0f, 0f, 0f),
            middleTip = Vec3(0f, 0f, 0f),
            indexMetacarpal = Vec3(0f, 0f, 0f),
            littleMetacarpal = Vec3(0f, 0f, 0f),
        )
        assertNull(HandGeometry.palmNormal(collapsed, isLeftHand = false))
        assertFalse(
            HandGeometry.palmFacingCamera(collapsed, Vec3(0f, 0f, 1f), isLeftHand = false),
        )
        // 相机与掌心重合也无法归一化，不猜方向。
        assertFalse(HandGeometry.palmFacingCamera(rightHand(), Vec3(0f, 0f, 0f), false))
    }

    @Test
    fun distanceIsEuclidean() {
        assertEquals(5f, HandGeometry.distance(Vec3(0f, 0f, 0f), Vec3(3f, 4f, 0f)), 1e-4f)
    }
}
