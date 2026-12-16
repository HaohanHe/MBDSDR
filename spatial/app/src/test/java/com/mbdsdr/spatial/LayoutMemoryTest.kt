package com.mbdsdr.spatial

import com.mbdsdr.spatial.ui.LayoutMemory
import com.mbdsdr.spatial.ui.LayoutMemoryCodec
import com.mbdsdr.spatial.ui.LayoutSide
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class LayoutMemoryTest {
    @Test
    fun encodeSortsFiltersUnknownAndRoundTrips() {
        val encoded = LayoutMemoryCodec.encode(
            mapOf(
                "spectrum" to LayoutSide.LEFT,
                "station" to LayoutSide.RIGHT,
                "bogus" to LayoutSide.BELOW,
                "task" to LayoutSide.BELOW,
            ),
        )
        assertEquals("spectrum=LEFT;station=RIGHT;task=BELOW", encoded)
        assertEquals(
            mapOf(
                "spectrum" to LayoutSide.LEFT,
                "station" to LayoutSide.RIGHT,
                "task" to LayoutSide.BELOW,
            ),
            LayoutMemoryCodec.decode(encoded).sides,
        )
    }

    @Test
    fun decodeIgnoresGarbageAndUnknownIds() {
        val prefs = LayoutMemoryCodec.decode(
            "spectrum=UP;;=LEFT;nope=RIGHT;archive=BELOW;spectrum=left;station=LEFT",
        )
        assertEquals(
            mapOf("archive" to LayoutSide.BELOW, "station" to LayoutSide.LEFT),
            prefs.sides,
        )
        assertTrue(LayoutMemoryCodec.decode(null).sides.isEmpty())
        assertTrue(LayoutMemoryCodec.decode("   ").sides.isEmpty())
    }

    @Test
    fun cycleWalksRightBelowLeftAndDefaultsFollowSpec() {
        LayoutMemory.resetForTests()
        assertEquals("右", LayoutMemory.sideLabel("spectrum"))
        LayoutMemory.cycleSide("spectrum")
        assertEquals(LayoutSide.BELOW, LayoutMemory.sideFor("spectrum"))
        assertEquals("下", LayoutMemory.sideLabel("spectrum"))
        LayoutMemory.cycleSide("spectrum")
        LayoutMemory.cycleSide("spectrum")
        assertEquals(LayoutSide.RIGHT, LayoutMemory.sideFor("spectrum"))
        // 未知 id 不产生任何记录
        LayoutMemory.cycleSide("not-a-window")
        assertEquals(setOf("spectrum"), LayoutMemory.sides.keys)
        LayoutMemory.resetToDefaults()
        assertTrue(LayoutMemory.sides.isEmpty())
        // 默认方位与 WindowLayout 冻结值一致：频谱右、站址下
        assertEquals("右", LayoutMemory.sideLabel("spectrum"))
        assertEquals("下", LayoutMemory.sideLabel("station"))
    }
}
