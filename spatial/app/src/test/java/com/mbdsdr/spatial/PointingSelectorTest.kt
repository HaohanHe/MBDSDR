package com.mbdsdr.spatial

import com.mbdsdr.spatial.pointing.PointingConfig
import com.mbdsdr.spatial.pointing.PointingSelection
import com.mbdsdr.spatial.pointing.PointingSelector
import com.mbdsdr.spatial.pointing.PointingTarget
import com.mbdsdr.spatial.pointing.TargetKind
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class PointingSelectorTest {

    private val config = PointingConfig(coneDeg = 4.0, ambiguityGapDeg = 0.15)

    private fun target(id: String, az: Double, alt: Double) = PointingTarget(
        id = id,
        name = id,
        kind = TargetKind.STAR,
        altDeg = alt,
        azDeg = az,
    )

    @Test
    fun emptyTargetListIsNoTarget() {
        val result = PointingSelector.select(100.0, 45.0, emptyList(), config)
        assertEquals(PointingSelection.NoTarget, result)
    }

    @Test
    fun outsideConeIsNoTarget() {
        val result = PointingSelector.select(100.0, 45.0, listOf(target("far", 110.0, 45.0)), config)
        assertEquals(PointingSelection.NoTarget, result)
    }

    @Test
    fun aimBelowHorizonIsBelowHorizonEvenWithTarget() {
        val result = PointingSelector.select(100.0, -1.0, listOf(target("a", 100.0, 30.0)), config)
        assertEquals(PointingSelection.BelowHorizon, result)
    }

    @Test
    fun targetBelowHorizonIsFilteredOut() {
        val result = PointingSelector.select(100.0, 5.0, listOf(target("a", 100.0, -0.5)), config)
        assertEquals(PointingSelection.NoTarget, result)
    }

    @Test
    fun nonFiniteAimIsInvalid() {
        assertEquals(PointingSelection.Invalid, PointingSelector.select(Double.NaN, 45.0, emptyList(), config))
        assertEquals(PointingSelection.Invalid, PointingSelector.select(100.0, Double.POSITIVE_INFINITY, emptyList(), config))
    }

    @Test
    fun nearestWithinConeWins() {
        val result = PointingSelector.select(
            100.0, 45.0,
            listOf(target("near", 100.0, 46.0), target("mid", 102.0, 45.5), target("far", 120.0, 45.0)),
            config,
        )
        assertTrue(result is PointingSelection.Selected)
        result as PointingSelection.Selected
        assertEquals("near", result.target.id)
        assertTrue(result.separationDeg < 1.5)
    }

    @Test
    fun azimuthWrapIsNotTreatedAsFar() {
        val result = PointingSelector.select(359.5, 0.0, listOf(target("polar", 0.5, 0.0)), config)
        assertTrue(result is PointingSelection.Selected)
        result as PointingSelection.Selected
        assertEquals("polar", result.target.id)
        assertEquals(1.0, result.separationDeg, 1e-6)
    }

    @Test
    fun twoTargetsTooCloseAreAmbiguous() {
        val result = PointingSelector.select(
            100.0, 45.0,
            listOf(target("a", 100.0, 48.0), target("b", 100.1, 48.0)),
            config,
        )
        assertTrue(result is PointingSelection.Ambiguous)
        result as PointingSelection.Ambiguous
        assertEquals("a", result.first.id)
        assertEquals("b", result.second.id)
        assertTrue(result.mutualSeparationDeg < 0.15)
    }

    @Test
    fun twoTargetsClearlyApartPickNearest() {
        val result = PointingSelector.select(
            100.0, 45.0,
            listOf(target("near", 100.0, 47.0), target("other", 103.0, 45.0)),
            config,
        )
        assertTrue(result is PointingSelection.Selected)
        result as PointingSelection.Selected
        assertEquals("near", result.target.id)
    }
}
