package com.mbdsdr.spatial.ui

import com.mbdsdr.spatial.net.DownlinkOption
import com.mbdsdr.spatial.net.PassTarget
import com.mbdsdr.spatial.net.PassTrack
import com.mbdsdr.spatial.net.TrackPoint
import java.util.Locale

/**
 * 一次「对准过境」请求：由工作台「今晚」行写入，天球消费后清空。
 *
 * 它只描述「该指向哪儿」，不携带任何硬件动作；天球消费时按同一套限幅
 * （方位归一到 [0,360)、高度夹到 0..89）落地。
 */
data class PassAimRequest(
    val name: String,
    val azDeg: Double,
    val altDeg: Double,
    val note: String,
)

/**
 * 「今晚」三条过境的可执行动作（判据 23 的入口之一：看得到就要做得到）。
 *
 * 全部是纯函数，时间由调用方给，不读时钟、不碰网关：
 * - 有轨迹且此刻在轨迹内 → 指向此刻真实位置；
 * - 有轨迹但还没开始 → 指向轨迹起点（升起点）；
 * - 轨迹已结束 → 不给请求（不许把观众指向一颗已经落下的卫星）；
 * - 只有升起点方位、没有轨迹 → 只报方位、高度写 0，并在说明里讲清楚。
 */
object PassActions {

    /** 方位归一：370 → 10、-10 → 350；非有限值返回 null。 */
    fun normalizeAz(azDeg: Double): Double? {
        if (!azDeg.isFinite()) return null
        val wrapped = azDeg % 360.0
        return if (wrapped < 0) wrapped + 360.0 else wrapped
    }

    /**
     * 对准请求；null = 这条过境现在没有可指的方向（已结束/名字空/数值非法）。
     */
    fun aimRequest(pass: PassTarget, nowUnix: Long): PassAimRequest? {
        val name = pass.name.trim()
        if (name.isEmpty()) return null
        val track = pass.track
        if (track.isNotEmpty()) {
            val endUnix = track.last().unix
            if (nowUnix > endUnix) return null
            val point = PassTrack.pointAt(track, nowUnix) ?: return null
            val az = normalizeAz(point.first) ?: return null
            val rawAlt = point.second
            if (!rawAlt.isFinite()) return null
            val alt = rawAlt.coerceIn(0.0, 89.0)
            val phase = if (nowUnix < track.first().unix) {
                "过境还没开始，指向升起点"
            } else {
                "过境中，指向此刻位置"
            }
            return PassAimRequest(
                name = name,
                azDeg = az,
                altDeg = alt,
                note = "已对准 $name：$phase（方位 ${formatDeg(az)}° / 高度 " +
                    "${formatDeg(alt)}°）。这里只改一次瞄准，不会自动跟随；" +
                    "要一路跟住，进工作台用「跟随过境」。",
            )
        }
        val az = normalizeAz(pass.riseAzDeg) ?: return null
        return PassAimRequest(
            name = name,
            azDeg = az,
            altDeg = 0.0,
            note = "已对准 $name 升起点方位（方位 ${formatDeg(az)}° / 高度 0°）。" +
                "这条过境没有轨迹数据，过境中的高度未知，不做猜测。",
        )
    }

    /** 下行频点（MHz）；缺频点/非法值返回 null——面板据此不预填、按钮置灰。 */
    fun presetMhz(pass: PassTarget): Double? {
        val hz = pass.downlinkHz ?: return null
        if (!hz.isFinite() || hz <= 0.0) return null
        val mhz = hz / 1_000_000.0
        return if (mhz.isFinite() && mhz > 0.0) mhz else null
    }

    /** 链路模式原样传给 SDR 面板；空串不猜默认解调。 */
    fun presetMode(pass: PassTarget): String? =
        pass.downlinkMode.trim().takeIf { it.isNotEmpty() }

    /** 「收听」是否可用：只有真的有下行频点才给入口。 */
    fun canListen(pass: PassTarget): Boolean = presetMhz(pass) != null

    /**
     * 有下行、但没替用户选时的那句话（多条公开下行）。
     *
     * 网关对多链路卫星（ISS 话音/分组/SSTV、QO-100 窄带/宽带）不再取第一条，
     * `downlink_hz` 为 null。如果界面只是把「收听」入口藏起来，用户会以为
     * 这颗星收不了——所以要写明条数与下一步（去桌面选链路）。
     */
    fun downlinkUnpickedNote(count: Int?): String? =
        count?.takeIf { it > 1 }?.let { "下行 $it 条，未替你选（工作台可挑一条）" }

