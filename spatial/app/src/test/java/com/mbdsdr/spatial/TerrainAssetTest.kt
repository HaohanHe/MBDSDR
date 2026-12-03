package com.mbdsdr.spatial

import com.mbdsdr.spatial.ui.ModelEntityOwner
import com.google.gson.JsonParser
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class TerrainAssetTest {

    @Test
    fun terrainGlbIsSelfContainedSizedAndPinnedByProvenance() {
        val model = sequenceOf(
            File("app/src/main/assets/models/terrain-ground.glb"),
            File("src/main/assets/models/terrain-ground.glb"),
        ).first { it.isFile }
        val provenance = sequenceOf(
            File("app/src/main/assets/models/terrain-ground.provenance.json"),
            File("src/main/assets/models/terrain-ground.provenance.json"),
        ).first { it.isFile }

        val bytes = model.readBytes()
        assertTrue("PICO terrain asset must stay below 5 MiB", bytes.size < 5 * 1024 * 1024)
        assertTrue("GLB header too short", bytes.size >= 20)
        val header = ByteBuffer.wrap(bytes, 0, 12).order(ByteOrder.LITTLE_ENDIAN)
        assertEquals(0x46546C67, header.int)
        assertEquals(2, header.int)
        assertEquals(bytes.size, header.int)

        val jsonLength = ByteBuffer.wrap(bytes, 12, 4).order(ByteOrder.LITTLE_ENDIAN).int
        assertEquals(0x4E4F534A, ByteBuffer.wrap(bytes, 16, 4).order(ByteOrder.LITTLE_ENDIAN).int)
        val json = bytes.copyOfRange(20, 20 + jsonLength)
            .toString(Charsets.UTF_8)
            .trimEnd('\u0000', ' ')
        val document = JsonParser.parseString(json).asJsonObject
        assertTrue(document.getAsJsonArray("images").size() > 0)
        assertTrue(document.getAsJsonArray("buffers").all { !it.asJsonObject.has("uri") })
        assertTrue(document.getAsJsonArray("images").all { !it.asJsonObject.has("uri") })

        val record = JsonParser.parseString(provenance.readText()).asJsonObject
        val digest = MessageDigest.getInstance("SHA-256").digest(bytes)
            .joinToString("") { "%02x".format(it) }
        assertEquals(record.get("sha256").asString, digest)
        assertEquals(bytes.size.toLong(), record.get("bytes").asLong)
        assertEquals("not_verified; review Tripo account terms before external distribution",
            record.get("license_status").asString)
        assertTrue(record.get("usage").asString.contains("not measured terrain"))
    }

    @Test
    fun attachedTerrainEntityIsDestroyedOnDispose() {
        val owner = ModelEntityOwner<String>()
        var added = 0
        var destroyed = 0

        owner.attach("terrain", { added++ }, { destroyed++ })
        owner.dispose { destroyed++ }

        assertEquals(1, added)
        assertEquals(1, destroyed)
        assertTrue(owner.isDisposed)
    }

    @Test
    fun terrainLoadedAfterDisposeIsDestroyedWithoutAttach() {
        val owner = ModelEntityOwner<String>()
        var added = 0
        var destroyed = 0

        owner.dispose { destroyed++ }
        owner.attach("late-terrain", { added++ }, { destroyed++ })

        assertEquals(0, added)
        assertEquals(1, destroyed)
    }

    @Test
    fun terrainDisposeIsIdempotent() {
        val owner = ModelEntityOwner<String>()
        var destroyed = 0
        owner.attach("terrain", {}, { destroyed++ })

        owner.dispose { destroyed++ }
        owner.dispose { destroyed++ }

        assertEquals(1, destroyed)
    }

    @Test
    fun switchingModelOwnerDestroysPreviousEntityBeforeNextAttach() {
        val firstOwner = ModelEntityOwner<String>()
        val nextOwner = ModelEntityOwner<String>()
        val events = mutableListOf<String>()

        firstOwner.attach("first", { events += "attach:first" }, { events += "destroy:first" })
        firstOwner.dispose { events += "destroy:first" }
        nextOwner.attach("next", { events += "attach:next" }, { events += "destroy:next" })
        firstOwner.attach("late-first", { events += "attach:late" }, { events += "destroy:late" })

        assertEquals(
            listOf("attach:first", "destroy:first", "attach:next", "destroy:late"),
            events,
        )
        nextOwner.dispose { events += "destroy:next" }
        assertEquals("destroy:next", events.last())
    }
}
