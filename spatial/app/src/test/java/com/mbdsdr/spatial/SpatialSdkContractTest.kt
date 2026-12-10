package com.mbdsdr.spatial

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** 无网络静态门禁：依赖、Manifest 权限、文档准确链接与诚实拒绝。 */
class SpatialSdkContractTest {
    @Test fun senseDependencyAndAnchorPermissionAreDeclared() {
        val catalog = File("gradle/libs.versions.toml").readText()
        assertTrue(catalog.contains("com.pico.spatial.sense"))
        assertTrue(catalog.contains("name = \"sense\", version = \"6.2.8\""))
        assertTrue(File("app/build.gradle.kts").readText().contains("implementation(libs.spatial.sense)"))
        assertTrue(File("app/src/main/AndroidManifest.xml").readText()
            .contains("com.picovr.permission.SPATIAL_ANCHOR"))
    }

    @Test fun referenceContainsAllOfficialLinks() {
        val doc = File("docs/pico-spatial-reference.md").readText()
        listOf(
            "https://developer-cn.picoxr.com/document/spatial-sdk/spatial-anchor/",
            "https://developer-cn.picoxr.com/spatial-api/6.2.8/sensepack/sense/com.pico.spatial.sense.world/-world-tracking-manager/index.html",
            "https://developer-cn.picoxr.com/document/spatial-sdk/hmd-tracking/",
            "https://developer-cn.picoxr.com/document/spatial-sdk/controller-tracking/",
            "https://developer-cn.picoxr.com/document/spatial-sdk/hand-tracking/",
            "https://developer-cn.picoxr.com/document/spatial-sdk/spatialml-scenario-tutorial-style-camera/",
        ).forEach { assertTrue("缺少链接 $it", doc.contains(it)) }
    }

    @Test fun productionAnchorBridgeUsesVerifiedSdkCallsInsteadOfReflectionGuessing() {
        val source = File("app/src/main/java/com/mbdsdr/spatial/anchor/WorldAnchorManager.kt").readText()
        assertTrue(source.contains("WorldTrackingManager.createAnchor(position, rotation.toEulerAngles()"))
        assertTrue(source.contains("WorldTrackingManager.loadAnchor(arrayOf(uuid))"))
        assertTrue(source.contains("WorldTrackingManager.removeAnchor(uuid)"))
        assertTrue(source.contains("WorldTrackingManager.subscribeAnchorUpdate("))
        assertTrue(!source.contains("getMethod(\"createAnchor\")"))
        assertTrue(!source.contains("loadAnchor\", arrayOf(uuid, uuid.toString())"))
    }

    @Test fun passActionResolvesToPresetOnlyAndRequiresManualConfirmation() {
        val source = File("app/src/main/java/com/mbdsdr/spatial/Main.kt").readText()
        assertTrue(source.contains("HeadsetCommandProtocol.ACTION_START_PASS ->"))
        assertTrue(source.contains("PassCommand.resolve("))
        // 只预填/对准，不自动开始接收、不自动解调。
        assertTrue(source.contains("\"preset_only\" to true"))
        assertTrue(source.contains("\"started\" to false"))
        assertTrue(source.contains("\"confirmation_required\" to true"))
        assertTrue(!source.contains("rejected(\"not_implemented\""))
        val helper = File("app/src/main/java/com/mbdsdr/spatial/net/PassCommand.kt").readText()
        assertTrue(helper.contains("DEFAULT_AOS_ALT_DEG"))
        assertTrue(helper.contains("pass_ambiguous"))
        assertTrue(helper.contains("passes_stale"))
    }
}