    /** [downlinkUnpickedNote] 的过境版：已有唯一频点时不重复说。 */
    fun downlinkUnpickedNote(pass: PassTarget): String? =
        if (presetMhz(pass) != null) null else downlinkUnpickedNote(pass.downlinkCount)

    /**
     * 同一条消息的「带候选」版，用在空间够的地方（工作台过境行）。
     *
     * 只说「有 3 条」读者还得回桌面自己找；把模式列出来（nfm / packet /
     * sstv）才能判断此刻想听哪一条。频点不在这里列——工作台一行放不下，
     * 且频点以桌面选定链路后的回执为准。
     */
    fun downlinkUnpickedDetail(pass: PassTarget): String? {
        val count = pass.downlinkCount ?: return null
        if (presetMhz(pass) != null || count <= 1) return null
        val modes = pass.downlinkOptions
            .map { it.mode.trim() }
            .filter { it.isNotEmpty() }
            .distinct()
        return if (modes.isEmpty()) {
            "下行 $count 条，未替你选"
        } else {
            "下行 $count 条（${modes.joinToString(" / ")}），未替你选"
        }
    }

    /**
     * 多下行时的一条候选标签：「nfm 145.8000」。
     *
     * 频点缺测/非法返回 null——界面上不留一个点了也调不动的空壳按钮。
     */
    fun downlinkChoiceLabel(option: DownlinkOption): String? {
        val mhz = downlinkMhz(option) ?: return null
        val mode = option.mode.trim()
        val freq = String.format(Locale.US, "%.4f", mhz)
        return if (mode.isEmpty()) freq else "$mode $freq"
    }

    /**
     * 工作台「自己挑一条」的可点候选。
     *
     * 「未替你选」不等于「没得选」：光写一句「3 条」再让人回桌面选，
     * 头显独立使用时就是死路。这里把能调的那几条交给界面，选中一条后
     * 走与单链路「收听」完全相同的预填路径。
     */
    fun downlinkChoices(pass: PassTarget): List<DownlinkOption> =
        pass.downlinkOptions.filter { downlinkMhz(it) != null }

    /** 候选的频点（MHz）；缺测/非法返回 null（标签与预填共用同一换算口径）。 */
    fun downlinkMhz(option: DownlinkOption): Double? {
        val hz = option.freqHz ?: return null
        if (!hz.isFinite() || hz <= 0.0) return null
        val mhz = hz / 1_000_000.0
        return if (mhz.isFinite() && mhz > 0.0) mhz else null
    }

    /** 「今晚」一行此刻的状态：只按真实时间与 LOS 判，缺 LOS 就不猜。 */
    enum class RowState { BEFORE, LIVE, AFTER, UNKNOWN }

    /**
     * 行状态：`now` 在 AOS..LOS 内为正在过境，过 LOS 为已结束，未到 AOS 为
     * 还没开始。LOS 取 `pass.losUnix`，老回执没有就用轨迹末点；两者都没有
     * 返回 UNKNOWN——与其猜「已结束」，不如不标。
     */
    fun rowState(pass: PassTarget, nowUnix: Long): RowState {
        val los = pass.losUnix.takeIf { it > 0L }
            ?: pass.track.lastOrNull()?.unix
            ?: return RowState.UNKNOWN
        if (nowUnix <= 0L) return RowState.UNKNOWN
        return when {
            nowUnix < pass.riseUnix -> RowState.BEFORE
            nowUnix <= los -> RowState.LIVE
            else -> RowState.AFTER
        }
    }

    /** 行尾短标注：进行中/已结束；还没开始与状态未知都不标（不制造假状态）。 */
    fun rowNote(pass: PassTarget, nowUnix: Long): String? = when (rowState(pass, nowUnix)) {
        RowState.LIVE -> "进行中"
        RowState.AFTER -> "已结束"
        RowState.BEFORE, RowState.UNKNOWN -> null
    }

