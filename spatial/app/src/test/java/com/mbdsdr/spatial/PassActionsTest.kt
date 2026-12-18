package com.mbdsdr.spatial

import com.mbdsdr.spatial.net.DownlinkOption
import com.mbdsdr.spatial.net.PassTarget
import com.mbdsdr.spatial.net.TrackPoint
import com.mbdsdr.spatial.ui.PassActions
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 「今晚」行的对准/收听动作：只看真实轨迹与频点，缺数据就不给入口。 */
class PassActionsTest {

    private fun pass(
        name: String = "ISS",
        riseAz: Double = 30.0,
        downlinkHz: Double? = 145_800_000.0,
        mode: String = "nfm",
        track: List<TrackPoint> = emptyList(),
        losUnix: Long = 0L,
        downlinkCount: Int? = null,
        downlinkOptions: List<DownlinkOption> = emptyList(),
    ) = PassTarget(
        name = name,
        riseUnix = 1_000L,
        peakUnix = 1_600L,
        riseAzDeg = riseAz,
        maxAltDeg = 45.0,
        downlinkHz = downlinkHz,
        downlinkMode = mode,
        downlinkCount = downlinkCount,
        downlinkOptions = downlinkOptions,
        track = track,
        losUnix = losUnix,
    )

    private val track = listOf(
        TrackPoint(unix = 1_000L, azDeg = 350.0, elDeg = 0.0),
        TrackPoint(unix = 1_600L, azDeg = 10.0, elDeg = 45.0),
        TrackPoint(unix = 2_200L, azDeg = 120.0, elDeg = 0.0),
    )

    @Test
    fun aimWhilePassIsRunningPointsAtCurrentTruth() {
        val request = PassActions.aimRequest(pass(track = track), nowUnix = 1_600L)
        assertEquals("ISS", request?.name)
        assertEquals(10.0, request!!.azDeg, 1e-6)
        assertEquals(45.0, request.altDeg, 1e-6)
        assertTrue(request.note, request.note.contains("过境中"))
        assertTrue("不能声称会自动跟随", request.note.contains("不会自动跟随"))
    }

    @Test
    fun aimBeforeAosPointsAtTrackStart() {
        val request = PassActions.aimRequest(pass(track = track), nowUnix = 900L)
        assertEquals(350.0, request!!.azDeg, 1e-6)
        assertEquals(0.0, request.altDeg, 1e-6)
        assertTrue(request.note, request.note.contains("还没开始"))
    }

    @Test
    fun aimRefusesFinishedPass() {
        assertNull("已结束的过境不能给对准目标",
            PassActions.aimRequest(pass(track = track), nowUnix = 2_201L))
    }

    @Test
    fun aimWithoutTrackOnlyReportsRiseAzimuthAndHonestHeight() {
        val request = PassActions.aimRequest(pass(riseAz = 370.0), nowUnix = 500L)
        assertEquals("方位要归一到 [0,360)", 10.0, request!!.azDeg, 1e-6)
        assertEquals(0.0, request.altDeg, 1e-6)
        assertTrue(request.note, request.note.contains("没有轨迹"))
        assertTrue(request.note, request.note.contains("不做猜测"))
    }

    @Test
    fun aimRejectsBlankNameOrBrokenNumbers() {
        assertNull(PassActions.aimRequest(pass(name = "  "), nowUnix = 500L))
        assertNull(PassActions.aimRequest(pass(riseAz = Double.NaN), nowUnix = 500L))
        assertNull("方位归一失败就不能给请求",
            PassActions.aimRequest(pass(riseAz = Double.POSITIVE_INFINITY), nowUnix = 500L))
    }

    @Test
    fun presetOnlyExistsWithARealDownlink() {
        assertEquals(145.8, PassActions.presetMhz(pass())!!, 1e-9)
        assertEquals("apt", PassActions.presetMode(pass(mode = " apt ")))
        assertNull(PassActions.presetMhz(pass(downlinkHz = null)))
        assertNull(PassActions.presetMhz(pass(downlinkHz = 0.0)))
        assertNull(PassActions.presetMhz(pass(downlinkHz = -1.0)))
        assertNull(PassActions.presetMhz(pass(downlinkHz = Double.NaN)))
        assertNull("空模式不猜解调", PassActions.presetMode(pass(mode = "  ")))
    }

