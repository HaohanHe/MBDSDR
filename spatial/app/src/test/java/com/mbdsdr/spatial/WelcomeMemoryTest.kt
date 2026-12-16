package com.mbdsdr.spatial

import com.mbdsdr.spatial.ui.WelcomeMemory
import com.mbdsdr.spatial.ui.WelcomePolicy
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class WelcomeMemoryTest {
    @Test
    fun welcomeNeedsAllThreeConditions() {
        assertTrue(WelcomePolicy.shouldShowWelcome(seen = false, demoRunning = false, workbenchOpenedByUser = true))
        assertFalse(WelcomePolicy.shouldShowWelcome(seen = true, demoRunning = false, workbenchOpenedByUser = true))
        assertFalse(WelcomePolicy.shouldShowWelcome(seen = false, demoRunning = true, workbenchOpenedByUser = true))
        assertFalse(WelcomePolicy.shouldShowWelcome(seen = false, demoRunning = false, workbenchOpenedByUser = false))
    }

    @Test
    fun markWelcomeSeenIsStickyWithoutPrefs() {
        WelcomeMemory.resetForTests()
        assertFalse(WelcomeMemory.welcomeSeen)
        WelcomeMemory.markWelcomeSeen()
        assertTrue(WelcomeMemory.welcomeSeen)
        // 第二次调用无副作用，且不因 prefs 为空而崩
        WelcomeMemory.markWelcomeSeen()
        assertTrue(WelcomeMemory.welcomeSeen)
    }

    @Test
    fun gestureHintIsRememberedSeparatelyFromWelcome() {
        WelcomeMemory.resetForTests()
        WelcomeMemory.markGestureHintSeen()
        assertTrue(WelcomeMemory.gestureHintSeen)
        assertFalse(WelcomeMemory.welcomeSeen)
        assertFalse(WelcomePolicy.shouldShowWelcome(seen = WelcomeMemory.welcomeSeen, demoRunning = false, workbenchOpenedByUser = true))
    }
}
