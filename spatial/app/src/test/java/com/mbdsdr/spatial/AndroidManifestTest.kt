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
        val stageMeta = mutableListOf<Map<String, String>>()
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
                        "pico.spatial.stage.style",
                        "pico.spatial.stage.immersion",
                        "pico.spatial.stage.immersion_min",
                        "pico.spatial.stage.immersion_max" -> stageMeta += mapOf(
                            "activity" to (name ?: ""),
                            "name" to meta.getAttribute("android:name"),
                            "value" to meta.getAttribute("android:value"),
                        )
                    }
                }
            }
            if (isLauncher) activityLauncher = name
        }

        // 启动入口不再是平面工作台：不能先给用户一个窗口。
        assertEquals(null, activityLauncher)
        assertTrue("工作台仍须声明，供 HUD 显式打开", workbenchDeclared)
        assertEquals("immersive-sky", stageId)
        // 官方契约：2=Progressive；3=Full。默认 Stage 若声明为 Full，
        // 后续 openStage 无法热改样式，皇冠的现实/星空混合会失效。
        val immersiveActivities = setOf(".ImmersiveActivity", ".LaunchActivity")
        for (activityName in immersiveActivities) {
            val meta = stageMeta.filter { it["activity"] == activityName }
            fun value(name: String): String =
                requireNotNull(meta.single { it["name"] == name }["value"])
            assertEquals("$activityName 必须为 Progressive", "2", value("pico.spatial.stage.style"))
            val default = value("pico.spatial.stage.immersion").toInt()
            val min = value("pico.spatial.stage.immersion_min").toInt()
            val max = value("pico.spatial.stage.immersion_max").toInt()
            assertTrue("最低沉浸度不能为 0，否则虚拟实体全部消失", min > 0)
            assertTrue("默认值必须落在皇冠可调范围内", default in min..max)
            assertEquals(100, max)
        }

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

    @Test
    fun declaresOptionalUsbHostWithoutAttachAutoLaunchFilter() {
        val manifest = sequenceOf(
            File("src/main/AndroidManifest.xml"),
            File("app/src/main/AndroidManifest.xml"),
        ).first { it.isFile }
        val document = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(manifest)

        val features = document.getElementsByTagName("uses-feature")
        var usbHost: org.w3c.dom.Element? = null
        for (i in 0 until features.length) {
            val element = features.item(i) as org.w3c.dom.Element
            if (element.getAttribute("android:name") == "android.hardware.usb.host") {
                usbHost = element
            }
        }
        assertTrue("必须声明可选 USB host 能力", usbHost != null)
        assertEquals("false", usbHost!!.getAttribute("android:required"))

        // 热插拔不走 intent-filter 自动拉起 Activity：那会在演示中重启界面、打断剧本。
        val actions = document.getElementsByTagName("action")
        for (i in 0 until actions.length) {
            val name = actions.item(i).attributes?.getNamedItem("android:name")?.nodeValue
            assertTrue(
                "不得声明 USB_DEVICE_ATTACHED 自动拉起",
                name != "android.hardware.usb.action.USB_DEVICE_ATTACHED",
            )
        }
    }
}