    @Test
    fun listenIsDisabledWithoutDownlink() {
        assertTrue(PassActions.canListen(pass()))
        assertFalse(PassActions.canListen(pass(downlinkHz = null)))
    }

    @Test
    fun multipleDownlinksSayWhyListenIsMissing() {
        // 多条公开下行：没有频点不是「缺测」，是「网关没替你选」。
        // 只有把条数说出来，用户才不会把「没有收听入口」读成「这颗星不能听」。
        val unpicked = pass(downlinkHz = null, downlinkCount = 3)
        assertNull(PassActions.presetMhz(unpicked))
        assertEquals(
            "下行 3 条，未替你选（工作台可挑一条）",
            PassActions.downlinkUnpickedNote(unpicked),
        )
        // 唯一链路：频点在，就不重复说条数。
        assertNull(PassActions.downlinkUnpickedNote(pass(downlinkCount = 1)))
        // 老网关没给条数 / 目录里 0 条：都不编。
        assertNull(PassActions.downlinkUnpickedNote(pass(downlinkHz = null)))
        assertNull(
            PassActions.downlinkUnpickedNote(
                pass(downlinkHz = null, downlinkCount = 0),
            ),
        )
    }

    @Test
    fun multipleDownlinkDetailListsTheModes() {
        // 工作台行空间够：把候选模式列出来，人才知道此刻要听哪一条。
        val iss = pass(
            downlinkHz = null,
            downlinkCount = 3,
            downlinkOptions = listOf(
                DownlinkOption("nfm", 145_800_000.0),
                DownlinkOption("packet", 145_825_000.0),
                DownlinkOption("sstv", 145_800_000.0),
            ),
        )
        assertEquals(
            "下行 3 条（nfm / packet / sstv），未替你选",
            PassActions.downlinkUnpickedDetail(iss),
        )
        // 候选缺失（老网关只有条数）就退回短句，不编模式。
        assertEquals(
            "下行 3 条，未替你选",
            PassActions.downlinkUnpickedDetail(
                pass(downlinkHz = null, downlinkCount = 3),
            ),
        )
        // 唯一链路：有频点，不需要这句。
        assertNull(
            PassActions.downlinkUnpickedDetail(
                pass(downlinkCount = 1, downlinkOptions = listOf(DownlinkOption("apt", 137_100_000.0))),
            ),
        )
    }

    @Test
    fun downlinkChoicesAreClickableWhenAmbiguous() {
        // 「未替你选」≠「没得选」：头显独立使用时没有桌面可选，
        // 候选必须能在工作台直接点。
        val iss = pass(
            downlinkHz = null,
            downlinkCount = 3,
            downlinkOptions = listOf(
                DownlinkOption("nfm", 145_800_000.0),
                DownlinkOption("packet", 145_825_000.0),
                DownlinkOption("sstv", null),      // 频点缺测：不给空壳按钮
            ),
        )
        val choices = PassActions.downlinkChoices(iss)
        assertEquals(2, choices.size)
        assertEquals("nfm 145.8000", PassActions.downlinkChoiceLabel(choices[0]))
        assertEquals("packet 145.8250", PassActions.downlinkChoiceLabel(choices[1]))
        assertEquals(145.8, PassActions.downlinkMhz(choices[0]))
        // 频点非法（0/负/NaN）也不出现。
        assertEquals(
            emptyList<DownlinkOption>(),
            PassActions.downlinkChoices(
                pass(
                    downlinkHz = null,
                    downlinkCount = 2,
                    downlinkOptions = listOf(
                        DownlinkOption("nfm", 0.0),
                        DownlinkOption("sstv", Double.NaN),
                    ),
                ),
            ),
        )
    }

    @Test
    fun dopplerBasePrefersGatewayDownlinkThenPickedLink() {
        // 网关给了唯一下行：以它为准（用户挑的不该覆盖目录事实）。
        assertEquals(
            137_100_000.0,
            PassActions.dopplerBaseHz(137_100_000.0, 145_825_000.0),
        )
        // 多链路星没有单一下行：用用户刚挑的那条，否则「刚选完就说没频点」。
        assertEquals(
            145_825_000.0,
            PassActions.dopplerBaseHz(null, 145_825_000.0),
        )
        // 没挑过 / 非法值：不许凭空解锁跟随（会对错对象算多普勒）。
        assertNull(PassActions.dopplerBaseHz(null, null))
        assertNull(PassActions.dopplerBaseHz(0.0, 0.0))
        assertNull(PassActions.dopplerBaseHz(Double.NaN, -1.0))
        assertEquals(
            145_800_000.0,
            PassActions.dopplerBaseHz(null, 145_800_000.0),
        )
    }

