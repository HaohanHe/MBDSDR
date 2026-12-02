package com.mbdsdr.spatial

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

class AndroidManifestTest {

    @Test
    fun grantsInternetAndCleartextForPrivateLanGateway() {
        val manifest = sequenceOf(
            File("src/main/AndroidManifest.xml"),
            File("app/src/main/AndroidManifest.xml"),
        ).first { it.isFile }
        val document = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(manifest)
        val permissions = document.getElementsByTagName("uses-permission")
        val internetGranted = (0 until permissions.length).any { index ->
            permissions.item(index).attributes.getNamedItem("android:name")?.nodeValue ==
                "android.permission.INTERNET"
        }
        assertTrue("网关需要 INTERNET 权限", internetGranted)

        val applications = document.getElementsByTagName("application")
        assertEquals(1, applications.length)
        val application = applications.item(0).attributes
        assertEquals(
            "true",
            application.getNamedItem("android:usesCleartextTraffic")?.nodeValue,
        )
    }

    @Test
    fun immersiveStageIsTheLauncherAndWorkbenchStaysDeclared() {
        val manifest = sequenceOf(
            File("src/main/AndroidManifest.xml"),
            File("app/src/main/AndroidManifest.xml"),
        ).first { it.isFile }
        val document = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(manifest)
        val activities = document.getElementsByTagName("activity")

        var activityLauncher: String? = null
        var stageId: String? = null
        var stageStyle: String? = null
        var workbenchDeclared = false
        for (i in 0 until activities.length) {
            val activity = activities.item(i)
            val name = activity.attributes.getNamedItem("android:name")?.nodeValue
            if (name == ".LaunchActivity") workbenchDeclared = true
            val children = activity.childNodes
            var isLauncher = false
            for (j in 0 until children.length) {
                val child = children.item(j)
                if (child.nodeName == "intent-filter") {
                    val categories = (child as org.w3c.dom.Element)
                        .getElementsByTagName("category")
                    for (k in 0 until categories.length) {
                        val value = categories.item(k).attributes
                            ?.getNamedItem("android:name")?.nodeValue
                        if (value == "android.intent.category.LAUNCHER") isLauncher = true
                    }
                }
                if (child.nodeName == "meta-data") {
                    val meta = child as org.w3c.dom.Element
                    when (meta.getAttribute("android:name")) {
                        "pico.spatial.stage.id" ->
                            stageId = meta.getAttribute("android:value")
                        "pico.spatial.stage.style" ->
                            stageStyle = meta.getAttribute("android:value")
                    }
                }
            }
            if (isLauncher) activityLauncher = name
        }

        // 启动入口不再是平面工作台：不能先给用户一个窗口。
        assertEquals(null, activityLauncher)
        assertTrue("工作台仍须声明，供 HUD 显式打开", workbenchDeclared)
        assertEquals("immersive-sky", stageId)
        // Mixed=1：默认进入即透视叠加；纯 VR 由 openStage(Full) 显式切。
        assertEquals("1", stageStyle)

        // 唯一启动入口是直通沉浸 Stage 的 alias，戴上去就是 360° 天球。
        val aliases = document.getElementsByTagName("activity-alias")
        val launcherAliases = mutableListOf<org.w3c.dom.Element>()
        for (i in 0 until aliases.length) {
            val alias = aliases.item(i) as org.w3c.dom.Element
            if (alias.getElementsByTagName("category").let { categories ->
                    (0 until categories.length).any {
                        categories.item(it).attributes?.getNamedItem("android:name")?.nodeValue ==
                            "android.intent.category.LAUNCHER"
                    }
                }
            ) launcherAliases.add(alias)
        }
        assertEquals(1, launcherAliases.size)
        val launcher = launcherAliases.single()
        assertEquals(".SkyDemoLauncher", launcher.getAttribute("android:name"))
        assertEquals(".ImmersiveActivity", launcher.getAttribute("android:targetActivity"))
        assertEquals("true", launcher.getAttribute("android:exported"))
    }
}
