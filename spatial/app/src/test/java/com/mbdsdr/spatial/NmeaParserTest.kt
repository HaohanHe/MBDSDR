package com.mbdsdr.spatial

import com.mbdsdr.spatial.gnss.NmeaParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class NmeaParserTest {
    private fun frame(body: String): String =
        "$" + body + "*" + String.format("%02X", NmeaParser.checksum(body))

    @Test
    fun parsesClassicGgaWithVerifiedChecksum() {
        val rec = NmeaParser.parse(
            "\$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47",
        )
        assertNotNull(rec)
        rec!!
        assertEquals("GP", rec.talker)
        assertEquals("GGA", rec.type)
        assertEquals(48.1173, rec.latitudeDeg!!, 1e-4)
        assertEquals(11.51667, rec.longitudeDeg!!, 1e-4)
        assertEquals(8, rec.satellites)
        assertEquals(0.9, rec.hdop!!, 1e-9)
        assertEquals(545.4, rec.altitudeM!!, 1e-9)
        assertEquals(1, rec.fixQuality)
        assertTrue(rec.valid)
        assertEquals("123519", rec.utcTime)
    }

    @Test
    fun parsesClassicRmcAndRejectsBadChecksum() {
        val rec = NmeaParser.parse(
            "\$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A",
        )
        assertNotNull(rec)
        assertEquals("RMC", rec!!.type)
        assertTrue(rec.valid)
        assertEquals(48.1173, rec.latitudeDeg!!, 1e-4)
        assertEquals(11.51667, rec.longitudeDeg!!, 1e-4)
        assertEquals("230394", rec.date)

        assertNull(
            NmeaParser.parse(
                "\$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*00",
            ),
        )
        assertNull(NmeaParser.parse("hello world"))
        assertNull(NmeaParser.parse(""))
    }

    @Test
    fun rmcVoidStatusDropsResidualCoordinates() {
        // 与有效 RMC 相同字段，只把状态 A 改成 V：字段里仍带上一帧坐标，也必须不采信。
        val rec = NmeaParser.parse(
            "\$GPRMC,123519,V,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*7D",
        )
        assertNotNull(rec)
        assertFalse(rec!!.valid)
        assertNull(rec.latitudeDeg)
        assertNull(rec.longitudeDeg)
    }

    @Test
    fun ggaWithoutFixDropsCoordinates() {
        val rec = NmeaParser.parse(
            frame("GNGGA,072545.00,1000.0000,N,02000.0000,E,0,00,9.9,,M,0.0,M,,"),
        )
        assertNotNull(rec)
        assertEquals("GN", rec!!.talker)
        assertEquals(0, rec.fixQuality)
        assertFalse(rec.valid)
        assertNull(rec.latitudeDeg)
        assertNull(rec.longitudeDeg)
        assertNull(rec.altitudeM)
    }

    @Test
    fun southWestHemispheresBecomeNegative() {
        val rec = NmeaParser.parse(
            frame("GNRMC,072545.00,A,3351.1111,S,11820.2222,W,10.5,45.0,010126,,A"),
        )
        assertNotNull(rec)
        assertEquals(-(33.0 + 51.1111 / 60.0), rec!!.latitudeDeg!!, 1e-9)
        assertEquals(-(118.0 + 20.2222 / 60.0), rec.longitudeDeg!!, 1e-9)
    }

    @Test
    fun gllValidAndVoid() {
        val ok = NmeaParser.parse(frame("GNGLL,1000.0000,N,02000.0000,E,072545.00,A"))
        assertNotNull(ok)
        assertEquals("GLL", ok!!.type)
        assertTrue(ok.valid)
        assertEquals(10.0, ok.latitudeDeg!!, 1e-9)
        assertEquals(20.0, ok.longitudeDeg!!, 1e-9)

        val void = NmeaParser.parse(frame("GNGLL,1000.0000,N,02000.0000,E,072545.00,V"))
        assertNotNull(void)
        assertFalse(void!!.valid)
        assertNull(void.latitudeDeg)
    }

    @Test
    fun otherKnownSentencesAreAcceptedUnknownTalkersRejected() {
        assertNotNull(NmeaParser.parse(frame("GNGSA,A,3,01,02,03,,,,,,,,,,1.0,0.8,0.9")))
        assertNotNull(NmeaParser.parse(frame("GNVTG,45.0,T,,M,10.5,N,19.4,K")))
        assertNotNull(NmeaParser.parse(frame("GNZDA,072545.00,24,09,2026,,")))
        assertNotNull(NmeaParser.parse(frame("GPGSV,1,1,4,01,80,040,40")))
        // 非白名单 talker 即使校验和正确也不认
        assertNull(
            NmeaParser.parse(
                frame("XXGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,"),
            ),
        )
    }

    @Test
    fun ddmmConversionHandlesBlankAndGarbage() {
        assertEquals(10.0, NmeaParser.ddmmToDeg("1000.0000", "N", true)!!, 1e-9)
        assertEquals(20.0, NmeaParser.ddmmToDeg("02000.0000", "E", false)!!, 1e-9)
        assertNull(NmeaParser.ddmmToDeg("", "N", true))
        assertNull(NmeaParser.ddmmToDeg("1", "N", true))
        assertNull(NmeaParser.ddmmToDeg("abcde", "N", true))
    }
}