    @Test
    fun pickedLinkOnlyCountsForItsOwnPass() {
        // 名字对得上才把频点交出去：拿上一颗星的频点算多普勒，有数也是错的。
        assertEquals(
            145_825_000.0,
            PassActions.pickedLinkHzFor("ISS (ZARYA)", "ISS (ZARYA)", 145_825_000.0),
        )
        assertNull(PassActions.pickedLinkHzFor("ISS (ZARYA)", "NOAA 19", 145_825_000.0))
        assertNull(PassActions.pickedLinkHzFor(null, "ISS (ZARYA)", 145_825_000.0))
        assertNull(PassActions.pickedLinkHzFor("ISS (ZARYA)", "  ", 145_825_000.0))
        assertNull(PassActions.pickedLinkHzFor("ISS (ZARYA)", "ISS (ZARYA)", null))
    }

    @Test
    fun rowStateUsesLosThenFallsBackToTrackEnd() {
        val withLos = pass(losUnix = 2_200L)
        assertEquals(PassActions.RowState.BEFORE, PassActions.rowState(withLos, 500L))
        assertEquals(PassActions.RowState.LIVE, PassActions.rowState(withLos, 1_500L))
        assertEquals(PassActions.RowState.AFTER, PassActions.rowState(withLos, 2_300L))
        assertEquals("进行中", PassActions.rowNote(withLos, 1_500L))
        assertEquals("已结束", PassActions.rowNote(withLos, 2_300L))
        assertNull("还没开始不标状态", PassActions.rowNote(withLos, 500L))

        // 老回执没有 set_unix：用轨迹末点当 LOS，同一条判据。
        val byTrack = pass(track = track)
        assertEquals(PassActions.RowState.LIVE, PassActions.rowState(byTrack, 1_500L))
        assertEquals(PassActions.RowState.AFTER, PassActions.rowState(byTrack, 2_300L))

        // 既没有 LOS 也没有轨迹：状态未知，不猜「已结束」。
        val unknown = pass()
        assertEquals(PassActions.RowState.UNKNOWN, PassActions.rowState(unknown, 9_999L))
        assertNull(PassActions.rowNote(unknown, 9_999L))
        assertEquals(
            "时刻非法也不猜",
            PassActions.RowState.UNKNOWN,
            PassActions.rowState(withLos, 0L),
        )
    }

    @Test
    fun normalizeAzWrapsBothDirections() {
        assertEquals(10.0, PassActions.normalizeAz(370.0)!!, 1e-6)
        assertEquals(350.0, PassActions.normalizeAz(-10.0)!!, 1e-6)
        assertEquals(0.0, PassActions.normalizeAz(360.0)!!, 1e-6)
        assertNull(PassActions.normalizeAz(Double.NaN))
    }

    @Test
    fun listCaptionSaysLatestOnlyWhenRefreshed() {
        val fresh = PassActions.listCaption(stale = false)
        assertEquals("本地时间 · 最新 TLE", fresh)
        assertFalse("新鲜结果不该写「上次结果」", fresh.contains("上次"))
    }

    @Test
    fun listCaptionStopsClaimingLatestWhenStale() {
        val stale = PassActions.listCaption(stale = true)
        assertTrue(stale, stale.contains("上次结果"))
        assertTrue("要点明刷新失败", stale.contains("刷新失败"))
        assertTrue("要明说不「最新」", stale.contains("不是最新 TLE"))
        assertTrue(
            "不能以「最新」开头，那等于照旧宣称最新",
            !stale.startsWith("本地时间 · 最新"),
        )
        // 陈旧优先于年龄：刷新失败时不许拿旧的年龄去粉饰新鲜度。
        assertEquals(stale, PassActions.listCaption(stale = true, tleAgeHours = 0.2))
    }