    /**
     * 「今晚」列表上方那行说明。
     *
     * 刷新失败但留着旧列表时，**不能**再写「最新 TLE」——那份过境可能已经是
     * 几小时前的；与 HUD 链路行的「（上次结果）」同一口径。
     *
     * [tleAgeHours] 是网关给的「最旧一条 TLE 历元距今小时数」：知道就说知道，
     * 老网关没给（null）才退回「最新 TLE」——这里的「最新」指最新取到，
     * 不是宣称 TLE 新鲜。负数代表历元在未来，属于时钟可疑，照实说。
     *
     * [hours]/[minAltDeg] 是这份列表的筛选口径（回执里的 `hours`/
     * `min_alt_deg`）：不写出来，读者会以为「没列出来 = 天上没有」，
     * 其实可能只是低于最低仰角或被窗口截掉。缺字段就不写，不替网关编口径。
     *
     * [shown]/[total]：「今晚」面板只放得下前几条，但可追的过境可能更多。
     * 截断必须写出来（「列前 3 条（本次可追 5 条）」），否则后两条凭空消失。
     */
    fun listCaption(
        stale: Boolean,
        tleAgeHours: Double? = null,
        hours: Double? = null,
        minAltDeg: Double? = null,
        shown: Int = 0,
        total: Int = 0,
    ): String {
        if (stale) return "本地时间 · 上次结果（刷新失败，不是最新 TLE）"
        val parts = mutableListOf("本地时间")
        criteriaText(hours, minAltDeg)?.let { parts.add(it) }
        parts.add(tleAgeCaption(tleAgeHours) ?: "最新 TLE")
        if (shown > 0 && total > shown) {
            parts.add("列前 $shown 条（本次可追 $total 条）")
        }
        return parts.joinToString(" · ")
    }

    /**
     * 列表的筛选口径一句话（「未来 24 小时 · 仰角 ≥10°」）；两项都没有就
     * 返回 null（老网关没给，不编）。
     */
    private fun criteriaText(hours: Double?, minAltDeg: Double?): String? {
        val window = hours?.takeIf { it.isFinite() && it > 0.0 }
            ?.let { "未来 ${numberText(it)} 小时" }
        val minAlt = minAltDeg?.takeIf { it.isFinite() }
            ?.let { "仰角 ≥${numberText(it)}°" }
        val items = listOfNotNull(window, minAlt)
        return if (items.isEmpty()) null else items.joinToString(" · ")
    }

    /** 整数值不带小数点（24.0 → 24），带小数的保留一位（6.5 → 6.5）。 */
    private fun numberText(value: Double): String =
        if (value == Math.floor(value) && Math.abs(value) < 1e9) {
            value.toLong().toString()
        } else {
            String.format(Locale.US, "%.1f", value)
        }

    /**
     * 「今晚」列表为空时的说明。三种空必须分开说，不能都写成「还没数据」：
     * - 没成功取过（[returned] == null）：说去配对/等读取；
     * - 取到了，但窗口内 0 条：是真没有，不是没取到；
     * - 取到了 N 条却一条都不可追：落地平线，或缺 AOS 方位/峰值。
     *
     * [count] 是网关的窗口总数（截断前）：比 [returned] 大时说明回执被截断，
     * 剩下那些过境这次没带回来，不能替它们下结论。
     */
    fun emptyListNote(
        stale: Boolean,
        returned: Int?,
        count: Int? = null,
        tleAgeHours: Double? = null,
        hours: Double? = null,
    ): String {
        val age = tleAgeCaption(tleAgeHours)
        val ageTail = if (age != null) "；$age" else ""
        if (stale) {
            return "过境刷新失败：上次结果里的过境也已落地平线，暂无可追的。" +
                "点「重试刷新」重新取（这不是最新 TLE）"
        }
        if (returned == null) {
            return "今晚的过境还没数据。配对电脑上的网关后，这里会列出三次过境；" +
                "没有数据时不会编造。"
        }
        if (returned <= 0) {
            val more = count?.takeIf { it > 0 }?.let {
                "（网关说窗口内有 $it 条，但这次回执一条都没带回）"
            } ?: ""
            val window = hours?.takeIf { it.isFinite() && it > 0.0 }
                ?.let { "未来 ${numberText(it)} 小时" } ?: "未来窗口"
            return "这次取到 0 条过境$more：$window 内没有过境（不是没取到）$ageTail"
        }
        val truncation = count?.takeIf { it > returned }?.let {
            "（窗口内共 $it 条，回执只带回 $returned 条）"
        } ?: ""
        return "这次取到的 $returned 条过境都已落地平线，或缺少 AOS 方位/峰值，" +
            "暂无可追的$truncation；等下一次刷新$ageTail"
    }

