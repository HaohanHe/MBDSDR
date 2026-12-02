package com.mbdsdr.spatial

import com.mbdsdr.spatial.pointing.Hand
import com.mbdsdr.spatial.pointing.LocalOnlyTransport
import com.mbdsdr.spatial.pointing.MarkerDecodeResult
import com.mbdsdr.spatial.pointing.SharedMarkerCodec
import com.mbdsdr.spatial.pointing.SharedSkyMarker
import com.mbdsdr.spatial.pointing.TargetKind
import com.mbdsdr.spatial.pointing.TransportResult
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class SharedSkyMarkerTest {

    private val marker = SharedSkyMarker(
        id = "m-1700000000-star:Vega",
        targetName = "Vega",
        displayName = "织女星",
        kind = TargetKind.STAR,
        azDeg = 80.0,
        altDeg = 42.0,
        raDeg = 279.234,
        decDeg = 38.783,
        mag = 0.03,
        capturedAtUnix = 1_700_000_000L,
        siteLatDeg = 40.0,
        siteLonDeg = 116.4,
        sourceHand = Hand.RIGHT,
        note = "客厅演示",
    )

    @Test
    fun roundTripKeepsEveryField() {
        val decoded = SharedMarkerCodec.decode(SharedMarkerCodec.encode(marker))
        assertTrue(decoded is MarkerDecodeResult.Ok)
        assertEquals(marker, (decoded as MarkerDecodeResult.Ok).marker)
    }

    @Test
    fun roundTripKeepsNullableFieldsNull() {
        val sparse = marker.copy(raDeg = null, decDeg = null, mag = null, note = null)
        val decoded = SharedMarkerCodec.decode(SharedMarkerCodec.encode(sparse))
        assertTrue(decoded is MarkerDecodeResult.Ok)
        val back = (decoded as MarkerDecodeResult.Ok).marker
        assertEquals(null, back.raDeg)
        assertEquals(null, back.decDeg)
        assertEquals(null, back.mag)
        assertEquals(null, back.note)
        assertEquals(marker.copy(raDeg = null, decDeg = null, mag = null, note = null), back)
    }

    @Test
    fun satelliteMarkerRoundTripsKindAndHand() {
        val sat = marker.copy(
            kind = TargetKind.SATELLITE,
            sourceHand = Hand.LEFT,
            id = "m-1700000001-sat:ISS",
            targetName = "ISS",
            displayName = "国际空间站",
        )
        val decoded = SharedMarkerCodec.decode(SharedMarkerCodec.encode(sat))
        val back = (decoded as MarkerDecodeResult.Ok).marker
        assertEquals(TargetKind.SATELLITE, back.kind)
        assertEquals(Hand.LEFT, back.sourceHand)
    }

    @Test
    fun rejectsWrongSchemaVersion() {
        val decoded = SharedMarkerCodec.decode(SharedMarkerCodec.encode(marker.copy(schemaVersion = 2)))
        assertTrue(decoded is MarkerDecodeResult.Rejected)
    }

    @Test
    fun rejectsBelowHorizonCapture() {
        val decoded = SharedMarkerCodec.decode(SharedMarkerCodec.encode(marker.copy(altDeg = -0.5)))
        assertTrue(decoded is MarkerDecodeResult.Rejected)
    }

    @Test
    fun rejectsAzimuthAtThreeSixty() {
        val decoded = SharedMarkerCodec.decode(SharedMarkerCodec.encode(marker.copy(azDeg = 360.0)))
        assertTrue(decoded is MarkerDecodeResult.Rejected)
    }

    @Test
    fun rejectsBlankId() {
        val decoded = SharedMarkerCodec.decode(SharedMarkerCodec.encode(marker.copy(id = "  ")))
        assertTrue(decoded is MarkerDecodeResult.Rejected)
    }

    @Test
    fun rejectsOutOfRangeSite() {
        assertTrue(
            SharedMarkerCodec.decode(SharedMarkerCodec.encode(marker.copy(siteLatDeg = 91.0)))
                is MarkerDecodeResult.Rejected
        )
        assertTrue(
            SharedMarkerCodec.decode(SharedMarkerCodec.encode(marker.copy(siteLonDeg = -181.0)))
                is MarkerDecodeResult.Rejected
        )
    }

    @Test
    fun rejectsNonPositiveTimestamp() {
        val decoded = SharedMarkerCodec.decode(SharedMarkerCodec.encode(marker.copy(capturedAtUnix = 0)))
        assertTrue(decoded is MarkerDecodeResult.Rejected)
    }

    @Test
    fun rejectsMalformedJsonAndMissingFields() {
        assertTrue(SharedMarkerCodec.decode("") is MarkerDecodeResult.Rejected)
        assertTrue(SharedMarkerCodec.decode("not json") is MarkerDecodeResult.Rejected)
        assertTrue(SharedMarkerCodec.decode("{}") is MarkerDecodeResult.Rejected)
        assertTrue(SharedMarkerCodec.decode("""{"schemaVersion":1,"id":"x"}""") is MarkerDecodeResult.Rejected)
    }

    @Test
    fun localTransportNeverClaimsDelivery() {
        val result = LocalOnlyTransport().publish(marker)
        assertEquals(TransportResult.LocalOnly, result)
    }
}
