package com.mbdsdr.spatial

import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.junit.runners.Parameterized

/** Tripo 生成件（assets/models/tripo）的结构、预算与 provenance 契约。 */
@RunWith(Parameterized::class)
class TripoModelAssetTest(private val assetName: String) {
    @Test
    fun glbIsSmallSelfContainedAndWithinBudget() {
        val model = locate(assetName, ".glb")
        val bytes = model.readBytes()
        assertTrue("$assetName must be smaller than 1 MiB", bytes.size in 1 until MAX_BYTES)
        val document = parseGlb(bytes)

        assertFalse("$assetName must not reference an external buffer",
            document.getAsJsonArray("buffers").any { it.asJsonObject.has("uri") })
        document.getAsJsonArray("images")?.forEach { image ->
            assertFalse("$assetName must not reference an external image", image.asJsonObject.has("uri"))
        }
        assertTrue("$assetName must contain at least one embedded image",
            (document.getAsJsonArray("images")?.size() ?: 0) > 0)

        val triangles = countTriangles(document)
        assertTrue("$assetName must contain triangles", triangles > 0)
        assertTrue("$assetName exceeds the demo triangle budget: $triangles", triangles <= 8000)

        val bounds = positionBounds(document)
        assertTrue("$assetName POSITION bounds must be finite", bounds.all(Double::isFinite))
        assertTrue("$assetName POSITION min must not exceed max",
            bounds[0] <= bounds[3] && bounds[1] <= bounds[4] && bounds[2] <= bounds[5])
        // Tripo 导出件以自身中心为原点（不落地）：预览代码显式摆放，不靠资产自带地面。
        val maxSpan = maxOf(bounds[3] - bounds[0], bounds[4] - bounds[1], bounds[5] - bounds[2])
        assertTrue("$assetName has an implausible size: $maxSpan m", maxSpan in 0.05..3.0)
    }

    @Test
    fun provenanceMatchesHashGeometryAndTripoSource() {
        val model = locate(assetName, ".glb")
        val provenance = locate(assetName, ".provenance.json")
        val bytes = model.readBytes()
        val record = JsonParser.parseString(provenance.readText(Charsets.UTF_8)).asJsonObject
        val document = parseGlb(bytes)

        assertEquals("$assetName provenance name", assetName, requiredString(record, "name"))
        assertEquals("$assetName provenance file", "$assetName.glb", requiredString(record, "file"))
        val digest = MessageDigest.getInstance("SHA-256").digest(bytes)
            .joinToString("") { "%02x".format(it) }
        assertEquals("$assetName provenance sha256", digest, requiredString(record, "sha256"))
        assertEquals("$assetName provenance bytes", bytes.size.toLong(), requiredLong(record, "bytes"))
        assertEquals("$assetName provenance triangles", countTriangles(document).toLong(),
            requiredLong(record, "triangles"))

        val source = record.getAsJsonObject("source")
        assertEquals("$assetName source generator", "Tripo", requiredString(source, "generator"))
        assertTrue("$assetName source task id", requiredString(source, "task_id").isNotBlank())
        assertTrue("$assetName source credits",
            requiredLong(source, "credits_consumed") > 0)
        val license = requiredString(record, "license_status")
        assertTrue("$assetName license must flag Tripo terms review",
            license.contains("Tripo", ignoreCase = true) &&
                license.contains("review", ignoreCase = true))
        val usage = requiredString(record, "usage")
        assertTrue("$assetName usage must flag demo/schematic boundary",
            listOf("demo", "schematic").any { usage.contains(it, ignoreCase = true) } &&
                usage.contains("not", ignoreCase = true) &&
                listOf("measurement", "calibrated").any { usage.contains(it, ignoreCase = true) })
        val components = record.getAsJsonArray("components")
        assertTrue("$assetName provenance components must not be empty", components.size() > 0)
    }

    private data class Glb(val document: JsonObject)