    /** [dopplerGate] 的结果：按钮能否点 + 「过境：X」后的短标注（null=不标）。 */
    data class DopplerGate(val enabled: Boolean, val note: String?)

    /**
     * 多普勒跟随的基准频点：网关给了唯一下行就用它，否则用用户刚挑的候选。
     *
     * 多链路星（ISS）的 `/passes` 不下发 `downlink_hz`（不替人挑）。用户在
     * 工作台点了「收听 packet 145.8250」之后，面板其实已经在正确的频点上
     * 接收；此时若还按「没有下行频点」把跟随禁用，就是把人卡在半路——刚选
     * 完却被告知没得选。用户没挑过仍返回 null：手动改频率不算「挑了链路」，
     * 不能凭空解锁一个会对错对象的跟随。
     */
    fun dopplerBaseHz(passDownlinkHz: Double?, pickedLinkHz: Double?): Double? {
        passDownlinkHz?.takeIf { it.isFinite() && it > 0.0 }?.let { return it }
        return pickedLinkHz?.takeIf { it.isFinite() && it > 0.0 }
    }

    /**
     * 只有「用户挑的那条链路属于这条过境」时才把频点交出去。
     *
     * 过境名对不上（换过境、列表刷新）就返回 null：拿上一颗星的频点算多普勒
     * 会算出一个数字，但对象是错的——有数比没数更危险。
     */
    fun pickedLinkHzFor(pickedPassName: String?, nextPassName: String,
                        pickedHz: Double?): Double? {
        if (pickedHz == null) return null
        val picked = pickedPassName?.trim().orEmpty()
        val next = nextPassName.trim()
        if (picked.isEmpty() || next.isEmpty() || picked != next) return null
        return pickedHz
    }

    /**
     * SDR 面板「多普勒跟随」此刻能不能点，以及「过境：X」后的状态标注。
     *
     * 只有轨迹覆盖此刻（AOS..LOS）才可点：AOS 前/ LOS 后按下去只会得到一句
     * 「不在轨迹范围内」，那是假入口。跟随中始终可点（用来停止）；没有下行
     * 频点或未在接收时也不可点。轨迹缺失/首尾倒挂（phase=null）不猜阶段，
     * 按钮禁用且不加标注。
     */
    fun dopplerGate(
        track: List<TrackPoint>,
        nowUnix: Long,
        hasDownlink: Boolean,
        receiving: Boolean,
        following: Boolean,
    ): DopplerGate {
        val phase = PassTrack.phase(track, nowUnix)
        // 单点轨迹也算「覆盖此刻」，但 `startDopplerFollow` 需要至少两个点
        // 才能算频移——这里同一口径，否则又是一扇点了才说「没有轨迹」的门。
        val hasTrackWindow = track.size >= 2
        val enabled = following ||
            (receiving && hasDownlink && hasTrackWindow &&
                phase == PassTrack.Phase.LIVE)
        val note = when (phase) {
            PassTrack.Phase.AFTER -> "已落地平线"
            PassTrack.Phase.BEFORE -> "未开始"
            PassTrack.Phase.LIVE, null -> null
        }
        return DopplerGate(enabled, note)
    }

    /**
     * TLE 年龄的一句话；不知道（老网关没给/非有限）返回 null。
     * 负数是历元在未来，属时钟可疑，照实说。
     *
     * 公开给 HUD「下一过境」行复用：那一行只报「数据几秒前」，而预报精度
     * 取决于 TLE 多旧——两件事不能只报一件。
     */
    fun tleAgeCaption(tleAgeHours: Double?): String? = when {
        tleAgeHours == null || !tleAgeHours.isFinite() -> null
        tleAgeHours < 0.0 -> "TLE 历元在未来（本机/网关时钟可疑）"
        tleAgeHours < 1.0 -> "TLE 距今 " +
            Math.round(tleAgeHours * 60).toInt() + " 分钟"
        else -> "TLE 距今 " +
            String.format(Locale.US, "%.1f", tleAgeHours) + " 小时"
    }

    private fun formatDeg(value: Double): String =
        String.format(Locale.US, "%.0f", value)
}
