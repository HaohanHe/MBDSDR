package com.mbdsdr.spatial

import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * release 包的 R8 契约。
 *
 * Gson 按字段名读写 JSON；模型里很多字段没有 @SerializedName（schema、kind、utc…）。
 * 一旦 R8 重命名这些字段，release 包会在启动加载内置观测包时直接 NPE
 * （实测：BundleParser.parse → Bundle.kt:155）。debug 包不混淆，测不出来，
 * 所以这里用静态规则守住这条线，避免以后有人把 keep 规则删掉。
 */
class ProguardRulesTest {

    private fun rules(): String = sequenceOf(
        File("app/proguard-rules.pro"),
        File("proguard-rules.pro"),
    ).first { it.isFile }.readText()

    @Test
    fun keepsGsonModelFieldNames() {
        val text = rules()
        for (pkg in listOf("data", "task", "sdr", "net", "pointing")) {
            assertTrue(
                "Gson 模型字段名必须保留：com.mbdsdr.spatial.$pkg",
                text.contains("-keepclassmembers class com.mbdsdr.spatial.$pkg.** { <fields>; }"),
            )
        }
    }

    @Test
    fun keepsGenericSignatureAndAnnotations() {
        val text = rules()
        assertTrue("Gson 需要泛型签名", text.contains("-keepattributes Signature"))
        assertTrue("Gson 需要保留注解", text.contains("*Annotation*"))
    }
}
