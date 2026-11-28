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
}
