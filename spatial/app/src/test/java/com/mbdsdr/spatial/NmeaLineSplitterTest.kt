package com.mbdsdr.spatial

import com.mbdsdr.spatial.gnss.NmeaLineSplitter
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class NmeaLineSplitterTest {
    @Test
    fun splitsAcrossChunkBoundariesAndTrimsCr() {
        val splitter = NmeaLineSplitter()
        val first = "\$GPGGA,123519,4807.038,N,0".toByteArray(Charsets.US_ASCII)
        val second =
            "1131.000,E,1,08,0.9,545.4,M,46.9,M,,*47\r\n\$GP".toByteArray(Charsets.US_ASCII)
        assertTrue(splitter.feed(first).isEmpty())
        assertEquals(
            listOf("\$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47"),
            splitter.feed(second),
        )
        // 半行 "$GP" 留在缓冲里，和下一块拼成完整 RMC 行。
        val third =
            "RMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A\r\n"
                .toByteArray(Charsets.US_ASCII)
        assertEquals(
            listOf("\$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A"),
            splitter.feed(third),
        )
    }

    @Test
    fun nonAsciiBytesAreDroppedAndBlankLinesSkipped() {
        val splitter = NmeaLineSplitter()
        val bytes = byteArrayOf(
            0x00,
            0xFF.toByte(),
            'A'.code.toByte(),
            '\r'.code.toByte(),
            '\n'.code.toByte(),
            '\n'.code.toByte(),
        )
        assertEquals(listOf("A"), splitter.feed(bytes))
    }

    @Test
    fun runAwayGarbageIsDiscardedUntilNewlineThenRecovers() {
        val splitter = NmeaLineSplitter(maxBuffer = 16)
        val junk = ByteArray(40) { 'x'.code.toByte() } + byteArrayOf('\n'.code.toByte())
        assertTrue(splitter.feed(junk).isEmpty())
        val good = "\$GPGGA,1*00\r\n".toByteArray(Charsets.US_ASCII)
        assertEquals(listOf("\$GPGGA,1*00"), splitter.feed(good))
    }
}
