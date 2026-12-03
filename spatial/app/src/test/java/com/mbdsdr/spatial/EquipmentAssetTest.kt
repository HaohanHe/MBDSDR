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

/** 第一批新设备的 GLB 结构、预算与 provenance 契约。 */
@RunWith(Parameterized::class)
class EquipmentAssetTest(
    private val assetName: String,
    private val triangleBudget: Int,
    private val expectedGroups: List<String>,
    private val expectedComponents: List<String>,
    private val centered: Boolean,
) {
    @Test
    fun glbIsSelfContainedWithinBudgetAndUsesOnePrimitivePerJointGroup() {
        val model = locate(assetName, ".glb")
        val bytes = model.readBytes()
        assertTrue("$assetName must be smaller than 1 MiB", bytes.size in 1 until MAX_BYTES)

        val glb = parseGlb(bytes)
        val document = glb.document
        assertSelfContained(document)
        assertEquals("$assetName glTF version", "2.0",
            document.getAsJsonObject("asset").get("version").asString)
        assertTrue("$assetName material budget", document.getAsJsonArray("materials").size() <= 3)

        val nodes = document.getAsJsonArray("nodes")
        val nodeNames = nodes.map {
            it.asJsonObject.get("name")?.takeUnless { name -> name.isJsonNull }?.asString
        }
        expectedGroups.forEach { group ->
            assertTrue("$assetName missing joint/group node $group", nodeNames.contains(group))
        }
        val meshes = document.getAsJsonArray("meshes")
        assertEquals("$assetName must have one mesh per kinematic group",
            expectedGroups.size, meshes.size())

        var triangles = 0
        var primitives = 0
        meshes.forEach { meshElement ->
            val primitivesArray = meshElement.asJsonObject.getAsJsonArray("primitives")
            assertEquals("每组合并成一个 primitive", 1, primitivesArray.size())
            val primitive = primitivesArray.get(0).asJsonObject
            primitives += 1
            assertEquals("$assetName primitive must be triangles", 4, primitive.get("mode").asInt)
            val attributes = primitive.getAsJsonObject("attributes")
            assertTrue("$assetName 必须带 COLOR_0 顶点色", attributes.has("COLOR_0"))
            assertTrue(attributes.has("POSITION"))
            assertTrue(attributes.has("NORMAL"))
            val indexAccessor = document.getAsJsonArray("accessors").get(primitive.get("indices").asInt).asJsonObject
            val indexCount = indexAccessor.get("count").asInt
            assertTrue("$assetName index count must be whole triangles", indexCount > 0 && indexCount % 3 == 0)
            triangles += indexCount / 3
        }
        assertTrue("$assetName has no triangles", triangles > 0)
        assertTrue("$assetName exceeds triangle budget $triangleBudget: $triangles",
            triangles <= triangleBudget)
        assertEquals("$assetName must contain exactly ${expectedGroups.size} primitives",
            expectedGroups.size, primitives)

        val bounds = worldPositionBounds(document)
        assertTrue("$assetName POSITION bounds must be finite", bounds.all(Double::isFinite))
        if (centered) {
            assertTrue("$assetName 卫星原点应在本体内部", bounds[1] < 0.0 && bounds[4] > 0.0)
        } else {
            assertEquals("$assetName 必须落地在 Y=0", 0.0, bounds[1], 1e-4)
        }
        assertTrue("$assetName 高度不合理", bounds[4] - bounds[1] in 0.05..6.0)

        val provenance = JsonParser.parseString(locate(assetName, ".provenance.json").readText()).asJsonObject
        val components = provenance.getAsJsonArray("components").map { it.asString }.toSet()
        expectedComponents.forEach { component ->
            assertTrue("$assetName provenance 缺少部件 $component", components.contains(component))
        }
        assertEquals("$assetName 顶点色标记", true,
            provenance.getAsJsonObject("validation").get("vertex_colors").asBoolean)
    }

    @Test
    fun provenanceMatchesGeometryBudgetAndHonestyBoundary() {
        val model = locate(assetName, ".glb")
        val provenanceFile = locate(assetName, ".provenance.json")
        val bytes = model.readBytes()
        val record = JsonParser.parseString(provenanceFile.readText(Charsets.UTF_8)).asJsonObject
        val document = parseGlb(bytes).document

        assertEquals("$assetName provenance name", assetName, requiredString(record, "name"))
        assertEquals("$assetName provenance file", "$assetName.glb", requiredString(record, "file"))
        val digest = MessageDigest.getInstance("SHA-256").digest(bytes)
            .joinToString("") { "%02x".format(it) }
        assertEquals("$assetName provenance sha256", digest, requiredString(record, "sha256"))
        assertEquals("$assetName provenance bytes", bytes.size.toLong(), requiredLong(record, "bytes"))
        assertEquals("$assetName provenance triangles", countTriangles(document).toLong(),
            requiredLong(record, "triangles"))
        assertEquals("$assetName provenance groups", expectedGroups.toSet(),
            record.getAsJsonArray("groups").map { it.asString }.toSet())

        val license = requiredString(record, "license_status")
        assertTrue("$assetName license 必须说明本地生成、无第三方资产",
            license.contains("local", ignoreCase = true) &&
                license.contains("generat", ignoreCase = true) &&
                license.contains("third-party", ignoreCase = true))
        val usage = requiredString(record, "usage")
        assertTrue("$assetName usage 必须声明示意且不用于测量",
            usage.contains("schematic", ignoreCase = true) &&
                usage.contains("not", ignoreCase = true) &&
                usage.contains("measurement", ignoreCase = true))
        val coordinates = requiredString(record, "coordinate_system")
        assertTrue("$assetName 坐标系必须写清 Y-up、米、+Z 指向",
            coordinates.contains("Y up", ignoreCase = true) &&
                coordinates.contains("meter", ignoreCase = true) &&
                coordinates.contains("+Z", ignoreCase = true) &&
                coordinates.contains("base", ignoreCase = true))
    }

    private fun locate(baseName: String, extension: String): File {
        val fileName = "$baseName$extension"
        return sequenceOf(
            File("app/src/main/assets/models/equipment", fileName),
            File("src/main/assets/models/equipment", fileName),
        ).firstOrNull(File::isFile) ?: error("Missing equipment asset: $fileName")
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
        assertEquals("$assetName first chunk must be JSON", 0x4E4F534A, chunkHeader.int)
        val json = bytes.copyOfRange(20, 20 + jsonLength).toString(Charsets.UTF_8).trimEnd('\u0000', ' ')
        val document = JsonParser.parseString(json).asJsonObject
        var offset = 20 + jsonLength
        var binLength = 0
        while (offset < bytes.size) {
            val chunk = ByteBuffer.wrap(bytes, offset, 8).order(ByteOrder.LITTLE_ENDIAN)
            val length = chunk.int
            val type = chunk.int
            if (type == 0x004E4942) {
                assertTrue("$assetName duplicate BIN chunk", binLength == 0)
                binLength = length
            }
            offset += 8 + length
        }
        assertEquals("$assetName must contain one BIN chunk", true, binLength > 0)
        return Glb(document, binLength)
    }

    private fun assertSelfContained(document: JsonObject) {
        document.getAsJsonArray("buffers")?.forEach { element ->
            assertFalse("$assetName external buffer URI", element.asJsonObject.has("uri"))
        }
        assertTrue("$assetName must not embed textures", document.getAsJsonArray("images") == null)
    }

    private fun countTriangles(document: JsonObject): Int {
        val accessors = document.getAsJsonArray("accessors")
        var triangles = 0
        document.getAsJsonArray("meshes").forEach { mesh ->
            mesh.asJsonObject.getAsJsonArray("primitives").forEach { primitive ->
                val indexAccessor = accessors.get(primitive.asJsonObject.get("indices").asInt).asJsonObject
                triangles += indexAccessor.get("count").asInt / 3
            }
        }
        return triangles
    }

    /** 把节点平移累加进去，得到模型空间的世界 Y 范围。 */
    private fun worldPositionBounds(document: JsonObject): DoubleArray {
        val nodes = document.getAsJsonArray("nodes")
        val translations = HashMap<Int, DoubleArray>()
        val stack = ArrayDeque<Pair<Int, DoubleArray>>()
        stack.addLast(0 to doubleArrayOf(0.0, 0.0, 0.0))
        while (stack.isNotEmpty()) {
            val (index, parent) = stack.removeLast()
            val node = nodes.get(index).asJsonObject
            val local = node.getAsJsonArray("translation")
            val offset = if (local == null) doubleArrayOf(0.0, 0.0, 0.0)
            else doubleArrayOf(local.get(0).asDouble, local.get(1).asDouble, local.get(2).asDouble)
            val world = DoubleArray(3) { parent[it] + offset[it] }
            translations[index] = world
            node.getAsJsonArray("children")?.forEach { child ->
                stack.addLast(child.asInt to world)
            }
        }
        val meshOffsetY = HashMap<Int, Double>()
        nodes.forEachIndexed { index, element ->
            val mesh = element.asJsonObject.get("mesh") ?: return@forEachIndexed
            meshOffsetY[mesh.asInt] = translations[index]?.get(1) ?: 0.0
        }
        var low = Double.POSITIVE_INFINITY
        var high = Double.NEGATIVE_INFINITY
        document.getAsJsonArray("meshes").forEachIndexed { meshIndex, mesh ->
            val offsetY = meshOffsetY[meshIndex] ?: 0.0
            mesh.asJsonObject.getAsJsonArray("primitives").forEach { primitive ->
                val accessor = document.getAsJsonArray("accessors").get(
                    primitive.asJsonObject.getAsJsonObject("attributes").get("POSITION").asInt,
                ).asJsonObject
                low = minOf(low, accessor.getAsJsonArray("min").get(1).asDouble + offsetY)
                high = maxOf(high, accessor.getAsJsonArray("max").get(1).asDouble + offsetY)
            }
        }
        return doubleArrayOf(0.0, low, 0.0, 0.0, high, 0.0)
    }

    private fun requiredString(record: JsonObject, key: String): String =
        record.get(key)?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }
            ?.asString?.takeIf(String::isNotBlank)
            ?: error("$assetName provenance requires non-blank '$key'")

    private fun requiredLong(record: JsonObject, key: String): Long =
        record.get(key)?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isNumber }?.asLong
            ?: error("$assetName provenance requires numeric '$key'")

    companion object {
        private const val MAX_BYTES = 1024 * 1024

        @JvmStatic
        @Parameterized.Parameters(name = "{0}")
        fun assets(): List<Array<Any>> = listOf(
            arrayOf("rotator", 1200, listOf("base", "azimuth", "elevation"),
                listOf("base-plate", "fork-left", "payload-clamp", "azimuth-ring"), false),
            arrayOf("equatorial-mount", 1800, listOf("static", "ra", "dec"),
                listOf("tripod-leg-1", "ra-housing", "cw-1", "dovetail"), false),
            arrayOf("spectrum-analyzer", 800, listOf("body"),
                listOf("screen", "knob-1", "connector-1", "handle"), false),
            arrayOf("sdr-chain", 600, listOf("sdr"),
                listOf("host", "sma", "coax-1", "ferrite"), false),
            arrayOf("antenna-array", 1800, listOf("static", "azimuth"),
                listOf("tripod-leg-1", "mast", "crossboom", "yagi-1-boom"), false),
            arrayOf("satellite-icon", 300, listOf("satellite"),
                listOf("wing-left", "wing-right", "dish", "beacon"), true),
        )
    }
}