    private fun parseGlb(bytes: ByteArray): JsonObject {
        assertTrue("$assetName GLB header is truncated", bytes.size >= 20)
        val header = ByteBuffer.wrap(bytes, 0, 12).order(ByteOrder.LITTLE_ENDIAN)
        assertEquals("$assetName GLB magic", 0x46546C67, header.int)
        assertEquals("$assetName GLB version", 2, header.int)
        assertEquals("$assetName declared GLB length", bytes.size, header.int)
        val chunkHeader = ByteBuffer.wrap(bytes, 12, 8).order(ByteOrder.LITTLE_ENDIAN)
        val jsonLength = chunkHeader.int
        assertEquals("$assetName first chunk must be JSON", 0x4E4F534A, chunkHeader.int)
        assertTrue("$assetName JSON chunk length is invalid", jsonLength > 0 && jsonLength % 4 == 0)
        val json = bytes.copyOfRange(20, 20 + jsonLength).toString(Charsets.UTF_8).trimEnd('\u0000', ' ')
        val document = JsonParser.parseString(json).asJsonObject
        assertEquals("$assetName glTF version", "2.0", document.getAsJsonObject("asset").get("version").asString)
        return document
    }

    private fun countTriangles(document: JsonObject): Int {
        val accessors = document.getAsJsonArray("accessors")
        var triangles = 0
        document.getAsJsonArray("meshes").forEach { meshElement ->
            meshElement.asJsonObject.getAsJsonArray("primitives").forEach { primitiveElement ->
                val primitive = primitiveElement.asJsonObject
                if (primitive.has("indices") && !primitive.get("indices").isJsonNull) {
                    val indices = accessors.get(primitive.get("indices").asInt).asJsonObject
                    val indexCount = indices.get("count").asInt
                    assertTrue("$assetName index count is not whole triangles", indexCount > 0 && indexCount % 3 == 0)
                    triangles += indexCount / 3
                }
            }
        }
        return triangles
    }

    private fun positionBounds(document: JsonObject): DoubleArray {
        val accessors = document.getAsJsonArray("accessors")
        val bounds = doubleArrayOf(Double.POSITIVE_INFINITY, Double.POSITIVE_INFINITY,
            Double.POSITIVE_INFINITY, Double.NEGATIVE_INFINITY, Double.NEGATIVE_INFINITY,
            Double.NEGATIVE_INFINITY)
        val positionIndices = document.getAsJsonArray("meshes")
            .flatMap { it.asJsonObject.getAsJsonArray("primitives") }
            .map { it.asJsonObject.getAsJsonObject("attributes").get("POSITION").asInt }
            .toSet()
        positionIndices.forEach { index ->
            val accessor = accessors[index].asJsonObject
            val min = accessor.getAsJsonArray("min")
            val max = accessor.getAsJsonArray("max")
            for (axis in 0..2) {
                bounds[axis] = minOf(bounds[axis], min[axis].asDouble)
                bounds[axis + 3] = maxOf(bounds[axis + 3], max[axis].asDouble)
            }
        }
        return bounds
    }

    private fun requiredString(record: JsonObject, key: String): String =
        record.get(key)?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }
            ?.asString?.takeIf(String::isNotBlank)
            ?: error("$assetName provenance requires non-blank '$key'")

    private fun requiredLong(record: JsonObject, key: String): Long =
        record.get(key)?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isNumber }?.asLong
            ?: error("$assetName provenance requires numeric '$key'")

    private fun locate(baseName: String, extension: String): File {
        val fileName = "$baseName$extension"
        return sequenceOf(
            File("app/src/main/assets/models/tripo", fileName),
            File("src/main/assets/models/tripo", fileName),
        ).firstOrNull(File::isFile) ?: error("Missing Tripo asset: $fileName")
    }

    companion object {
        private const val MAX_BYTES = 1024 * 1024

        @JvmStatic
        @Parameterized.Parameters(name = "{0}")
        fun assets(): List<Array<Any>> = listOf(
            arrayOf("pluto-sdr"),
            arrayOf("dipole-antenna"),
            arrayOf("gnss-antenna"),
            arrayOf("sdr-host"),
        )
    }
}