    @Test
    fun listCaptionReportsRealTleAgeWhenGatewayGivesIt() {
        val young = PassActions.listCaption(stale = false, tleAgeHours = 0.5)
        assertTrue(young, young.contains("30 分钟"))
        assertFalse("不足一小时不写小时", young.contains("小时"))
        val older = PassActions.listCaption(stale = false, tleAgeHours = 2.44)
        assertTrue(older, older.contains("2.4 小时"))
        assertFalse("知道年龄就不该只说「最新」", older.contains("最新 TLE"))
    }

    @Test
    fun listCaptionFlagsFutureEpochAndFallsBackWhenUnknown() {
        val future = PassActions.listCaption(stale = false, tleAgeHours = -0.5)
        assertTrue(future, future.contains("在未来"))
        assertTrue("要指出时钟可疑", future.contains("时钟可疑"))
        // 老网关没给年龄：只能说「最新 TLE」（最新取到），不能编年龄。
        assertEquals(
            "本地时间 · 最新 TLE",
            PassActions.listCaption(stale = false, tleAgeHours = null),
        )
        assertEquals(
            "本地时间 · 最新 TLE",
            PassActions.listCaption(stale = false, tleAgeHours = Double.NaN),
        )
    }

    @Test
    fun listCaptionStatesTheFiltersFromReceipt() {
        // 筛选口径来自回执：窗口 24 小时、最低仰角 10°。
        assertEquals(
            "本地时间 · 未来 24 小时 · 仰角 ≥10° · TLE 距今 2.5 小时",
            PassActions.listCaption(
                stale = false,
                tleAgeHours = 2.5,
                hours = 24.0,
                minAltDeg = 10.0,
            ),
        )
        // 6.5 小时不被截成 6；缺一项就少说一项，不替网关编口径。
        assertTrue(
            PassActions.listCaption(stale = false, hours = 6.5)
                .contains("未来 6.5 小时"),
        )
        assertFalse(
            PassActions.listCaption(stale = false, hours = 6.0).contains("仰角"),
        )
        assertFalse(
            PassActions.listCaption(stale = false, minAltDeg = 10.0)
                .contains("未来"),
        )
        // 陈旧时不谈口径，只说明「上次结果」——旧列表的筛选条件不再代表现状。
        assertEquals(
            PassActions.listCaption(stale = true),
            PassActions.listCaption(
                stale = true, hours = 24.0, minAltDeg = 10.0),
        )
        // 面板只放得下前 3 条：多出来的必须写明，不许凭空消失。
        assertTrue(
            PassActions.listCaption(stale = false, shown = 3, total = 5)
                .contains("列前 3 条（本次可追 5 条）"),
        )
        assertFalse(
            "全部列出时不该多一句",
            PassActions.listCaption(stale = false, shown = 3, total = 3)
                .contains("列前"),
        )
        // 陈旧时也不写截断：旧列表的「可追条数」不代表现在。
        assertFalse(
            PassActions.listCaption(stale = true, shown = 3, total = 5)
                .contains("列前"),
        )
    }

    @Test
    fun emptyListNoteUsesReceiptWindowForZero() {
        val zero = PassActions.emptyListNote(
            stale = false, returned = 0, count = 0, hours = 6.0)
        assertTrue(zero, zero.contains("未来 6 小时"))
        assertFalse("给了窗口就不写含糊的「未来窗口」", zero.contains("未来窗口"))
        val unknown = PassActions.emptyListNote(stale = false, returned = 0, count = 0)
        assertTrue("老网关没给窗口才退回含糊说法", unknown.contains("未来窗口"))
    }

