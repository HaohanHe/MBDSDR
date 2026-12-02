package com.mbdsdr.spatial

import com.mbdsdr.spatial.sky.HorizonProjection
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 视野内/外定位：信息卡与指向镜贴星时依赖这组坐标。
 * 视野内 (x,y) 在 [-1,1] 内；视野外仍给方向，背后返回 null。
 */
class HorizonProjectionTest {

    private val eps = 1e-6

    @Test
    fun centerIsOrigin() {
        val loc = HorizonProjection.locate(30.0, 120.0, 120.0, 30.0, 60.0)!!
        assertEquals(0.0, loc.x, eps)
        assertEquals(0.0, loc.y, eps)
        assertTrue(loc.inView)
        assertEquals("", loc.edgeHint)
    }

    @Test
    fun eastOfCenterIsRightOnScreen() {
        val loc = HorizonProjection.locate(30.0, 135.0, 120.0, 30.0, 60.0)!!
        assertTrue(loc.x > 0.0)
        assertTrue(loc.inView)
    }

    @Test
    fun offscreenStillGivesEdgeHint() {
        val loc = HorizonProjection.locate(30.0, 200.0, 120.0, 30.0, 30.0)!!
        assertFalse(loc.inView)
        // 方位角从小往大转是向右（东）转。
        assertEquals("右侧", loc.edgeHint)
        assertTrue(loc.x > 1.0)
    }

    @Test
    fun aboveCenterGivesUpHint() {
        val loc = HorizonProjection.locate(80.0, 120.0, 120.0, 0.0, 30.0)!!
        assertFalse(loc.inView)
        assertEquals("上方", loc.edgeHint)
        assertTrue(loc.y > 1.0)
    }

    @Test
    fun behindReturnsNull() {
        assertNull(HorizonProjection.locate(10.0, 300.0, 120.0, 10.0, 60.0))
        assertNull(HorizonProjection.locate(10.0, 300.0, 120.0, 10.0, 60.0))
    }

    @Test
    fun rawProjectionIsNotClamped() {
        // 60° 偏离、30° FOV：已远超 [-1,1]，但 raw 仍应给出坐标供贴边使用。
        assertNotNull(HorizonProjection.projectRaw(0.0, 60.0, 0.0, 0.0, 30.0))
        // 正后方没有屏幕坐标。
        assertNull(HorizonProjection.projectRaw(0.0, 180.0, 0.0, 0.0, 60.0))
    }
}
