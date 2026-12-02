package com.mbdsdr.spatial

import com.mbdsdr.spatial.sdr.SdrBookmark
import com.mbdsdr.spatial.sdr.SdrBookmarkCodec
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** 常用频率：schema 编解码、越界条目丢弃、同频替换、上限。 */
class SdrBookmarksTest {

    private fun bookmark(
        label: String = "145.800 MHz",
        centerHz: Long = 145_800_000L,
        gainTenthDb: Int? = null,
        ppm: Int = 0,
        createdMs: Long = 1L,
    ) = SdrBookmark(label, centerHz, gainTenthDb, ppm, createdMs)

    @Test
    fun encodeDecodeRoundTripKeepsOrderAndFields() {
        val items = listOf(
            bookmark("ISS", 145_800_000L, gainTenthDb = 123, ppm = -3, createdMs = 11L),
            bookmark("NOAA", 137_500_000L, gainTenthDb = null, ppm = 0, createdMs = 22L),
        )
        val decoded = SdrBookmarkCodec.decode(SdrBookmarkCodec.encode(items))
        assertEquals(items, decoded)
    }

    @Test
    fun decodeDropsInvalidItemsButKeepsValidOnes() {
        val raw = """
            {"schema":"${SdrBookmarkCodec.SCHEMA}","items":[
              {"label":"A","center_hz":145800000,"gain_tenth_db":123,"ppm":-3,"created_ms":1},
              {"label":"B","center_hz":10,"gain_tenth_db":null,"ppm":0,"created_ms":2},
              {"label":"C","center_hz":100000000,"gain_tenth_db":999,"ppm":0,"created_ms":3},
              {"label":"D","center_hz":100000000,"gain_tenth_db":null,"ppm":5000,"created_ms":4},
              {"label":"","center_hz":101000000,"gain_tenth_db":null,"ppm":0,"created_ms":5},
              {"label":"E","center_hz":"oops","gain_tenth_db":null,"ppm":0,"created_ms":6}
            ]}
        """.trimIndent()
        val decoded = SdrBookmarkCodec.decode(raw)
        assertEquals(2, decoded.size)
        assertEquals("A", decoded[0].label)
        assertEquals("101.000 MHz", decoded[1].label)
    }

    @Test
    fun decodeRejectsWrongSchemaAndGarbageWithoutThrowing() {
        assertTrue(SdrBookmarkCodec.decode(null).isEmpty())
        assertTrue(SdrBookmarkCodec.decode("").isEmpty())
        assertTrue(SdrBookmarkCodec.decode("not json").isEmpty())
        assertTrue(SdrBookmarkCodec.decode("""{"schema":"other/1","items":[]}""").isEmpty())
        assertTrue(SdrBookmarkCodec.decode("""{"schema":"${SdrBookmarkCodec.SCHEMA}"}""").isEmpty())
    }

    @Test
    fun addReplacesSameFrequencyAndMovesToFront() {
        val first = bookmark("ISS", 145_800_000L, ppm = 0, createdMs = 1L)
        val other = bookmark("NOAA", 137_500_000L, createdMs = 2L)
        val updated = bookmark("ISS 新", 145_800_000L, gainTenthDb = 300, createdMs = 3L)
        val result = SdrBookmarkCodec.add(listOf(first, other), updated)
        assertEquals(listOf(updated, other), result)
    }

    @Test
    fun addCapsAtMaxAndIgnoresInvalid() {
        var items = emptyList<SdrBookmark>()
        for (i in 0 until SdrBookmarkCodec.MAX_ITEMS + 2) {
            items = SdrBookmarkCodec.add(items, bookmark("f$i", 100_000_000L + i * 1_000_000L))
        }
        assertEquals(SdrBookmarkCodec.MAX_ITEMS, items.size)
        assertEquals("f9", items.first().label)

        val invalid = bookmark("bad", centerHz = 1L)
        assertEquals(items, SdrBookmarkCodec.add(items, invalid))
    }

    @Test
    fun overlongLabelIsDropped() {
        val long = bookmark("x".repeat(33), 145_800_000L)
        assertTrue(SdrBookmarkCodec.decode(SdrBookmarkCodec.encode(listOf(long))).isEmpty())
    }
}