    @Test
    fun dopplerGateOnlyEnablesInsideThePassWindow() {
        val window = listOf(
            TrackPoint(unix = 1_000L, azDeg = 0.0, elDeg = 0.0),
            TrackPoint(unix = 1_200L, azDeg = 10.0, elDeg = 40.0),
        )
        fun gate(
            nowUnix: Long,
            downlink: Boolean = true,
            receiving: Boolean = true,
            following: Boolean = false,
        ) = PassActions.dopplerGate(window, nowUnix, downlink, receiving, following)

        assertTrue(gate(1_100L).enabled)
        assertNull("窗口内不标状态", gate(1_100L).note)

        // AOS 前与 LOS 后都按不动：点了只会得到「不在轨迹范围内」。
        assertFalse("AOS 前不能点", gate(999L).enabled)
        assertEquals("未开始", gate(999L).note)
        assertFalse("LOS 后不能点", gate(1_201L).enabled)
        assertEquals("已落地平线", gate(1_201L).note)

        assertFalse("没在接收不能点", gate(1_100L, receiving = false).enabled)
        assertFalse("没有下行频点不能点", gate(1_100L, downlink = false).enabled)
        assertTrue("跟随中始终可点（用来停止）", gate(1_201L, following = true).enabled)

        // 轨迹缺失/首尾倒挂：不猜阶段，禁用也不标。
        val missing = PassActions.dopplerGate(
            emptyList(), 1_100L, hasDownlink = true,
            receiving = true, following = false)
        assertFalse(missing.enabled)
        assertNull(missing.note)
        val reversed = listOf(window[1], window[0])
        assertFalse(
            PassActions.dopplerGate(
                reversed, 1_100L, hasDownlink = true,
                receiving = true, following = false).enabled,
        )
        // 单点轨迹：phase 会判 LIVE，但算不了频移（startDopplerFollow 要
        // 至少两个点），门也不能开——否则又是一扇点了才说不行的门。
        val single = listOf(TrackPoint(unix = 1_100L, azDeg = 0.0, elDeg = 10.0))
        assertFalse(
            PassActions.dopplerGate(
                single, 1_100L, hasDownlink = true,
                receiving = true, following = false).enabled,
        )
    }

    @Test
    fun tleAgeCaptionSeparatesKnownUnknownAndFuture() {
        assertEquals("TLE 距今 30 分钟", PassActions.tleAgeCaption(0.5))
        assertEquals("TLE 距今 2.4 小时", PassActions.tleAgeCaption(2.44))
        assertEquals(
            "TLE 历元在未来（本机/网关时钟可疑）",
            PassActions.tleAgeCaption(-0.5),
        )
        assertNull("老网关没给就不编年龄", PassActions.tleAgeCaption(null))
        assertNull(PassActions.tleAgeCaption(Double.NaN))
    }

    @Test
    fun emptyListNoteSeparatesNotFetchedFromFetchedButUnusable() {
        val notFetched = PassActions.emptyListNote(stale = false, returned = null)
        assertTrue(notFetched, notFetched.contains("还没数据"))
        assertTrue("要指路去配对", notFetched.contains("配对"))

        // 真的取到 0 条：这不是「没取到」，也不能写成「还没数据」。
        val zero = PassActions.emptyListNote(stale = false, returned = 0, count = 0)
        assertTrue(zero, zero.contains("0 条"))
        assertTrue(zero, zero.contains("不是没取到"))
        assertFalse(zero, zero.contains("还没数据"))

        // 取到了却都不可追：说清楚是落地平线/缺方位，并带上真实的 TLE 龄。
        val unusable = PassActions.emptyListNote(
            stale = false,
            returned = 2,
            count = 2,
            tleAgeHours = 3.5,
        )
        assertTrue(unusable, unusable.contains("2 条"))
        assertTrue(unusable, unusable.contains("落地平线"))
        assertTrue("要带 TLE 龄", unusable.contains("3.5 小时"))
        assertFalse(unusable, unusable.contains("还没数据"))
    }

    @Test
    fun emptyListNoteKeepsTruncationAndStaleHonest() {
        // count > returned：回执被截断，不能替没带回的过境下结论。
        val truncated = PassActions.emptyListNote(stale = false, returned = 1, count = 9)
        assertTrue(truncated, truncated.contains("窗口内共 9 条"))
        assertTrue(truncated, truncated.contains("只带回 1 条"))

        // 一条都没带回但网关说窗口内有：也是截断，不是「真的没有」。
        val emptyButCount = PassActions.emptyListNote(
            stale = false,
            returned = 0,
            count = 4,
        )
        assertTrue(emptyButCount, emptyButCount.contains("窗口内有 4 条"))
        assertTrue(emptyButCount, emptyButCount.contains("一条都没带回"))

        // 陈旧时不拿旧年龄粉饰：只说明刷新失败并给重试入口。
        val stale = PassActions.emptyListNote(
            stale = true,
            returned = 3,
            count = 3,
            tleAgeHours = 0.1,
        )
        assertTrue(stale, stale.contains("刷新失败"))
        assertTrue("陈旧时不拿旧年龄粉饰", !stale.contains("分钟"))
        assertTrue(stale, stale.contains("重试刷新"))
    }
}
