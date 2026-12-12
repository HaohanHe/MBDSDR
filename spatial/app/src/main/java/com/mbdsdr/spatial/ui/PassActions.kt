package com.mbdsdr.spatial.ui

import com.mbdsdr.spatial.net.PassTarget
import com.mbdsdr.spatial.net.PassTrack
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
     */
    fun listCaption(stale: Boolean, tleAgeHours: Double? = null): String = when {
        stale -> "本地时间 · 上次结果（刷新失败，不是最新 TLE）"
        tleAgeHours == null || !tleAgeHours.isFinite() -> "本地时间 · 最新 TLE"
        tleAgeHours < 0.0 -> "本地时间 · TLE 历元在未来（本机/网关时钟可疑）"
        tleAgeHours < 1.0 -> "本地时间 · TLE 距今 " +
            Math.round(tleAgeHours * 60).toInt() + " 分钟"
        else -> "本地时间 · TLE 距今 " +
            String.format(Locale.US, "%.1f", tleAgeHours) + " 小时"
    }

    private fun formatDeg(value: Double): String =
        String.format(Locale.US, "%.0f", value)
}
