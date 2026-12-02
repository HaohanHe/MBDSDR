package com.mbdsdr.spatial

import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.junit.runners.Parameterized

/** Structural and provenance contract for the locally generated hardware demo assets. */
@RunWith(Parameterized::class)
class HardwareModelAssetTest(
    private val assetName: String,
    private val expectedComponents: List<List<String>>,
) {
    @Test
    fun glbIsSmallSelfContainedGroundedAndWithinTriangleBudget() {
        val model = locate(assetName, ".glb")
        val bytes = model.readBytes()
        assertTrue("$assetName must be smaller than 1 MiB", bytes.size in 1 until MAX_BYTES)

        val glb = parseGlb(bytes)
        assertSelfContained(glb.document, glb.binChunkLength)
        val bounds = positionBounds(glb.document)
        assertTrue("$assetName POSITION bounds must be finite", bounds.all(Double::isFinite))
        assertTrue("$assetName POSITION minimums must not exceed maximums", bounds[0] <= bounds[3] &&
            bounds[1] <= bounds[4] && bounds[2] <= bounds[5])
        assertEquals("$assetName must stand on Y=0", 0.0, bounds[1], 0.02)
        val height = bounds[4] - bounds[1]
        assertTrue("$assetName has an implausible demo height: $height m", height in 0.05..10.0)

        val triangles = countTriangles(glb.document)
        assertTrue("$assetName must contain triangles", triangles > 0)
        assertTrue("$assetName exceeds the demo triangle budget: $triangles", triangles <= 8000)

        val nodeNames = glb.document.getAsJsonArray("nodes")
            .map { it.asJsonObject.get("name")?.takeUnless { it.isJsonNull }?.asString }
            .filterNotNull()
            .toSet()
        expectedComponents.forEach { alternatives ->
            assertTrue("$assetName is missing named node for component $alternatives",
                alternatives.any(nodeNames::contains))
        }
    }

    @Test
    fun provenanceMatchesGeometryIdentityComponentsAndUsage() {
        val model = locate(assetName, ".glb")
        val provenance = locate(assetName, ".provenance.json")
        val bytes = model.readBytes()
        val record = JsonParser.parseString(provenance.readText(Charsets.UTF_8)).asJsonObject
        val document = parseGlb(bytes).document

        assertEquals("$assetName provenance name", assetName, requiredString(record, "name"))
        if (record.has("file")) {
            assertEquals("$assetName provenance file", "$assetName.glb", requiredString(record, "file"))
        }
        val digest = MessageDigest.getInstance("SHA-256").digest(bytes)
            .joinToString("") { "%02x".format(it) }
        assertEquals("$assetName provenance sha256", digest, requiredString(record, "sha256"))
        assertEquals("$assetName provenance bytes", bytes.size.toLong(), requiredLong(record, "bytes"))
        assertEquals("$assetName provenance triangles", countTriangles(document).toLong(), requiredLong(record, "triangles"))

        val components = record.getAsJsonArray("components")
            .map { component ->
                if (component.isJsonPrimitive && component.asJsonPrimitive.isString) {
                    component.asString
                } else {
                    component.asJsonObject.get("name").asString
                }
            }
            .toSet()
        assertTrue("$assetName provenance components must not be empty", components.isNotEmpty())
        expectedComponents.forEach { alternatives ->
            assertTrue("$assetName provenance is missing component $alternatives",
                alternatives.any(components::contains))
        }

        val license = requiredString(record, "license_status")
        assertTrue("$assetName license status must identify local generation and third-party status",
            license.contains("local", ignoreCase = true) &&
                license.contains("generat", ignoreCase = true) &&
                license.contains("third-party", ignoreCase = true))
        val usage = requiredString(record, "usage")
        assertTrue("$assetName usage must identify a demo schematic and disclaim measurement truth",
            listOf("demo", "schematic").any(usage::contains) &&
                usage.contains("not", ignoreCase = true) &&
                listOf("measurement", "measured", "calibration").any(usage::contains))
        val coordinates = requiredString(record, "coordinate_system")
        assertTrue("$assetName coordinate system must declare Y-up meters and a grounded origin",
            Regex("y\\s*-?\\s*up", RegexOption.IGNORE_CASE).containsMatchIn(coordinates) &&
                coordinates.contains("meter", ignoreCase = true) &&
                listOf("ground", "base", "origin").any(coordinates::contains))
    }

    @Test
    fun hardwareCatalogNamesMatchExpectedAssetsWhenAvailable() {
        val availableCatalogClass = runCatching {
            Class.forName("com.mbdsdr.spatial.ui.HardwareModelCatalog")
        }.getOrNull()
        assumeTrue("HardwareModelCatalog is not available yet; catalog check pending", availableCatalogClass != null)
        val catalogClass = availableCatalogClass!!
        val instance = runCatching { catalogClass.getField("INSTANCE").get(null) }.getOrNull()
        val catalog = listOf("all", "models")
            .flatMap { property ->
                listOf(
                    runCatching {
                        val getter = catalogClass.getMethod("get" + property.replaceFirstChar(Char::titlecase))
                        getter.invoke(instance)
                    },
                    runCatching {
                        val field = catalogClass.getDeclaredField(property)
                        field.isAccessible = true
                        field.get(instance)
                    },
                )
            }
            .firstNotNullOf { it.getOrNull() }
        val entries = when (catalog) {
            is Collection<*> -> catalog.toList()
            is Array<*> -> catalog.toList()
            else -> error("HardwareModelCatalog asset list must be a collection or array")
        }
        val assetNames = entries.map { entry ->
            when (entry) {
                is String -> entry
                else -> listOf("getAssetName", "getFileName", "getId", "getAssetPath")
                    .firstNotNullOf { getter ->
                        runCatching {
                            entry!!.javaClass.methods.firstOrNull {
                                it.name == getter && it.parameterCount == 0
                            }?.invoke(entry) as? String
                        }.getOrNull()
                    }?.let { if (it.endsWith(".glb")) it.removeSuffix(".glb").substringAfterLast('/') else it }
                    ?: error("HardwareModelCatalog entry must expose its asset name: $entry")
            }
        }
        assertEquals(EXPECTED_ASSETS.toSet(), assetNames.toSet())
        assertEquals("HardwareModelCatalog.all must contain each demo exactly once",
            EXPECTED_ASSETS.size, assetNames.size)
    }

    private data class Glb(val document: JsonObject, val binChunkLength: Int)

    private fun parseGlb(bytes: ByteArray): Glb {
        assertTrue("$assetName GLB header is truncated", bytes.size >= 20)
        val header = ByteBuffer.wrap(bytes, 0, 12).order(ByteOrder.LITTLE_ENDIAN)
        assertEquals("$assetName GLB magic", 0x46546C67, header.int)
        assertEquals("$assetName GLB version", 2, header.int)
        assertEquals("$assetName declared GLB length", bytes.size, header.int)

        val chunkHeader = ByteBuffer.wrap(bytes, 12, 8).order(ByteOrder.LITTLE_ENDIAN)
        val jsonLength = chunkHeader.int
        val jsonType = chunkHeader.int
        assertEquals("$assetName first chunk must be JSON", 0x4E4F534A, jsonType)
        assertTrue("$assetName JSON chunk length is invalid", jsonLength > 0 && jsonLength % 4 == 0)
        assertTrue("$assetName JSON chunk exceeds file", 20L + jsonLength <= bytes.size)
        val json = bytes.copyOfRange(20, 20 + jsonLength).toString(Charsets.UTF_8).trimEnd('\u0000', ' ')
        val document = JsonParser.parseString(json).asJsonObject
        assertEquals("$assetName glTF version", "2.0", document.getAsJsonObject("asset").get("version").asString)

        var offset = 20 + jsonLength
        var binChunkLength = 0
        while (offset < bytes.size) {
            assertTrue("$assetName chunk header is truncated", bytes.size - offset >= 8)
            val chunk = ByteBuffer.wrap(bytes, offset, 8).order(ByteOrder.LITTLE_ENDIAN)
            val length = chunk.int
            val type = chunk.int
            assertTrue("$assetName chunk length is invalid", length >= 0 && length % 4 == 0)
            assertTrue("$assetName chunk exceeds file", offset.toLong() + 8L + length <= bytes.size)
            if (type == 0x004E4942) {
                assertTrue("$assetName has duplicate BIN chunks", binChunkLength == 0)
                binChunkLength = length
            }
            offset += 8 + length
        }
        assertEquals("$assetName GLB contains an unsupported chunk", setOf(0x4E4F534A, 0x004E4942),
            buildSet {
                var cursor = 12
                while (cursor < bytes.size) {
                    val type = ByteBuffer.wrap(bytes, cursor + 4, 4).order(ByteOrder.LITTLE_ENDIAN).int
                    add(type)
                    cursor += 8 + ByteBuffer.wrap(bytes, cursor, 4).order(ByteOrder.LITTLE_ENDIAN).int
                }
            })
        return Glb(document, binChunkLength)
    }

    private fun assertSelfContained(document: JsonObject, binChunkLength: Int) {
        listOf("buffers", "images").forEach { key ->
            document.getAsJsonArray(key)?.forEach { element ->
                val resource = element.asJsonObject
                if (resource.has("uri")) {
                    val uri = resource.get("uri")
                    assertTrue("$assetName has an external $key URI", uri.isJsonPrimitive &&
                        uri.asJsonPrimitive.isString && uri.asString.startsWith("data:"))
                }
            }
        }
        val buffers = document.getAsJsonArray("buffers")
        assertTrue("$assetName must have an embedded buffer", buffers != null && buffers.size() == 1)
        val bufferLength = buffers[0].asJsonObject.get("byteLength").asInt
        assertTrue("$assetName embedded BIN chunk is too small", bufferLength in 1..binChunkLength)
    }

    private fun positionBounds(document: JsonObject): DoubleArray {
        val accessors = document.getAsJsonArray("accessors")
        val positionIndices = document.getAsJsonArray("meshes")
            .flatMap { it.asJsonObject.getAsJsonArray("primitives") }
            .map { it.asJsonObject.getAsJsonObject("attributes").get("POSITION").asInt }
            .toSet()
        val bounds = doubleArrayOf(Double.POSITIVE_INFINITY, Double.POSITIVE_INFINITY,
            Double.POSITIVE_INFINITY, Double.NEGATIVE_INFINITY, Double.NEGATIVE_INFINITY,
            Double.NEGATIVE_INFINITY)
        positionIndices.forEach { positionIndex ->
            val accessor = accessors[positionIndex].asJsonObject
            run {
                assertEquals("$assetName POSITION accessor semantic", "VEC3", accessor.get("type").asString)
                assertEquals("$assetName POSITION accessor type", 5126,
                    accessor.get("componentType").asInt)
                assertTrue("$assetName POSITION accessor is empty", accessor.get("count").asInt > 0)
                val min = accessor.getAsJsonArray("min")
                val max = accessor.getAsJsonArray("max")
                assertEquals("$assetName POSITION min dimensions", 3, min.size())
                assertEquals("$assetName POSITION max dimensions", 3, max.size())
                for (axis in 0..2) {
                    val low = min[axis].asDouble
                    val high = max[axis].asDouble
                    assertTrue("$assetName POSITION min/max must be finite", low.isFinite() && high.isFinite())
                    assertTrue("$assetName POSITION min exceeds max", low <= high)
                    bounds[axis] = minOf(bounds[axis], low)
                    bounds[axis + 3] = maxOf(bounds[axis + 3], high)
                }
            }
        }
        assertTrue("$assetName must contain a POSITION accessor", positionIndices.isNotEmpty())
        return bounds
    }

    private fun countTriangles(document: JsonObject): Int {
        val accessors = document.getAsJsonArray("accessors")
        var triangles = 0
        document.getAsJsonArray("meshes").forEach { meshElement ->
            meshElement.asJsonObject.getAsJsonArray("primitives").forEach { primitiveElement ->
                val primitive = primitiveElement.asJsonObject
                assertEquals("$assetName primitive must be triangles", 4,
                    primitive.get("mode")?.asInt ?: 4)
                val indices = accessors[primitive.get("indices").asInt].asJsonObject
                assertEquals("$assetName index accessor must be SCALAR", "SCALAR", indices.get("type").asString)
                assertTrue("$assetName index component type is invalid",
                    indices.get("componentType").asInt in setOf(5121, 5123, 5125))
                val indexCount = indices.get("count").asInt
                assertTrue("$assetName index count is not a whole number of triangles", indexCount > 0 && indexCount % 3 == 0)
                triangles += indexCount / 3
            }
        }
        return triangles
    }

    private fun requiredString(record: JsonObject, key: String): String =
        record.get(key)?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }
            ?.asString?.takeIf(String::isNotBlank)
            ?: error("$assetName provenance requires non-blank string '$key'")

    private fun requiredLong(record: JsonObject, key: String): Long =
        record.get(key)?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isNumber }?.asLong
            ?: error("$assetName provenance requires numeric '$key'")

    private fun locate(baseName: String, extension: String): File {
        val fileName = "$baseName$extension"
        return sequenceOf(
            File("app/src/main/assets/models", fileName),
            File("src/main/assets/models", fileName),
        ).firstOrNull(File::isFile) ?: error("Missing required hardware asset: $fileName")
    }

    companion object {
        private const val MAX_BYTES = 1024 * 1024
        private val EXPECTED_ASSETS = listOf(
            "astronomical-telescope", "yagi-antenna", "radio-station",
            "phone", "parabolic-antenna", "radio-telescope",
        )

        @JvmStatic
        @Parameterized.Parameters(name = "{0}")
        fun assets(): List<Array<Any>> = listOf(
            arrayOf("astronomical-telescope", listOf(
                listOf("objective", "objective-lens", "objective-cell"),
                listOf("tripod", "tripod-hub", "tripod-leg-1"),
            )),
            arrayOf("yagi-antenna", listOf(
                listOf("boom"), listOf("reflector"),
                listOf("driven", "driven-element-left"), listOf("director", "director-1"),
            )),
            arrayOf("radio-station", listOf(
                listOf("transceiver"), listOf("microphone", "microphone-capsule"),
            )),
            arrayOf("phone", listOf(
                listOf("display"), listOf("camera", "front-camera", "rear-camera-1-lens"),
            )),
            arrayOf("parabolic-antenna", listOf(
                listOf("dish", "paraboloid-reflector", "reflector-rim"), listOf("feed", "feed-horn"),
            )),
            arrayOf("radio-telescope", listOf(
                listOf("reflector", "primary-reflector", "reflector-rim"),
                listOf("subreflector"), listOf("mount", "azimuth-foundation", "altaz-tower"),
            )),
        )
    }
}
