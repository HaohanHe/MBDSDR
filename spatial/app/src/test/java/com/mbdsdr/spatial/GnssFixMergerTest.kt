package com.mbdsdr.spatial

import com.mbdsdr.spatial.gnss.GnssFixFormat
import com.mbdsdr.spatial.gnss.GnssFixMerger
import com.mbdsdr.spatial.gnss.GnssFixSnapshot
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class GnssFixMergerTest {
    private fun frame(body: String): String {
        var cs = 0
        for (ch in body) cs = cs xor ch.code
        return "$" + body + "*" + String.format("%02X", cs and 0xFF)
    }

    private val gga = frame("GNGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,")
    private val rmc = frame("GNRMC,072545.00,A,1000.0000,N,02000.0000,E,0.0,0.0,161226,,A")
    private val rmcVoid = frame("GNRMC,072545.00,V,,,,,,,161226,,N")
    private val ggaNoFix = frame("GNGGA,072545.00,1000.0000,N,02000.0000,E,0,00,,,M,,M,,")

    @Test
    fun noSentencesMeansHonestNone() {
        val merger = GnssFixMerger(clockMs = { 1_000L })
        val snap = merger.snapshot()
        assertEquals("none", snap.source)
        assertFalse(snap.hasFix)
        assertNull(snap.latitudeDeg)
        assertNull(snap.longitudeDeg)
    }

    @Test
    fun ggaAndRmcProduceFixWithFieldsAndFormatting() {
        val merger = GnssFixMerger(clockMs = { 10_000L })
        assertTrue(merger.feed(gga))
        assertTrue(merger.feed(rmc))
        val snap = merger.snapshot()
        assertTrue(snap.hasFix)
        assertEquals("real", snap.source)
        assertEquals(10.0, snap.latitudeDeg!!, 1e-9)
        assertEquals(20.0, snap.longitudeDeg!!, 1e-9)
        assertEquals(150.0, snap.altitudeM!!, 1e-9)
        assertEquals(9, snap.satellites)
        assertEquals(0.9, snap.hdop!!, 1e-9)
        assertEquals(1, snap.fixQuality)
        assertEquals("072545.00", snap.utcTime)
        assertEquals("161226", snap.date)
        val line = GnssFixFormat.fixLine(snap)
        assertTrue(line, line.contains("10.0000, 20.0000"))
        assertTrue(line, line.contains("高度 150 m"))
        assertTrue(line, line.contains("卫星 9"))
        assertTrue(line, line.contains("HDOP 0.9"))
    }

    @Test
    fun invalidGgaAndVoidRmcClearPreviousPosition() {
        var now = 10_000L
        val merger = GnssFixMerger(clockMs = { now })
        merger.feed(gga)
        assertTrue(merger.snapshot().hasFix)

        now += 1_000
        merger.feed(ggaNoFix)
        val afterGga = merger.snapshot()
        assertEquals("real", afterGga.source)
        assertFalse(afterGga.hasFix)
        assertNull(afterGga.latitudeDeg)
        assertNull(afterGga.altitudeM)

        now += 1_000
        merger.feed(gga)
        assertTrue(merger.snapshot().hasFix)

        now += 1_000
        merger.feed(rmcVoid)
        val afterVoid = merger.snapshot()
        assertNull(afterVoid.latitudeDeg)
        assertNull(afterVoid.longitudeDeg)
    }

    @Test
    fun staleSentencesExpireToNone() {
        var now = 10_000L
        val merger = GnssFixMerger(clockMs = { now }, maxAgeMs = 10_000L)
        merger.feed(gga)
        assertTrue(merger.snapshot().hasFix)
        now += 10_000
        assertTrue("恰好 10s 仍算新鲜", merger.snapshot().hasFix)
        now += 1
        val stale = merger.snapshot()
        assertEquals("none", stale.source)
        assertNull(stale.latitudeDeg)
        assertFalse(stale.hasFix)
    }

    @Test
    fun garbageLineIsRejectedAndDoesNotTouchState() {
        val merger = GnssFixMerger(clockMs = { 10_000L })
        assertFalse(merger.feed("hello"))
        assertFalse(merger.feed("\$GNGGA,bad*00"))
        assertEquals(GnssFixSnapshot.NONE, merger.snapshot())
    }

    @Test
    fun unknownFixLineIsHonest() {
        assertEquals("无定位数据（尚未收到合法 NMEA）", GnssFixFormat.fixLine(GnssFixSnapshot.NONE))
        val noFix = GnssFixSnapshot(
            source = "real",
            latitudeDeg = null,
            longitudeDeg = null,
            altitudeM = null,
            satellites = 0,
            hdop = null,
            fixQuality = 0,
            utcTime = "072545.00",
            date = null,
            lastSentenceAtMs = 10_000L,
        )
        assertTrue(GnssFixFormat.fixLine(noFix).contains("没有有效定位"))
    }

    @Test
    fun resetClearsEverything() {
        val merger = GnssFixMerger(clockMs = { 10_000L })
        merger.feed(gga)
        merger.feed(rmc)
        merger.reset()
        assertEquals(GnssFixSnapshot.NONE, merger.snapshot())
    }
}
