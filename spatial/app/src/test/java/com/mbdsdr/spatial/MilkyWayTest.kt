package com.mbdsdr.spatial

import com.mbdsdr.spatial.sky.MilkyWayParser
import com.mbdsdr.spatial.sky.MilkyWayPoint
import com.mbdsdr.spatial.sky.SkyTextureVariant
import com.mbdsdr.spatial.sky.milkywayVisibilityFactor
import com.mbdsdr.spatial.sky.projectMilkyWay
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.security.MessageDigest

class MilkyWayTest {
    private fun json(points: String, schema: String = "\"mbdsdr.mobile_milkyway_points.v1\"") =
        """{"meta":{"schema":$schema},"points":$points}"""

    @Test
    fun parserAcceptsFiniteBoundedPointsAndPreservesIntensity() {
        val state = MilkyWayParser.parse(json("[[0,0,0],[359.5,89.5,1],[123.4,-45.6,0.25]]"))
        assertTrue(state.available)
        assertEquals(3, state.points.size)
        assertEquals(0.25, state.points[2].intensity, 0.0)
        assertEquals(123.4, state.points[2].raDeg, 0.0)
    }

    @Test
    fun parserRejectsMalformedEmptyAndUnsupportedAssets() {
        val cases = listOf(
            "",
            "{bad json",
            "[]",
            json("[]"),
            json("[[0,0,1]]", "\"wrong\""),
            json("[[0,0,1]]", "{}"),
            json("[[0,0]]"),
            json("[[0,0,\"x\"]]"),
            json("[[360,0,1]]"),
            json("[[0,-91,1]]"),
            json("[[0,0,1.1]]"),
        )
        for (raw in cases) {
            val state = MilkyWayParser.parse(raw)
            assertFalse("should reject $raw", state.available)
            assertTrue("error must explain $raw", state.error.isNotBlank())
        }
    }

    @Test
    fun visibilityFadesOnlyBetweenCivilTwilightAndSunrise() {
        assertEquals(1f, milkywayVisibilityFactor(-18.0), 0f)
        assertEquals(1f, milkywayVisibilityFactor(-6.0), 0f)
        assertEquals(0.5f, milkywayVisibilityFactor(-3.0), 1e-6f)
        assertEquals(0f, milkywayVisibilityFactor(0.0), 0f)
        assertEquals(0f, milkywayVisibilityFactor(45.0), 0f)
        assertEquals(0f, milkywayVisibilityFactor(Double.NaN), 0f)
    }

    @Test
    fun projectionDropsBelowHorizonAndKeepsIntensityAligned() {
        val points = listOf(
            MilkyWayPoint(280.0, 0.0, 0.8),
            // 同一时刻与 280° 相差约 180°，南天深偏赤纬必然落在地平线下。
            MilkyWayPoint(100.0, -80.0, 1.0),
        )
        // 2000-01-01T12:00Z：GMST≈280.5°，RA 280° 恰在赤道站天顶附近。
        val projected = projectMilkyWay(points, 946_728_000L, 0.0, 0.0)
        assertEquals(1, projected.size)
        assertTrue(projected[0].altDeg > 80.0)
        assertEquals(0.8, projected[0].intensity, 0.0)
    }

    @Test
    fun packagedSkyTexturesExistAndMatchProvenance() {
        // 单测工作目录可能是模块目录（app/）或 Gradle 根（spatial/），两种都认。
        val skyDir = listOf(File("src/main/assets/sky"), File("app/src/main/assets/sky"))
            .firstOrNull { it.isDirectory } ?: File("src/main/assets/sky")
        val provenance = JsonParser.parseString(
            File(skyDir, "milkyway_provenance.json").readText(),
        ).asJsonObject.getAsJsonObject("meta")
        for (field in listOf("day_output_sha256", "night_output_sha256")) {
            // 日间图是 <variant>.png，夜间合成图是 <variant>_milkyway.png。
            val suffix = if (field.startsWith("night")) "_milkyway" else ""
            for ((variant, expected) in provenance.getAsJsonObject(field).entrySet()) {
                val file = File(skyDir, "$variant$suffix.png")
                assertTrue("missing packaged texture $variant", file.isFile)
                val digest = MessageDigest.getInstance("SHA-256").digest(file.readBytes())
                val actual = digest.joinToString("") { "%02x".format(it.toInt() and 0xff) }
                assertEquals("texture hash mismatch for $variant", expected.asString, actual)
            }
        }
    }

    @Test
    fun immersiveVariantNamesCoverEveryLayerCombination() {
        assertEquals("stars.png", SkyTextureVariant.name(false, false, false))
        assertEquals("stars_lines.png", SkyTextureVariant.name(true, false, false))
        assertEquals("stars_labels.png", SkyTextureVariant.name(false, true, false))
        assertEquals("stars_both.png", SkyTextureVariant.name(true, true, false))
        assertEquals("stars_milkyway.png", SkyTextureVariant.name(false, false, true))
        assertEquals("stars_lines_milkyway.png", SkyTextureVariant.name(true, false, true))
        assertEquals("stars_labels_milkyway.png", SkyTextureVariant.name(false, true, true))
        assertEquals("stars_both_milkyway.png", SkyTextureVariant.name(true, true, true))
    }
}
