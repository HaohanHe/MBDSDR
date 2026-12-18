package com.mbdsdr.spatial.net

import android.os.SystemClock
import com.google.gson.JsonArray
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.mbdsdr.spatial.data.StationFormat
import com.mbdsdr.spatial.sdr.SdrFormat
import com.mbdsdr.spatial.ui.FriendlyError
import java.time.Instant
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlin.math.acos
import kotlin.math.asin
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.sqrt

internal const val GATEWAY_AUTH_INVALID_MESSAGE = "鉴权失效，请重新配对"

/**
 * 头显侧「多设备网关」状态机（M4.1 UI 数据层）。
 *
 * 职责：保存地址/端口/设备 id（落盘）与配对码/token（仅进程内），调用只读
 * 客户端并把结果整理成人类可读的一行；任何失败都写进 status，不伪造成功。
 */
data class GatewayUiState(
    // 空 = 还没填；不再默认 127.0.0.1，避免头显把「自己」当成桌面网关。
    val host: String = "",
    val portText: String = "8771",
    val code: String = "",
    val deviceName: String = "头显",
    val role: String = "headset",
    val token: String = "",
    val paired: Boolean = false,
    /** 权威端已拒绝进程内 token；必须重新配对，不能按普通断网重试。 */
    val authInvalid: Boolean = false,
    val busy: Boolean = false,
    /** 正在局域网 UDP 发现桌面网关（发现期间禁用重复点击）。 */
    val discovering: Boolean = false,
    val status: String = "未配对：输入桌面地址（局域网 IP）与配对码",
    val panoramaText: String = "",
    val passesText: String = "",
    /** 上次成功取到 `/passes` 的本机 Unix 秒；HUD 用它报「数据年龄」。 */
    val passesUpdatedUnix: Long = 0L,
    /** 上次刷新失败但留有旧摘要：面板据此标注「未联网·上次结果」。 */
    val panoramaStale: Boolean = false,
    val passesStale: Boolean = false,
    /**
     * 返回过境里最旧一条 TLE 的历元距今小时数（`/passes.tle_age_hours`）。
     *
     * null = 老网关没给或解析不出——此时只能说「最新 TLE」（最新取到），
     * 不能编一个年龄；负数是历元在未来，说明时钟可疑。
     */
    val tleAgeHours: Double? = null,
    /**
     * 最近一次成功 `/passes` 回执里带回的过境条数；null = 本段连接还没取到过。
     *
     * 「今晚」列表为空时必须分得清三种情况：还没取过 / 窗口内真的 0 条 /
     * 取到的都不可追（已落地平线或缺 AOS 方位/峰值）。只看列表空，会把
     * 「取到但都不可追」说成「还没数据」。
     */
    val passesReturned: Int? = null,
    /** 同一回执的窗口内总数（`count`，截断前）；null = 老网关没给这个字段。 */
    val passesCount: Int? = null,
    /** 同一回执的过境窗口小时数（`hours`）；null = 老网关没给，不写窗口。 */
    val passesHours: Double? = null,
    /** 同一回执的最低仰角（`min_alt_deg`）；null = 老网关没给，不写筛选口径。 */
    val passesMinAltDeg: Double? = null,
    /** 权威端当前天空视图一行（`mbdsdr.sky-view/1`）；未取到时为空。 */
    val skyText: String = "",
    /** 上次成功取到 `/sky` 的本机 Unix 秒；0 = 本段连接尚无快照。 */
    val skyUpdatedUnix: Long = 0L,
    /** 天空快照已被权威端标陈旧或本次刷新失败但保留旧值。 */
    val skyStale: Boolean = false,
    /** 配对回执里的设备 id（判断 SDR 租约是不是本机持有）。 */
    val deviceId: String = "",
    /** SDR 授权一行（M4.2 客户端）；未取到时为空。 */
    val sdrText: String = "",
    val sdrHeld: Boolean = false,
    /** 仅从本机成功签发/续租的 v2 回执保留；只读状态不得填充。 */
    val sdrLeaseId: String = "",
    /** 桌面只读频谱快照一行（M2.6）；未取到时为空。 */
    val spectrumText: String = "",
    /** 快照功率轴映射成画柱高度 [0,1]；空 = 没取到/没有帧。 */
    val spectrumLevels: List<Float> = emptyList(),
    /** 桌面实时状态一行（站址/SDR/GNSS/租约/缺项）；未取到时为空。 */
    val statusText: String = "",
    /** 「此刻」硬件行专用摘要：不含 station 坐标。 */
    val hardwareText: String = "",
    /** 最近一次 /status 成功回执的本地时刻；null = 本段连接尚无新鲜快照。 */
    val statusUpdatedAtMs: Long? = null,
    /** 同一成功点的单调时钟毫秒；用于避免系统时钟回拨复活旧快照。 */
    val statusUpdatedElapsedMs: Long? = null,
    /** 桌面状态刷新失败但留有旧摘要：面板标注「未联网·上次结果」。 */
    val statusStale: Boolean = false,
    /** 两机融合位姿一行（M3.2 消费端）；未取到时为空。 */
    val fuseText: String = "",
    /** 融合位姿的可指向值（valid=true 且方位/高度合法才填）；供 HUD「按手机指」。 */
    val fusedAzDeg: Double? = null,
    val fusedAltDeg: Double? = null,
    /** 上次成功取到有效融合位姿的本机 Unix 秒；用于拒绝陈旧指向。 */
    val fuseUpdatedUnix: Long = 0L,
    /** 上次刷新融合失败但留有旧摘要：与全景/过境共用同一套陈旧文案。 */
    val fuseStale: Boolean = false,
    /** 权威端名册一行（角色·名称）；未取到时为空。 */
    val rosterText: String = "",
    /** 逐设备位姿一行（M3 消费端）；未取到时为空。 */
    val posesText: String = "",
    /** 下一条仍可追的过境（来自 `/passes` 的结构化字段）；空名 = 没有。 */
    val nextPassName: String = "",
    val nextPassRiseUnix: Long = 0L,
    val nextPassPeakUnix: Long = 0L,
    val nextPassRiseAzDeg: Double? = null,
    val nextPassMaxAltDeg: Double? = null,
    val nextPassDownlinkHz: Double? = null,
    val nextPassDownlinkMode: String = "",
    /** 下一条过境所属卫星的公开下行条数；多条时频点为空、界面写「未替你选」。 */
    val nextPassDownlinkCount: Int? = null,
    /** 下一条过境的公开下行候选（模式+频点）；用来把候选列出来而不只是报条数。 */
    val nextPassDownlinkOptions: List<DownlinkOption> = emptyList(),
    val nextPassTrack: List<TrackPoint> = emptyList(),
    /** 本次 `/passes` 里所有仍可追的过境（升序）；HUD「换过境」在这里循环。 */
    val passChoices: List<PassTarget> = emptyList(),
    val passChoiceIndex: Int = 0,
    /** 权威端 `/panorama` 的站址；头显无观测包时用它算天球（不是 0,0 假站）。 */
    val authorityLatDeg: Double? = null,
    val authorityLonDeg: Double? = null,
    /** 权威端站址来源（gnss/manual/其它）；null = 回执没说，HUD 写来源未知。 */
    val authoritySiteSource: String? = null,
    /**
     * 权威端 `/status.gnss.fix`：true 已定位 / false 只在线搜星 / null 未取到。
     *
     * 站址来源是 `gnss` 时，这个值决定 HUD 能不能写「GNSS」而不是
     * 「GNSS（未定位）」——坐标可能是上一次定位留下的。
     */
    val gnssFix: Boolean? = null,
    /**
     * 权威端 `/status.gnss.fix_age_s`：这个解有多旧（秒）；null = 未取到。
     *
     * 与 [gnssFix] 配套：fix=true 只说明解过，年龄才说明它是不是此刻的。
     */
    val gnssFixAgeS: Double? = null,
    /** 权威端全景的云量/气温一行；未取到时为空。 */
    val weatherText: String = "",
    /**
     * 权威端全景里的云量百分比；缺测/越界为 null。
     *
     * 叙事层要一个真数字，但绝不能从 [weatherText] 里反解字符串：
     * 这里与 [GatewayFormat.weatherLine] 共用同一套校验，二者不会打架。
     */
    val weatherCloudPct: Int? = null,
    /** 观星指数一行（含未知原因）；未取到时为空。HUD 直接显示，不重算分档。 */
    val stargazingText: String = "",
    /** 「今夜」一行：流星雨/极光；未取到时为空。 */
    val tonightText: String = "",
    /** 权威端时钟一行（at_utc + 时基 + 取数时差）；未取到时为空。 */
    val authorityClockText: String = "",
)

private data class PanoramaBits(
    val summary: String,
    val site: Pair<Double, Double>?,
    val siteSource: String?,
    val weather: String,
    val cloudPct: Int?,
    val stargazing: String,
    val tonight: String,
    val clock: String,
)

/**
 * 过境轨迹的一个采样点（时刻/方位/仰角 + 可选径向速度）。
 * 来自权威端 SGP4；`rangeRateKmS` 缺失就是缺测，不补 0、不据此算多普勒。
 */
data class TrackPoint(
    val unix: Long,
    val azDeg: Double,
    val elDeg: Double,
    val rangeRateKmS: Double? = null,
)

/**
 * 一条公开下行的候选（`/passes` 的 `downlink_options`）：模式 + 频点。
 * 频点缺测就是 null（不替它编一个能调的数字）。
 */
data class DownlinkOption(val mode: String, val freqHz: Double?)

/** 一条可指向的过境：AOS 方位 + 最高仰角；不猜 AOS 以外的方位。 */
data class PassTarget(
    val name: String,
    val riseUnix: Long,
    val peakUnix: Long,
    val riseAzDeg: Double,
    val maxAltDeg: Double,
    val downlinkHz: Double?,
    val downlinkMode: String,
    val track: List<TrackPoint> = emptyList(),
    /** LOS（落地平线）Unix 秒；老回执没有 set_unix 时为 0，由调用方退回轨迹末点。 */
    val losUnix: Long = 0L,
    /**
     * 该星在目录里的公开下行条数；null = 老网关没给。
     *
     * 多条时网关不会替我们挑一条（`downlinkHz` 为 null），界面上要写明
     * 「有 N 条公开下行，未替你选」——否则用户只看到没有「收听」入口，
     * 会以为这颗星不能听。放在末尾是为了不打断既有按位置构造的调用点。
     */
    val downlinkCount: Int? = null,
    /** 多下行时的候选清单（单链路一项、查不到为空）；用来把「哪几条」写出来。 */
    val downlinkOptions: List<DownlinkOption> = emptyList(),
)

/**
 * 轨迹插值：在单位球面上按最短大圆路径插值（slerp），超出首尾就夹到端点（不向外推）。
 *
 * 为什么不是 az/el 线性插值
 * ------------------------
 * 过顶时方位角在相邻采样点之间扫得最快，直接插方位角会把圆弧当直线弦：
 * 旧 24 点 + 线性插值在单条 73° ISS 过境上 max 2.0°、全 48 h max 5.76°。
 * 球面插值只在两个方向之间走大圆，低仰角与过顶都不再有「方位角弦高」；
 * 配合网关按 ≤2° 角步长自适应整秒采样，过顶误差压到 0.1° 量级。
 */
object PassTrack {
    fun pointAt(track: List<TrackPoint>, unix: Long): Pair<Double, Double>? {
        if (track.isEmpty()) return null
        if (unix <= track.first().unix) return track.first().azDeg to track.first().elDeg
        if (unix >= track.last().unix) return track.last().azDeg to track.last().elDeg
        for (i in 1 until track.size) {
            val b = track[i]
            if (unix <= b.unix) {
                val a = track[i - 1]
                val span = (b.unix - a.unix).toDouble()
                if (span <= 0.0) return b.azDeg to b.elDeg
                val f = (unix - a.unix) / span
                if (!a.azDeg.isFinite() || !a.elDeg.isFinite() ||
                    !b.azDeg.isFinite() || !b.elDeg.isFinite()
                ) {
                    // 非有限采样不参与球面插值；保留旧端点的可诊断性。
                    return b.azDeg to b.elDeg
                }
                return sphericalPointAt(a, b, f)
            }
        }
        return track.last().azDeg to track.last().elDeg
    }

    /** 方位/高度 → 单位向量：北 = -Z、东 = +X、天顶 = +Y。 */
    private fun unitVector(azDeg: Double, elDeg: Double): DoubleArray {
        val a = Math.toRadians(azDeg)
        val e = Math.toRadians(elDeg)
        return doubleArrayOf(
            sin(a) * cos(e),
            sin(e),
            -cos(a) * cos(e),
        )
    }

    /** 两个地平方向之间的球面插值；退化时用归一化线性插值兜底。 */
    private fun sphericalPointAt(a: TrackPoint, b: TrackPoint, f: Double): Pair<Double, Double> {
        val v1 = unitVector(a.azDeg, a.elDeg)
        val v2 = unitVector(b.azDeg, b.elDeg)
        val dot = (v1[0] * v2[0] + v1[1] * v2[1] + v1[2] * v2[2])
            .coerceIn(-1.0, 1.0)
        val v: DoubleArray = when {
            dot > 0.999999 -> doubleArrayOf(
                v1[0] + (v2[0] - v1[0]) * f,
                v1[1] + (v2[1] - v1[1]) * f,
                v1[2] + (v2[2] - v1[2]) * f,
            )
            dot < -0.999999 -> v1
            else -> {
                val omega = acos(dot)
                val s = sin(omega)
                val c1 = sin((1.0 - f) * omega) / s
                val c2 = sin(f * omega) / s
                doubleArrayOf(
                    c1 * v1[0] + c2 * v2[0],
                    c1 * v1[1] + c2 * v2[1],
                    c1 * v1[2] + c2 * v2[2],
                )
            }
        }
        val len = sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        if (!len.isFinite() || len <= 1e-12) return a.azDeg to a.elDeg
        val x = v[0] / len
        val y = v[1] / len
        val z = v[2] / len
        val alt = Math.toDegrees(asin(y.coerceIn(-1.0, 1.0)))
        val az = ((Math.toDegrees(atan2(x, -z)) % 360.0) + 360.0) % 360.0
        return az to alt
    }

    /** 一条过境相对「此刻」的阶段：还没起飞 / 时间窗内 / 已经结束。 */
    enum class Phase { BEFORE, LIVE, AFTER }

    /**
     * 用首尾采样时刻判断阶段。空轨迹、或首尾时刻倒挂时返回 null——
     * 没有可信时间就不编阶段，也不据此说「过境中」。
     */
    fun phase(track: List<TrackPoint>, unix: Long): Phase? {
        if (track.isEmpty()) return null
        val first = track.first().unix
        val last = track.last().unix
        if (last < first) return null
        return when {
            unix < first -> Phase.BEFORE
            unix > last -> Phase.AFTER
            else -> Phase.LIVE
        }
    }

    /**
     * 此刻天上可见的卫星位置：**只在轨迹时间窗内**、且高度 ≥ [minAltDeg] 时返回。
     * 轨迹外返回 null 而不是夹端点——那是「过境还没开始/已经结束」，
     * 不是卫星停在地平线上不动。
     */
    fun visiblePoint(
        track: List<TrackPoint>,
        unix: Long,
        minAltDeg: Double = 0.0,
    ): Pair<Double, Double>? {
        if (track.isEmpty()) return null
        if (unix < track.first().unix || unix > track.last().unix) return null
        val point = pointAt(track, unix) ?: return null
        if (!point.first.isFinite() || !point.second.isFinite()) return null
        if (point.second < minAltDeg) return null
        return point
    }

    /**
     * 整条过境在地平线以上的可见弧（按时间顺序）——用来在天球上画「它从哪来、到哪去」。
     * 低于地平线或非有限的采样直接跳过；空轨迹给空表，不补点、不外推。
     */
    fun visibleArc(
        track: List<TrackPoint>,
        horizonDeg: Double = 0.0,
    ): List<Pair<Double, Double>> {
        if (track.isEmpty() || !horizonDeg.isFinite()) return emptyList()
        val out = ArrayList<Pair<Double, Double>>(track.size)
        for (point in track) {
            if (!point.azDeg.isFinite() || !point.elDeg.isFinite()) continue
            if (point.elDeg < horizonDeg) continue
            out.add(point.azDeg to point.elDeg)
        }
        return out
    }

    /** 径向速度（km/s，远离为正）线性插值；任一端缺测返回 null。 */
    fun rangeRateAt(track: List<TrackPoint>, unix: Long): Double? {
        if (track.isEmpty()) return null
        val first = track.first()
        val last = track.last()
        if (unix <= first.unix) return first.rangeRateKmS
        if (unix >= last.unix) return last.rangeRateKmS
        for (i in 1 until track.size) {
            val b = track[i]
            if (unix <= b.unix) {
                val a = track[i - 1]
                val ra = a.rangeRateKmS ?: return null
                val rb = b.rangeRateKmS ?: return null
                val span = (b.unix - a.unix).toDouble()
                if (span <= 0.0) return rb
                return ra + (rb - ra) * ((unix - a.unix) / span)
            }
        }
        return last.rangeRateKmS
    }

    /**
     * 多普勒频移（Hz）：`f_d = -v_r/c · f0`，卫星远离为负。
     * 径向速度缺测或频率非法时返回 null，不按 0 偏移冒充。
     */
    fun dopplerHz(track: List<TrackPoint>, unix: Long, freqHz: Double): Double? {
        if (!freqHz.isFinite() || freqHz <= 0.0) return null
        val rr = rangeRateAt(track, unix) ?: return null
        return -rr * 1000.0 / SPEED_OF_LIGHT_MPS * freqHz
    }

    private const val SPEED_OF_LIGHT_MPS = 299_792_458.0
}

/** 把网关 JSON 压成一行摘要；缺字段写「—」，不猜值。 */
object GatewayFormat {

    /** 与「此刻」硬件行/桌面状态行共用的过期文案；HUD 不再另造说法。 */
    const val STALE_AGE_TAG = "（状态已陈旧）"
    /** 与全景/过境面板共用的断网文案。 */
    const val STALE_OFFLINE_TAG = "（未联网·上次结果）"

    /** 数据年龄（秒级/分钟级）；没有成功时间戳时返回 null，不拿 0 冒充新鲜。 */
    fun dataAgeText(nowUnix: Long, updatedUnix: Long): String? {
        if (updatedUnix <= 0L) return null
        val age = (nowUnix - updatedUnix).coerceAtLeast(0L)
        return when {
            age < 60L -> "${age} 秒前"
            age < 3600L -> "${age / 60} 分 ${age % 60} 秒前"
            else -> "${age / 3600} 小时 ${(age % 3600) / 60} 分前"
        }
    }

    /**
     * 统一的新鲜度后缀：` · 数据 3 秒前`；
     * 断网或超过 TTL 时追加与其它面板相同的标签，避免 HUD 自造措辞。
     */
    fun freshnessSuffix(
        nowUnix: Long,
        updatedUnix: Long,
        ttlSec: Long,
        stale: Boolean,
        unknownText: String = "数据时间未知",
    ): String {
        val age = dataAgeText(nowUnix, updatedUnix)
        val tag = when {
            stale -> STALE_OFFLINE_TAG
            updatedUnix > 0L && nowUnix - updatedUnix > ttlSec -> STALE_AGE_TAG
            else -> ""
        }
        return when {
            age == null && stale -> " · $unknownText$STALE_OFFLINE_TAG"
            age == null -> " · $unknownText"
            tag.isNotEmpty() -> " · 数据 $age$tag"
            else -> " · 数据 $age"
        }
    }

    /**
     * HUD「按手机指」失败原因：先说清没做成什么，再说现在能做什么。
     * 融合阈值与面板/HUD 共用 [GatewayController.FUSE_TTL_SEC]。
     */
    fun fuseAimFailure(state: GatewayUiState, nowUnix: Long): String {
        if (state.fusedAzDeg == null || state.fusedAltDeg == null) {
            return "没改瞄准：还没有可用的融合位姿。" +
                "现在可回工作台「网关 → 刷新融合」，并在手机上完成一次指向后再试。"
        }
        if (state.fuseUpdatedUnix <= 0L) {
            return "没改瞄准：融合位姿缺时间戳，不能判断新鲜度。" +
                "现在可回工作台「刷新融合」重新取一次。"
        }
        val age = nowUnix - state.fuseUpdatedUnix
        if (age < -5L) {
            return "没改瞄准：融合位姿时间在未来（两机时基不一致）。" +
                "现在可先对齐两机时钟，再回工作台「刷新融合」。"
        }
        val ageText = dataAgeText(nowUnix, state.fuseUpdatedUnix) ?: "时间未知"
        return "没改瞄准：融合位姿$STALE_AGE_TAG（$ageText，阈值 " +
            "${GatewayController.FUSE_TTL_SEC} 秒）。" +
            "现在可回工作台「刷新融合」再试，或改用手部/步进瞄准。"
    }

    private fun num(obj: JsonObject?, key: String): Double? {
        val el: JsonElement = obj?.get(key) ?: return null
        if (!el.isJsonPrimitive || !el.asJsonPrimitive.isNumber) return null
        val v = el.asDouble
        return if (v.isFinite()) v else null
    }

    private fun boolAt(obj: JsonObject?, key: String): Boolean? {
        val el: JsonElement = obj?.get(key) ?: return null
        if (!el.isJsonPrimitive || !el.asJsonPrimitive.isBoolean) return null
        return el.asBoolean
    }

    private fun intAt(obj: JsonObject?, key: String): Int? =
        num(obj, key)?.takeIf {
            it >= Int.MIN_VALUE && it <= Int.MAX_VALUE && it % 1.0 == 0.0
        }?.toInt()

    private fun decimalText(value: Double?): String =
        value?.toBigDecimal()?.stripTrailingZeros()?.toPlainString() ?: "—"

    private fun utcClock(value: String?): String? =
        value?.substringAfter('T', "")?.take(8)?.takeIf { it.length == 8 }

    private fun objectAt(obj: JsonObject?, key: String): JsonObject? =
        obj?.get(key)?.takeIf { it.isJsonObject }?.asJsonObject

    private fun stringAt(obj: JsonObject?, key: String): String? {
        val el = obj?.get(key) ?: return null
        if (!el.isJsonPrimitive || !el.asJsonPrimitive.isString) return null
        return el.asString.trim().takeIf { it.isNotEmpty() }
    }

    private fun strings(arr: JsonArray?): List<String> =
        arr?.mapNotNull {
            if (it.isJsonPrimitive && it.asJsonPrimitive.isString) it.asString else null
        }?.filter { it.isNotBlank() } ?: emptyList()

    /** `/status` 的完整信封；缺字段的截断/旧版回执不能刷新健康状态。 */
    fun isDesktopStatusEnvelope(json: JsonObject): Boolean {
        if (stringAt(json, "schema") != "mbdsdr.desktop-status/1" ||
            stringAt(json, "authority") != "desktop" ||
            desktopStatusAtMs(json) == null ||
            !json.has("station") || !json.has("sdr") || !json.has("gnss") ||
            json.get("missing")?.isJsonArray != true
        ) return false
        return listOf("station", "sdr", "gnss").all { key ->
            val value = json.get(key)
            value == null || value.isJsonNull || value.isJsonObject
        }
    }

    fun desktopStatusAtMs(json: JsonObject): Long? = runCatching {
        Instant.parse(stringAt(json, "at_utc") ?: error("missing at_utc")).toEpochMilli()
    }.getOrNull()

    /** 新鲜不仅指回执新，还指硬件数据时间没有过期；设备时钟可偏差最多 30 秒。 */
    fun isDesktopStatusFresh(json: JsonObject, nowMs: Long): Boolean {
        if (!isDesktopStatusEnvelope(json)) return false
        fun fresh(timestamp: String?): Boolean {
            val at = runCatching { Instant.parse(timestamp ?: error("missing")) }.getOrNull()
                ?: return false
            val age = nowMs - at.toEpochMilli()
            return age in -30_000L..GatewayController.STATUS_TTL_MS
        }
        fun hardwareFresh(hardware: JsonObject?, required: Boolean): Boolean {
            val timestamp = hardware?.get("last_update_utc")
            if (timestamp == null || timestamp.isJsonNull) return !required
            return fresh(stringAt(hardware, "last_update_utc"))
        }
        if (!fresh(stringAt(json, "at_utc"))) return false
        val sdr = objectAt(json, "sdr")
        if (!hardwareFresh(sdr, boolAt(sdr, "connected") == true)) return false
        val gnss = objectAt(json, "gnss")
        return hardwareFresh(gnss, boolAt(gnss, "fix") == true)
    }

    fun panoramaSummary(json: JsonObject): String {
        val (lat, lon) = siteFix(json) ?: (null to null)
        val siteText = if (lat != null && lon != null) {
            String.format(java.util.Locale.US, "%.2f, %.2f", lat, lon)
        } else "—"
        val sunAlt = num(json.getAsJsonObject("sun"), "alt_deg")
        val sunText = sunAlt?.let { String.format(java.util.Locale.US, "%.1f°", it) } ?: "—"
        val missing = strings(json.getAsJsonArray("missing"))
        val missingText = if (missing.isEmpty()) "—" else missing.joinToString(", ")
        val base = "站址 $siteText · 太阳高度 $sunText · " +
            "${stargazingIndexSummary(json)} · 缺项 $missingText"
        val astro = astroLine(json)
        return if (astro.isBlank()) base else "$base · $astro"
    }

    /** `/panorama` 的站址；缺项/越界返回 null，不拿 0,0 冒充。 */
    fun siteFix(json: JsonObject): Pair<Double, Double>? {
        val siteEl = json.get("site") ?: return null
        if (siteEl.isJsonNull) return null
        // 类型错误属于协议失败（保留上次结果并标 stale），不能静默当成「无站址」。
        if (!siteEl.isJsonObject) throw IllegalArgumentException("site 不是 JSON 对象")
        val site = siteEl.asJsonObject
        val lat = num(site, "lat_deg") ?: return null
        val lon = num(site, "lon_deg") ?: return null
        if (!lat.isFinite() || !lon.isFinite()) return null
        if (lat < -90.0 || lat > 90.0 || lon < -180.0 || lon > 180.0) return null
        return lat to lon
    }

    /**
     * `/panorama` 的站址来源（`gnss` / `manual` / `none`）。
     *
     * 优先读新字段 `site.source_kind`（严格三态）；老网关只有 `site.source`
     * 说明文字（如「桌面权威端」「GNSS COM6」），**只有它本身就是三态词时**才采用，
     * 否则返回 null → HUD 写「来源未知」。不把说明文字硬翻译成 GNSS。
     */
    fun siteSource(json: JsonObject): String? {
        val siteEl = json.get("site") ?: return null
        if (siteEl.isJsonNull) return null
        if (!siteEl.isJsonObject) throw IllegalArgumentException("site 不是 JSON 对象")
        return sourceKindOf(siteEl.asJsonObject)
    }

    /**
     * `/status` 的站址来源（`station.source_kind`）。
     *
     * 与 `/panorama` 同一严格三态与同一归一化（老网关的 `station.source`
     * 只有本身是三态词时才采用）；缺字段/类型不对 → null，调用方写「未知」，
     * **不默认 GNSS**。站址为 null 时也返回 null。
     */
    fun stationSource(json: JsonObject): String? {
        val stationEl = json.get("station") ?: return null
        if (stationEl.isJsonNull || !stationEl.isJsonObject) return null
        return sourceKindOf(stationEl.asJsonObject)
    }

    /**
     * `/status.gnss.fix`：true 已定位 / false 只在线搜星 / null 未知。
     *
     * 只有布尔才算数；缺字段、`null`、字符串 `"true"` 一律 null——「不知道」
     * 不能被读成「已定位」，否则 HUD 会把上次定位的坐标当成此刻位置。
     */
    fun gnssFix(json: JsonObject): Boolean? = boolAt(objectAt(json, "gnss"), "fix")

    /**
     * `/status.gnss.fix_age_s`：定位年龄（秒）；非有限数值一律 null。
     *
     * 与 `gnssFix` 同源不同义：fix 说的是「有没有解」，这里是「这个解多旧」。
     * 串口还连着但不再出 NMEA 时 fix 仍是 true、年龄一直涨——HUD 必须能看到它，
     * 否则「已定位」会被读成「此刻就在这」。
     */
    fun gnssFixAgeS(json: JsonObject): Double? = num(objectAt(json, "gnss"), "fix_age_s")


    /** 三态归一化：`source_kind` 优先，其次接受本身是三态词的老 `source`。 */
    private fun sourceKindOf(source: JsonObject): String? {
        val kind = stringAt(source, "source_kind")?.trim()?.lowercase()
        if (kind != null && kind in SITE_SOURCE_KINDS) return kind
        val legacy = stringAt(source, "source")?.trim()?.lowercase()
        return legacy?.takeIf { it in SITE_SOURCE_KINDS }
    }

    private val SITE_SOURCE_KINDS = setOf("gnss", "manual", "none")

    fun stargazingIndexSummary(json: JsonObject): String {
        val index = objectAt(objectAt(json, "tonight"), "index")
        val reason = stringAt(index, "reason")
        fun unknown(): String = if (reason != null) {
            "观星指数 未知 · $reason"
        } else {
            "观星指数 未知"
        }
        if (index == null) return unknown()
        val known = index.get("known")?.takeIf { it.isJsonPrimitive }
            ?.asJsonPrimitive?.isBoolean == true &&
            index.getAsJsonPrimitive("known").asBoolean
        val score = num(index, "score")
        if (!known || score == null || score !in 0.0..100.0) return unknown()
        // 权威端现在给中文 level_zh；兼容旧回执的英文 level，别把已知说成未知。
        val level = stringAt(index, "level_zh") ?: when (stringAt(index, "level")) {
            "excellent" -> "极佳"
            "good" -> "良好"
            "fair" -> "一般"
            "poor" -> "较差"
            "bad" -> "不适合"
            else -> return unknown()
        }
        val scoreText = String.format(java.util.Locale.US, "%.1f", score)
        val detail = stringAt(index, "text")?.let { " · $it" }.orEmpty()
        return "观星指数 $scoreText · $level$detail"
    }

    /** 权威端 tonight.astro 一行；只转述 text/at/source，不重算分档。 */
    fun astroLine(json: JsonObject): String {
        val tonight = objectAt(json, "tonight") ?: return ""
        val astroEl = tonight.get("astro") ?: return ""
        if (astroEl.isJsonNull) return ""
        if (!astroEl.isJsonObject) return "视宁度/透明度 未知（回执格式错误）"
        val astro = astroEl.asJsonObject
        val detail = stringAt(astro, "text")
        if (boolAt(astro, "known") == true && detail != null) {
            val at = stringAt(astro, "at") ?: "—"
            val source = stringAt(astro, "source") ?: "—"
            return "天文天气 $detail（预报 $at，来源 $source，非实测）"
        }
        val reason = stringAt(astro, "reason")
        return if (reason != null) "视宁度/透明度 未知 · $reason" else "视宁度/透明度 未知"
    }

    /** 云量百分比；缺测、非布尔 known、越界一律 null，不填 0、不按晴天假设。 */
    fun cloudPercent(json: JsonObject): Int? {
        val weather = objectAt(json, "weather") ?: return null
        val cloud = validCloud(weather) ?: return null
        return Math.round(cloud).toInt()
    }

    /** weather 段的统一校验：known 必须为 true 且云量在 0..100。 */
    private fun validCloud(weather: JsonObject): Double? {
        val known = weather.get("known")?.takeIf { it.isJsonPrimitive }
            ?.asJsonPrimitive?.isBoolean == true &&
            weather.getAsJsonPrimitive("known").asBoolean
        val cloud = num(weather, "cloud_cover_pct")
        if (!known || cloud == null || cloud !in 0.0..100.0) return null
        return cloud
    }

    /** 云量/气温一行；缺测写缺测并带权威端给出的原因，不按晴天假设。 */
    fun weatherLine(json: JsonObject): String {
        val weather = objectAt(json, "weather")
            ?: return "云量缺测（回执缺 weather）"
        val cloud = validCloud(weather)
        if (cloud == null) {
            val reason = stringAt(weather, "reason")
            return if (reason.isNullOrBlank()) "云量缺测" else "云量缺测（$reason）"
        }
        val temp = num(weather, "temperature_c")
        val tempText = temp?.let {
            " · " + String.format(java.util.Locale.US, "%.1f", it) + "°C"
        }.orEmpty()
        return "云量 " + String.format(java.util.Locale.US, "%.0f", cloud) + "%" + tempText
    }

    /**
     * 权威端时钟一行：`at_utc` + `time_source` + 取数时差。
     *
     * 时差 = 本机「现在」− 权威端 `at_utc`，**含 HTTP 往返延迟**，只作「两边时钟
     * 大概差多少」的提示，不是 NTP 校准；≤5 s 只写「≤5 s」。缺 `at_utc` 或
     * 解析失败返回空串——不猜时间。
     */
    fun authorityClockLine(json: JsonObject, localUnixSec: Long): String {
        val raw = stringAt(json, "at_utc") ?: return ""
        val at = runCatching { java.time.Instant.parse(raw).epochSecond }.getOrNull()
            ?: return ""
        val source = when (val tag = stringAt(json, "time_source")) {
            null -> ""
            "time_engine" -> "权威端时基"
            "wall_clock" -> "本机时钟"
            else -> tag
        }
        val drift = if (localUnixSec > 0L) localUnixSec - at else null
        val driftText = when {
            drift == null -> ""
            kotlin.math.abs(drift) <= 5L -> " · 取数时差 ≤5 s"
            drift > 0L -> " · 取数时差 +$drift s"
            else -> " · 取数时差 $drift s"
        }
        val sourceText = if (source.isBlank()) "" else "（$source）"
        return "权威端 $raw$sourceText$driftText"
    }

    /** 「今夜」一行：流星雨与极光；缺项写未知，不编造。 */
    fun tonightLine(json: JsonObject): String {
        val tonight = objectAt(json, "tonight") ?: return ""
        val showers = objectAt(tonight, "meteor_showers")
        val showerText = if (showers?.get("known")?.takeIf { it.isJsonPrimitive }
                ?.asJsonPrimitive?.isBoolean == true &&
            showers.getAsJsonPrimitive("known").asBoolean) {
            stringAt(showers, "text")?.takeIf { it.isNotBlank() } ?: "流星雨 未知"
        } else {
            "流星雨 未知"
        }
        val aurora = objectAt(tonight, "aurora")
        val auroraText = if (aurora?.get("known")?.takeIf { it.isJsonPrimitive }
                ?.asJsonPrimitive?.isBoolean == true &&
            aurora.getAsJsonPrimitive("known").asBoolean) {
            val chance = num(aurora, "chance")
            if (chance != null) {
                "极光 " + String.format(java.util.Locale.US, "%.0f", chance) + "%"
            } else {
                "极光 已知"
            }
        } else {
            "极光 未知"
        }
        val astro = astroLine(json)
        return if (astro.isBlank()) "$showerText · $auroraText"
        else "$showerText · $auroraText · $astro"
    }

    fun rosterSummary(json: JsonObject): String {
        val arr = json.getAsJsonArray("devices") ?: return "名册：回执缺 devices"
        if (arr.size() == 0) return "名册为空"
        val rows = mutableListOf<String>()
        for (el in arr) {
            if (!el.isJsonObject) continue
            val d = el.asJsonObject
            val role = d.get("role")?.takeIf { it.isJsonPrimitive }?.asString.orEmpty()
            val name = d.get("name")?.takeIf { it.isJsonPrimitive }?.asString
                ?.takeIf { it.isNotBlank() } ?: "未命名"
            rows.add("${roleLabel(role)}·$name")
        }
        return "名册 ${arr.size()} 台：" + rows.joinToString(" / ")
    }

    /** 网关角色 → 中文短标签；未知角色原样保留（不猜）。 */
    private fun roleLabel(role: String): String = when (role) {
        "lens" -> "镜头"
        "eyepiece" -> "目镜"
        "handheld" -> "手持"
        "headset" -> "头显"
        else -> if (role.isBlank()) "未知角色" else role
    }

    /**
     * 逐设备位姿一行：`镜头·方位 76.9° 高度 0.0° ±1.0°`；
     * 目镜带识别时追加 `·星名 HIP 91262 0.35°`。空列表如实说没有上报。
     */
    fun posesSummary(json: JsonObject): String {
        val arr = json.getAsJsonArray("poses") ?: return "位姿：回执缺 poses"
        if (arr.size() == 0) return "位姿：没有上报"
        val rows = mutableListOf<String>()
        for (el in arr) {
            if (!el.isJsonObject) continue
            val p = el.asJsonObject
            val role = p.get("role")?.takeIf { it.isJsonPrimitive }?.asString.orEmpty()
            fun fmt(v: Double?): String =
                v?.let { String.format(java.util.Locale.US, "%.1f°", it) } ?: "—"
            val row = StringBuilder()
            row.append(roleLabel(role)).append("·方位 ").append(fmt(num(p, "az_deg")))
                .append(" 高度 ").append(fmt(num(p, "alt_deg")))
                .append(" ±").append(fmt(num(p, "accuracy_deg")))
            val id = p.get("identification")?.takeIf { it.isJsonObject }?.asJsonObject
            val name = id?.get("name")?.takeIf { it.isJsonPrimitive }?.asString
                ?.takeIf { it.isNotBlank() }
            if (name != null && id != null) {
                val hip = id.get("hip")?.takeIf {
                    it.isJsonPrimitive && it.asJsonPrimitive.isNumber
                }?.asInt
                row.append("·").append(name)
                if (hip != null) row.append(" HIP ").append(hip)
                num(id, "separation_deg")?.let {
                    row.append(" ").append(
                        String.format(java.util.Locale.US, "%.2f°", it))
                }
            }
            rows.add(row.toString())
        }
        return "位姿 ${rows.size} 条：" + rows.joinToString(" / ")
    }

    fun passesSummary(json: JsonObject, limit: Int = 3): String {        val passes = json.getAsJsonArray("passes") ?: return "无过境数据"
        val count = json.get("count")?.takeIf { it.isJsonPrimitive }?.asInt ?: passes.size()
        // 「0 条」没有窗口就是一句空话：未来 6 小时没有与未来 24 小时没有，
        // 完全两回事。窗口取自回执的 hours（桌面默认 24），缺失才退回老文案。
        if (passes.size() == 0) {
            val hours = num(json, "hours")?.takeIf { it > 0.0 }
            if (hours == null) return "过境 0 条（检查 TLE 与站址）"
            return "未来 ${decimalText(hours)} 小时 0 条过境（检查 TLE 与站址）"
        }
        val rows = mutableListOf<String>()
        for (i in 0 until minOf(limit, passes.size())) {
            val el = passes.get(i)
            if (!el.isJsonObject) continue
            val p = el.asJsonObject
            val name = p.get("name")?.takeIf { it.isJsonPrimitive }?.asString
                ?.takeIf { it.isNotBlank() } ?: "未命名"
            val rise = p.get("rise_utc")?.takeIf { it.isJsonPrimitive }?.asString
                ?.substringAfter('T', "")?.take(5)?.takeIf { it.length == 5 } ?: "—"
            // 这条是权威端给的 UTC 时刻（工作台「今晚」才用本机时区）：
            // 不标 Z 会被读成本地时间（手机侧同一字段一直写 12:34Z）。
            val riseText = if (rise == "—") rise else rise + "Z"
            val alt = num(p, "max_alt_deg")
            val altText = alt?.let { String.format(java.util.Locale.US, "%.0f°", it) } ?: "—"
            rows.add("$name $riseText 最高 $altText")
        }
        // count 是窗口内的过境总数，rows 只是这次带回来的前几条：两者不等就要
        // 加省略号，否则「过境 10 条：A / B / C」会让人以为只找到 3 次。
        val more = if (count > rows.size) " …" else ""
        // 筛选口径跟在条数后面：网关面板是用户核对「为什么只有这几条」的地方，
        // 与工作台抬头同一信息；老网关没给就不写。
        val criteria = passCriteria(json)?.let { "（$it）" }.orEmpty()
        return "过境 $count 条$criteria：" + rows.joinToString(" / ") + more
    }

    /** 列表筛选口径（「未来 24 小时 · 仰角 ≥10°」）；两项都没有返回 null。 */
    private fun passCriteria(json: JsonObject): String? {
        val window = passesHours(json)?.let { "未来 ${decimalText(it)} 小时" }
        val minAlt = passesMinAltDeg(json)?.let { "仰角 ≥${decimalText(it)}°" }
        val items = listOfNotNull(window, minAlt)
        return if (items.isEmpty()) null else items.joinToString(" · ")
    }

    /**
     * `/passes.tle_age_hours`：这批过境里最旧一条 TLE 的历元距今小时数。
     *
     * null = 老网关没给（或不是有限数）——此时只能说「最新 TLE」（指最新取到），
     * 不能编一个年龄；负数是历元在未来，原样交给文案层说明时钟可疑。
     */
    fun tleAgeHours(json: JsonObject): Double? =
        num(json, "tle_age_hours")?.takeIf { it.isFinite() }

    /**
     * `/passes.count`：窗口内过境总数（截断前）。
     *
     * null = 老网关没给或不是有限数——此时「回执只带回 N 条」这类话不能编
     * 总数，只能按 [GatewayUiState.passesReturned] 说实话。
     */
    fun passesCount(json: JsonObject): Int? =
        num(json, "count")?.takeIf { it.isFinite() }?.toInt()

    /** `/passes.hours`：窗口小时数；非有限/≤0 视为缺测（不写窗口）。 */
    fun passesHours(json: JsonObject): Double? =
        num(json, "hours")?.takeIf { it.isFinite() && it > 0.0 }

    /** `/passes.min_alt_deg`：列表的最低仰角；非有限视为缺测。 */
    fun passesMinAltDeg(json: JsonObject): Double? =
        num(json, "min_alt_deg")?.takeIf { it.isFinite() }

    /** `/sky` 信封：缺 schema/stars/view 的截断回执不显示成天空。 */
    fun isSkyViewEnvelope(json: JsonObject): Boolean =
        stringAt(json, "schema") == "mbdsdr.sky-view/1" &&
            boolAt(json, "ok") == true &&
            json.get("stars")?.isJsonArray == true &&
            objectAt(json, "view") != null

    /**
     * `/sky` 一行：视角、星数（显示/总数）、天体名与快照年龄。
     * 缺项如实省略或写缺项；不把桌面「当前视图」说成本机观测包。
     */
    fun skySummary(json: JsonObject): String {
        val view = objectAt(json, "view")
        val counts = objectAt(json, "counts")
        val parts = mutableListOf("权威端天空")
        val az = num(view, "center_az")
        val alt = num(view, "center_alt")
        if (az != null && alt != null) {
            parts.add(
                String.format(java.util.Locale.US, "视角 %.1f°/%.1f°", az, alt))
        }
        num(view, "fov_deg")?.let {
            parts.add(String.format(java.util.Locale.US, "FOV %.1f°", it))
        }
        val shown = intAt(counts, "stars")
            ?: json.getAsJsonArray("stars")?.size()
            ?: 0
        val available = intAt(counts, "stars_available")
        parts.add(
            if (available != null && available != shown) "星 $shown/$available"
            else "星 $shown")
        val bodies = json.getAsJsonArray("bodies")?.mapNotNull { el ->
            if (!el.isJsonObject) return@mapNotNull null
            stringAt(el.asJsonObject, "name")?.let { skyBodyLabel(it) }
        } ?: emptyList()
        parts.add(
            if (bodies.isEmpty()) "天体 0"
            else "天体 " + bodies.joinToString("、"))
        intAt(counts, "objects")?.takeIf { it > 0 }?.let { parts.add("目标 $it") }
        num(json, "age_s")?.let {
            parts.add(String.format(java.util.Locale.US, "快照 %.1f s 前", it))
        }
        val missing = strings(json.getAsJsonArray("missing"))
        if (missing.isNotEmpty()) parts.add("缺项 " + missing.joinToString(", "))
        return parts.joinToString(" · ")
    }

    /** 权威端可在回执里标 `stale`（快照年龄 > 6 s）；缺失按不陈旧处理。 */
    fun isSkyViewStale(json: JsonObject): Boolean = boolAt(json, "stale") == true

    /**
     * `/sky` 的快照年龄（秒）；缺失/非有限/超过 1 小时按缺测处理。
     * 成功回执用它反推快照时刻，让面板的年龄标签反映真实年龄。
     */
    fun skyAgeSeconds(json: JsonObject): Long? =
        num(json, "age_s")?.takeIf { it.isFinite() && it in 0.0..3600.0 }
            ?.toLong()

    /** 「此刻」窗口的天空行：没取过就说去哪取；取过则带陈旧标签。 */
    fun skyLine(state: GatewayUiState): String {
        if (state.skyText.isBlank()) {
            return "未取（在「头顶」配对后点「天空快照」）"
        }
        val suffix = if (state.skyStale) STALE_OFFLINE_TAG else ""
        return state.skyText + suffix
    }

    /** 天体英文 key → 中文；未知名称原样保留，不猜类型。 */
    private fun skyBodyLabel(name: String): String = when (name.lowercase()) {
        "sun" -> "太阳"
        "moon" -> "月亮"
        "mercury" -> "水星"
        "venus" -> "金星"
        "mars" -> "火星"
        "jupiter" -> "木星"
        "saturn" -> "土星"
        else -> name
    }

    /**
     * 下一条还能追的过境：只在 `peak_unix` 尚未过去太久时返回；AOS 方位缺失
     * 就返回 null（没有方位就不能「对准」，不拿最高仰角硬凑一个方向）。
     */
    fun nextPass(json: JsonObject, nowUnix: Long): PassTarget? =
        passTargets(json, nowUnix, limit = 1).firstOrNull()

    /**
     * 本次 `/passes` 里所有仍可追的过境，按起飞时刻升序、最多 [limit] 条。
     * 缺 AOS 方位/峰值仰角、时间非法或已经过去太久的条目直接跳过——不猜、不补。
     */
    fun passTargets(
        json: JsonObject,
        nowUnix: Long,
        limit: Int = 8,
    ): List<PassTarget> {
        if (limit <= 0) return emptyList()
        val passes = json.getAsJsonArray("passes") ?: return emptyList()
        val candidates = ArrayList<PassTarget>()
        for (el in passes) {
            if (!el.isJsonObject) continue
            val p = el.asJsonObject
            val name = p.get("name")?.takeIf { it.isJsonPrimitive }?.asString
                ?.takeIf { it.isNotBlank() } ?: continue
            val rise = num(p, "rise_unix")?.toLong() ?: continue
            val peak = num(p, "peak_unix")?.toLong() ?: rise
            // 是否「还能追」按 LOS（落地平线）判定，不是按峰值：过峰值后卫星
            // 往往还在地平线上几分钟，按峰值砍会让跟到一半的过境在 HUD/SDR
            // 里凭空消失。老回执没有 set_unix 时才退回峰值，保留原先的保守口径。
            val los = num(p, "set_unix")?.toLong() ?: peak
            val riseAz = num(p, "rise_az_deg") ?: continue
            val maxAlt = num(p, "max_alt_deg") ?: continue
            if (!riseAz.isFinite() || !maxAlt.isFinite()) continue
            if (los < nowUnix - 60L) continue
            val downlink = num(p, "downlink_hz")
            val mode = p.get("downlink_mode")?.takeIf { it.isJsonPrimitive }
                ?.asString?.trim().orEmpty()
            // 条数：老网关不给就 null（不当作 0）；多条时 hz 为空是「没替我们选」，
            // 不是「没有下行」——这两个真相在界面上要分开写。
            val downlinkCount = num(p, "downlink_count")?.toInt()
                ?.takeIf { it >= 0 }
            // 候选清单：多下行时把「哪几条」也带回来，界面才能列出来。
            val downlinkOptions = ArrayList<DownlinkOption>()
            p.getAsJsonArray("downlink_options")?.forEach { item ->
                if (!item.isJsonObject) return@forEach
                val o = item.asJsonObject
                val mode = o.get("mode")?.takeIf { it.isJsonPrimitive }
                    ?.asString?.trim().orEmpty()
                val freq = num(o, "freq_hz")?.takeIf { it >= 1e5 && it <= 1e11 }
                if (mode.isEmpty() && freq == null) return@forEach
                downlinkOptions.add(DownlinkOption(mode, freq))
            }
            val track = ArrayList<TrackPoint>()
            p.getAsJsonArray("track")?.forEach { item ->
                if (!item.isJsonObject) return@forEach
                val s = item.asJsonObject
                val t = num(s, "unix")?.toLong() ?: return@forEach
                val az = num(s, "az") ?: return@forEach
                val el = num(s, "el") ?: return@forEach
                if (!az.isFinite() || !el.isFinite()) return@forEach
                if (az < 0.0 || az >= 360.0 || el < -90.0 || el > 90.0) return@forEach
                val rangeRate = num(s, "range_rate_km_s")?.takeIf { it.isFinite() }
                track.add(TrackPoint(t, az, el, rangeRate))
                if (track.size >= 512) return@forEach
            }
            track.sortBy { it.unix }
            candidates.add(PassTarget(name, rise, peak, riseAz, maxAlt,
                downlink?.takeIf { it >= 1e5 && it <= 1e11 }, mode,
                track = track,
                losUnix = if (los > 0L) los else 0L,
                downlinkCount = downlinkCount,
                downlinkOptions = downlinkOptions))
        }
        return candidates.sortedBy { it.riseUnix }.take(limit)
    }

    /**
     * 「此刻」窗口的网关一行（M4.1 收尾）：
     * 只转述权威端给的全景站址/太阳/缺项，不合成、不覆盖 bundle 的站址；
     * 从未取到过就返回一句提示，让人知道去哪取。
     */
    fun stationLine(state: GatewayUiState): String {
        val host = state.host.ifBlank { "—" }
        val port = state.portText.ifBlank { "—" }
        if (state.panoramaText.isBlank()) {
            return "未取（在「头顶」配对后刷新全景）· $host:$port"
        }
        val suffix = if (state.panoramaStale) STALE_OFFLINE_TAG else ""
        return "$host:$port · ${state.panoramaText}$suffix"
    }

    private fun statusExpired(
        state: GatewayUiState,
        nowMs: Long,
        nowElapsedMs: Long?,
    ): Boolean {
        if (state.statusStale) return true
        val updatedElapsedMs = state.statusUpdatedElapsedMs
        if (updatedElapsedMs != null) {
            // 已记录单调时钟时，缺少当前值不能退回墙钟冒充新鲜（JVM 调用也无需 Android API）。
            if (nowElapsedMs == null) return true
            val ageMs = nowElapsedMs - updatedElapsedMs
            return ageMs < 0 || ageMs > GatewayController.STATUS_TTL_MS
        }
        val updatedAtMs = state.statusUpdatedAtMs ?: return false
        val ageMs = nowMs - updatedAtMs
        return ageMs < 0 || ageMs > GatewayController.STATUS_TTL_MS
    }

    /** 桌面状态；未刷新时不造行，过期/断网/鉴权失效都明确标注。 */
    fun hardwareLine(
        state: GatewayUiState,
        nowMs: Long = System.currentTimeMillis(),
        nowElapsedMs: Long? = null,
    ): String? {
        if (state.authInvalid) return GATEWAY_AUTH_INVALID_MESSAGE
        if (state.hardwareText.isBlank()) return null
        val prefix = if (statusExpired(state, nowMs, nowElapsedMs)) STALE_AGE_TAG else ""
        return prefix + state.hardwareText
    }

    /** 完整桌面状态行；快照超过 TTL 后即使状态对象未变，也不再冒充新鲜。 */
    fun statusLine(
        state: GatewayUiState,
        nowMs: Long = System.currentTimeMillis(),
        nowElapsedMs: Long? = null,
    ): String? {
        if (state.authInvalid) return GATEWAY_AUTH_INVALID_MESSAGE
        if (state.statusText.isBlank()) return null
        val prefix = if (statusExpired(state, nowMs, nowElapsedMs)) STALE_AGE_TAG else ""
        return prefix + state.statusText
    }

    /** 「此刻」硬件行只投影 SDR/GNSS/租约/缺项，绝不携带 station 坐标。 */
    fun hardwareSummary(json: JsonObject): String {
        val sdr = objectAt(json, "sdr")
        val gnss = objectAt(json, "gnss")
        val missing = strings(json.getAsJsonArray("missing"))
        val missingText = if (missing.isEmpty()) "—" else missing.joinToString(", ")
        return listOf(
            "SDR ${sdrStatusText(sdr)}",
            "rtl_tcp ${rtlTcpText(objectAt(sdr, "rtl_tcp"))}",
            "租约 ${leaseText(sdr)}",
            "GNSS ${gnssStatusText(gnss)}",
            "缺项 $missingText",
        ).joinToString(" · ")
    }

    /**
     * SDR 授权（M4.2）压缩成一行：空闲 / 谁占用 / 本机持有时的 rtl_tcp 地址。
     * 缺字段一律「—」，不猜持有者；无 `active` 字段视为坏回执，明说读不到。
     */
    fun sdrSummary(json: JsonObject, myDeviceId: String): String {
        val activeEl = json.get("active") ?: return "SDR 授权：回执缺 active 字段"
        if (!activeEl.isJsonPrimitive || !activeEl.asJsonPrimitive.isBoolean) {
            return "SDR 授权：active 不是布尔值"
        }
        if (!activeEl.asBoolean) {
            val ttl = num(json, "ttl_s")
            return if (ttl != null) {
                "SDR 授权：空闲（可签发，有效期 ${ttl.toInt()}s）"
            } else "SDR 授权：空闲"
        }
        val lease = json.getAsJsonObject("lease")
            ?: return "SDR 授权：占用中（回执缺 lease 明细）"
        val holderId = lease.get("device_id")?.takeIf { it.isJsonPrimitive }?.asString
            ?: ""
        val role = lease.get("role")?.takeIf { it.isJsonPrimitive }?.asString ?: "—"
        val name = lease.get("name")?.takeIf { it.isJsonPrimitive }?.asString ?: "—"
        val until = lease.get("expires_utc")?.takeIf { it.isJsonPrimitive }?.asString
            ?.substringAfter('T', "")?.take(8)?.takeIf { it.length == 8 } ?: "—"
        if (holderId.isNotEmpty() && holderId == myDeviceId) {
            val ep = json.getAsJsonObject("rtl_tcp")
            val host = ep?.get("host")?.takeIf { it.isJsonPrimitive }?.asString ?: "—"
            val port = num(ep, "port")?.toInt()?.toString() ?: "—"
            return "SDR 授权：本机持有到 $until（rtl_tcp $host:$port）"
        }
        return "SDR 授权：$role「$name」占用到 $until"
    }

    /**
     * 融合位姿（`mbdsdr.pose-fusion/1`）压成一行：
     * 有效时给方位/高度/精度/来源；无效时只转述权威端给的原因，绝不猜朝向。
     */
    fun fuseSummary(json: JsonObject): String {
        val validEl = json.get("valid") ?: return "融合位姿：回执缺 valid 字段"
        if (!validEl.isJsonPrimitive || !validEl.asJsonPrimitive.isBoolean) {
            return "融合位姿：valid 不是布尔值"
        }
        if (!validEl.asBoolean) {
            val reason = json.get("reason")?.takeIf { it.isJsonPrimitive }?.asString
            return "融合位姿：不可用（${reason?.takeIf { it.isNotBlank() } ?: "未知原因"}）"
        }
        val az = num(json, "az_deg")
        val alt = num(json, "alt_deg")
        val acc = num(json, "accuracy_deg")
        fun deg(v: Double?, digits: Int): String =
            v?.let { String.format(java.util.Locale.US, "%.${digits}f°", it) } ?: "—"
        val sources = strings(json.getAsJsonArray("sources"))
        val n = num(json, "observations")?.toInt()
        val countText = n?.toString() ?: "—"
        val sourceText = if (sources.isEmpty()) "—" else sources.joinToString(", ")
        return ("融合位姿：方位 ${deg(az, 1)} 高度 ${deg(alt, 1)}"
            + " · 精度 ${deg(acc, 2)} · $countText 条（$sourceText）")
    }

    /**
     * `/fuse` 的可指向值：只有 `valid=true` 且方位/高度合法才返回。
     * 不可用（含 observations 为空/陈旧）返回 null——不拿 reason 当朝向。
     */
    fun fuseFix(json: JsonObject): Pair<Double, Double>? {
        val valid = json.get("valid")?.takeIf { it.isJsonPrimitive }
            ?.takeIf { it.asJsonPrimitive.isBoolean }?.asBoolean ?: return null
        if (!valid) return null
        val az = num(json, "az_deg") ?: return null
        val alt = num(json, "alt_deg") ?: return null
        if (!az.isFinite() || !alt.isFinite()) return null
        if (az < 0.0 || az >= 360.0 || alt < -90.0 || alt > 90.0) return null
        return az to alt
    }

    /**
     * HUD 用：只接受最近 [maxAgeSec] 内刷新到的有效融合位姿。
     * 超时返回 null——融合结果是「那一刻的两机指向」，不是当前手机姿态。
     */
    fun fusedAimTarget(
        state: GatewayUiState,
        nowUnix: Long,
        maxAgeSec: Long = GatewayController.FUSE_TTL_SEC,
    ): Pair<Double, Double>? {
        val az = state.fusedAzDeg ?: return null
        val alt = state.fusedAltDeg ?: return null
        if (state.fuseUpdatedUnix <= 0L) return null
        val age = nowUnix - state.fuseUpdatedUnix
        if (age < -5L || age > maxAgeSec) return null
        return az to alt
    }

    /**
     * 桌面只读频谱快照（`mbdsdr.spectrum-snapshot/1`）压成一行。
     *
     * 明确写「只读·非实时」：这是权威端某一帧，不是头显在收流。
     * 非有限 bin 在回执里是 null，这里不参与峰值/噪声底；缺字段写「—」，
     * 不拿 0 dB 或默认频率顶替。
     */
    fun spectrumSummary(json: JsonObject): String {
        fun mhz(v: Double?): String = v?.let {
            String.format(java.util.Locale.US, "%.3f MHz", it / 1e6)
        } ?: "—"
        fun db(v: Double?): String = v?.let {
            String.format(java.util.Locale.US, "%.1f dB", it)
        } ?: "—"
        val rate = num(json, "sample_rate_hz")
        val rateText = rate?.let {
            String.format(java.util.Locale.US, "%.2f MS/s", it / 1e6)
        } ?: "—"
        val bins = num(json, "bins")?.toInt()?.toString() ?: "—"
        val age = num(json, "age_s")
        val ageText = age?.let {
            String.format(java.util.Locale.US, "%.1f s", it)
        } ?: "未知"
        val staleEl = json.get("stale")
        val stale = staleEl?.takeIf {
            it.isJsonPrimitive && it.asJsonPrimitive.isBoolean
        }?.asBoolean
        val staleText = if (stale == true) "（帧已过期）" else ""
        return ("频谱快照（只读·非实时）：${mhz(num(json, "center_freq_hz"))}"
            + " · $rateText · $bins bin"
            + " · 峰值 ${mhz(num(json, "peak_freq_hz"))} ${db(num(json, "peak_power_db"))}"
            + " · 噪声底 ${db(num(json, "noise_floor_db"))}"
            + " · 帧龄 $ageText$staleText")
    }

    /**
     * 桌面状态（`mbdsdr.desktop-status/1`）压成一行：站址 / SDR 实况 / rtl_tcp /
     * 租约 / GNSS / 缺项。只转述权威端字段，不把 GNSS 坐标带进摘要。
     *
     * `connected` 是唯一在线依据；`stalled` 只修饰在线状态。旧配置源没有实时字段时
     * 保留 `dongle_probed=false` 的「未探测」说明，绝不据此推断离线或在线。
     * 缺字段、null 与类型错误一律写「—」，不拿 false/0 顶替。
     */
    fun statusSummary(json: JsonObject): String {
        val station = json.get("station")
            ?.takeIf { it.isJsonObject }?.asJsonObject
        val lat = num(station, "lat_deg")
        val lon = num(station, "lon_deg")
        val stationText = if (lat != null && lon != null) {
            // 来源与 HUD/手机同一套叫法：手填不能被读成 GNSS 定位。
            String.format(java.util.Locale.US, "%.2f, %.2f", lat, lon) +
                "（" + StationFormat.sourceLabel(stationSource(json)) + "）"
        } else {
            "—"
        }
        val sdr = objectAt(json, "sdr")
        val gnss = objectAt(json, "gnss")
        val missing = strings(json.getAsJsonArray("missing"))
        val missingText = if (missing.isEmpty()) "—" else missing.joinToString(", ")
        return listOf(
            "桌面状态：站址 $stationText",
            "SDR ${sdrStatusText(sdr)}",
            "rtl_tcp ${rtlTcpText(objectAt(sdr, "rtl_tcp"))}",
            "租约 ${leaseText(sdr)}",
            "GNSS ${gnssStatusText(gnss)}",
            "缺项 $missingText",
        ).joinToString(" · ")
    }

    private fun sdrStatusText(sdr: JsonObject?): String {
        if (sdr == null) return "—"
        val connected = boolAt(sdr, "connected")
        val stalled = boolAt(sdr, "stalled")
        val state = when (connected) {
            false -> "离线"
            true -> when (stalled) {
                false -> "在线"
                true -> "在线·读停顿"
                null -> "在线·读状态 —"
            }
            null -> "—"
        }
        val reconnect = objectAt(sdr, "reconnect")
        // 重连失败的真实原因（网关已放行）：只报「第 N 次」等于让用户猜为什么
        // 一直连不上。与桌面一句话版同口径——截断到 80 字符保留开头。
        val reconnectError = stringAt(reconnect, "last_error")?.trim().orEmpty()
        val reconnectWhy = when {
            reconnectError.isEmpty() -> ""
            reconnectError.length > 80 -> "（最近错误：${reconnectError.take(79)}…）"
            else -> "（最近错误：$reconnectError）"
        }
        // 重连已停（达到上限/用户关闭/不可恢复）时还写「第 N 次、N s 后」，
        // 会被读成「它还在试」。与桌面一句话版、手机设置页同口径：只说停与原因。
        val stoppedReason = stringAt(reconnect, "stopped_reason")?.trim().orEmpty()
        val reconnectText = when {
            stoppedReason.isNotEmpty() -> "·重连已停（$stoppedReason）"
            connected == false && boolAt(reconnect, "enabled") == true -> {
                val attempts = intAt(reconnect, "attempts")
                val retry = decimalText(num(reconnect, "next_retry_in_s"))
                if (attempts != null) {
                    "·自动重连第 $attempts 次（${retry}s 后）$reconnectWhy"
                } else {
                    // 只有原因、没有次数/等待时也要报，不能因为「没有第几次」就吞掉原因。
                    "·等待重连$reconnectWhy"
                }
            }
            else -> ""
        }
        val details = mutableListOf<String>()
        if (connected == null && boolAt(sdr, "dongle_probed") == false) {
            details.add("未检测到 SDR 硬件")
        }
        stringAt(sdr, "device")?.let { details.add("设备 $it") }
        // 「在线」还不够：给得出距上次真实数据的秒数，读停顿才是可核对的。
        // 负数=权威端时钟回拨，照实写出来，不夹成 0 冒充新鲜。
        num(sdr, "data_age_s")?.let {
            details.add(if (it >= 0.0) {
                "距上次数据 ${decimalText(it)} s"
            } else {
                "距上次数据 ${decimalText(it)} s（权威端时钟回拨）"
            })
        }
        if (connected == true && stalled == true) {
            details.add("读停顿原因 ${stringAt(sdr, "last_read_reason") ?: "—"}")
        } else if (connected != true) {
            stringAt(sdr, "reason")?.let { details.add("原因 $it") }
        }
        details.add("更新 ${stringAt(sdr, "last_update_utc") ?: "—"}")
        val detailText = if (details.isEmpty()) "" else "（${details.joinToString("，")}）"
        return state + reconnectText + detailText
    }

    private fun rtlTcpText(endpoint: JsonObject?): String {
        if (endpoint == null) return "—"
        val host = stringAt(endpoint, "host") ?: "—"
        val port = intAt(endpoint, "port")?.takeIf { it in 1..65535 }?.toString() ?: "—"
        return "$host:$port"
    }

    private fun leaseText(sdr: JsonObject?): String {
        if (sdr == null) return "—"
        val active = boolAt(sdr, "lease_active")
        val lease = objectAt(sdr, "lease")
        if (active == false && lease == null) return "无"
        if (lease == null) return "—"
        val role = stringAt(lease, "role") ?: "—"
        val name = stringAt(lease, "name") ?: "—"
        val until = utcClock(stringAt(lease, "expires_utc")) ?: "—"
        return "$role「$name」到 $until"
    }

    private fun gnssStatusText(gnss: JsonObject?): String {
        if (gnss == null) return "—"
        val connected = boolAt(gnss, "connected")
        val state = when (connected) {
            false -> "离线"
            true -> when (boolAt(gnss, "fix")) {
                false -> "在线·等待定位"
                true -> "在线·已定位"
                null -> "在线·定位 —"
            }
            null -> "—"
        }
        // 卫星数是计数、HDOP 定义域是 (0, +∞)：小数/负数/0/NaN/Inf 都是坏
        // 读数，写「—」而不是照抄——与桌面 `link_status_text`、手机摘要同口径。
        val satellites = intAt(gnss, "satellites")
            ?.takeIf { it >= 0 }?.toString() ?: "—"
        val hdop = num(gnss, "hdop")
            ?.takeIf { it.isFinite() && it > 0.0 }
            ?.let { decimalText(it) } ?: "—"
        val details = mutableListOf(
            "端口 ${stringAt(gnss, "port") ?: "—"}",
            "卫星 $satellites",
            "HDOP $hdop",
        )
        // 「离线」有两种真相：真的没连（插线/换口）与口开着却收不到数据（查波特率）。
        // 权威端把后者放在 port_error；桌面面板/一句话版/手机摘要都已分开说，
        // 头显若只写「离线」，用户会去拔一根其实插着的线。
        val portError = stringAt(gnss, "port_error")?.trim().orEmpty()
        if (connected != true && portError.isNotEmpty()) {
            details.add(0, "串口开着但没数据：$portError")
        }
        // 天线开路/短路是「连着却永远等不到定位」的常见真因；两个字就能
        // 把原因从「等定位」变成「去查馈线」。unknown 不占位（没测就少说）。
        when (stringAt(gnss, "antenna")) {
            "open" -> details.add("天线 开路（检查馈线与接头）")
            "short" -> details.add("天线 短路（检查馈线与接头）")
            "ok" -> details.add("天线 正常")
        }
        // 「已定位」没有年龄就分不出刚定位与一小时前的旧解：串口连着但
        // 不再出 NMEA 时，这个数字会一直涨。负数=权威端时钟回拨，照实写。
        num(gnss, "fix_age_s")?.let {
            details.add(if (it >= 0.0) {
                "定位 ${decimalText(it)} s 前"
            } else {
                "定位 ${decimalText(it)} s 前（权威端时钟回拨）"
            })
        }
        details.add("更新 ${stringAt(gnss, "last_update_utc") ?: "—"}")
        // 时基：GNSS 授时（PPS/NMEA）还是本机时钟——这决定站址/过境/多普勒
        // 的时间轴可不可信；字段缺失不写，认不出的值写「—」不猜成授时。
        when (stringAt(gnss, "time_source")) {
            "pps" -> details.add("时基 GNSS-PPS")
            "nmea" -> details.add("时基 GNSS-NMEA")
            // 旧口径别名（gnss_timestamps 文档：gnss=nmea、system=none）。
            "gnss" -> details.add("时基 GNSS-NMEA")
            "ntp" -> details.add("时基 NTP")
            "none", "system" -> details.add("时基 本机时钟（未授时）")
            "unknown" -> details.add("时基 —")
        }
        stringAt(gnss, "reason")?.let { details.add("原因 $it") }
        return state + "（${details.joinToString("，")}）"
    }

    /**
     * 快照 `powers_db` → 画柱高度 [0,1]；null/非数字/非有限 bin 保持 0（不画）。
     *
     * 映射只是显示口径（-100…0 dB 线性到 0…1），不是功率标定。
     */
    fun spectrumLevels(json: JsonObject): List<Float> {
        val arr: JsonArray = json.get("powers_db")
            ?.takeIf { it.isJsonArray }?.asJsonArray ?: return emptyList()
        val db = arr.map { el: JsonElement ->
            if (el.isJsonNull) null
            else if (el.isJsonPrimitive && el.asJsonPrimitive.isNumber) el.asFloat
            else null
        }
        return SdrFormat.decibelsToLevels(db).toList()
    }
}

/**
 * `/passes` 一次回执里本控制器要落地的三样东西：摘要、可选过境、TLE 龄。
 *
 * TLE 龄只转述权威端给的 `tle_age_hours`，不在这里按本机时钟重算——网关
 * 读的是同一份 TLE 文件，重算只会多一处漂移源。
 */
private data class PassesReply(
    val summary: String,
    val targets: List<PassTarget>,
    val tleAgeHours: Double?,
    /** 回执实际带回的条目数；0 是「真的没有」，与「没取到」（成功前）不同。 */
    val returned: Int,
    /** 窗口内总数（截断前）；老网关没给就是 null。 */
    val count: Int?,
    /** 窗口小时数（`hours`）；老网关没给就是 null。 */
    val hours: Double?,
    /** 最低仰角（`min_alt_deg`）；老网关没给就是 null。 */
    val minAltDeg: Double?,
)

class GatewayController(
    private val clock: () -> Long = System::currentTimeMillis,
    private val elapsedClock: () -> Long = SystemClock::elapsedRealtime,
    /** 仅测试/特殊入口用；生产默认空，避免头显把「自己」当成桌面网关。 */
    private val initialHost: String = "",
    /** 局域网发现实现；测试注入固定结果，生产走 UDP 广播 8772。 */
    private val discoverGateway: (Int) -> DiscoveredGateway? =
        { timeout -> LanGatewayDiscovery.discover(timeout) },
    private val clientFactory: (String, Int) -> DeviceGatewayClient =
        { host, port -> DeviceGatewayClient(host, port) },
) {
    companion object {
        /** 轮询间隔 2s；允许一次慢回执，但旧快照最多冒充新鲜 6s。 */
        const val STATUS_TTL_MS = 6_000L
        /** 前台轮询：状态/融合 2s、过境 60s；面板没打开也照常跑，退到后台即停。 */
        const val STATUS_POLL_MS = 2_000L
        const val FUSE_POLL_MS = 2_000L
        const val PASSES_POLL_MS = 60_000L
        /**
         * 全景（站址/天气）5 分钟一次：站址来自桌面 GNSS/手填，必须自动流到头显，
         * 否则「配对后仍用示例站址」；但天气上游调用不该按 2 s 的节奏打。
         */
        const val PANORAMA_POLL_MS = 300_000L
        /** 融合位姿可指向的最大年龄；HUD 与面板共用，不各写一个 10。 */
        const val FUSE_TTL_SEC = 10L
        /** 过境列表仍算新鲜的最大年龄：三个轮询周期，留出一次慢回执。 */
        const val PASSES_TTL_SEC = 3 * PASSES_POLL_MS / 1000L
        /** 天空快照的权威端陈旧线（`_device_sky_view` 在 age > 6 s 时标 stale）。 */
        const val SKY_TTL_SEC = 6L
    }

    private val mutableState = MutableStateFlow(GatewayUiState(host = initialHost))
    val stateFlow: StateFlow<GatewayUiState> = mutableState

    private data class AuthenticatedRequest(
        val generation: Long,
        val token: String,
        val host: String,
        val port: Int,
        val role: String,
        val deviceId: String,
        val sdrLeaseId: String,
    )

    private data class PairRequest(
        val generation: Long,
        val host: String,
        val port: Int,
        val code: String,
        val deviceName: String,
        val role: String,
    )

    /** 保护代际、端点/凭据读取与状态提交；网络 I/O 与时钟读取均在锁外。 */
    private val connectionLock = Any()

    /** 地址、端口或凭据生命周期变化；旧请求的回执/错误不得覆盖新连接。 */
    private var connectionGeneration = 0L

    /** 只持久化 host/port/deviceId；token 仍只在进程内。 */
    private var pairingStore: GatewayPairingStore? = null

    /** 前台低频轮询；与网关面板是否可见无关，但应用退到后台必须停。 */
    private val pollScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val pollMutex = Mutex()
    private var polling = false
    private var pollJobs: List<Job> = emptyList()

    var state: GatewayUiState
        get() = mutableState.value
        private set(value) {
            mutableState.value = value
        }

    /**
     * 恢复上次配对成功的桌面地址/端口/设备 id；token 不落盘，仍需重输 6 位码。
     * 必须在 UI 可编辑地址之前调用（Application.onCreate）。
     */
    fun bindPairingStore(store: GatewayPairingStore) {
        val saved = store.load()
        synchronized(connectionLock) {
            pairingStore = store
            if (saved == null || state.host.isNotBlank()) return@synchronized
            val port = saved.portText.ifBlank { state.portText }
            state = state.copy(
                host = saved.host,
                portText = port,
                deviceId = saved.deviceId,
                status = "已记住 ${saved.host}:$port · 输入配对码",
            )
        }
    }

    /** 配对后前台轮询：面板没打开，HUD 也持续拿到 /status 与 /passes。 */
    fun startPolling() {
        synchronized(connectionLock) {
            if (polling) return
            polling = true
        }
        pollJobs = listOf(
            pollScope.launch {
                while (isActive) {
                    if (state.paired && !state.busy) {
                        pollMutex.withLock {
                            if (state.paired && !state.busy) refreshStatus(silent = true)
                        }
                    }
                    delay(STATUS_POLL_MS)
                }
            },
            pollScope.launch {
                while (isActive) {
                    if (state.paired && !state.busy) {
                        pollMutex.withLock {
                            if (state.paired && !state.busy) refreshFuse(silent = true)
                        }
                    }
                    delay(FUSE_POLL_MS)
                }
            },
            pollScope.launch {
                while (isActive) {
                    if (state.paired && !state.busy) {
                        pollMutex.withLock {
                            if (state.paired && !state.busy) refreshPasses(silent = true)
                        }
                    }
                    delay(PASSES_POLL_MS)
                }
            },
            pollScope.launch {
                while (isActive) {
                    if (state.paired && !state.busy) {
                        pollMutex.withLock {
                            // 站址自动跟随权威端（GNSS/手填），不要求用户手点「刷新全景」。
                            if (state.paired && !state.busy) refreshPanorama(silent = true)
                        }
                    }
                    delay(PANORAMA_POLL_MS)
                }
            },
        )
    }

    /**
     * 应用退到后台时停掉三条轮询；已在途的网络请求可能跑到超时，
     * 但不会再安排下一轮，也不会因取消而把连接代际改坏。
     */
    fun stopPolling() {
        val jobs = synchronized(connectionLock) {
            if (!polling) {
                emptyList()
            } else {
                polling = false
                pollJobs.also { pollJobs = emptyList() }
            }
        }
        jobs.forEach { it.cancel() }
    }

    private fun isCurrentLocked(request: AuthenticatedRequest): Boolean =
        connectionGeneration == request.generation && state.token == request.token

    private fun isCurrent(request: AuthenticatedRequest): Boolean =
        synchronized(connectionLock) { isCurrentLocked(request) }

    /** 租约写操作还要匹配发起时的 ID，迟到回执不能覆盖较新的签发/释放结果。 */
    private fun isLeaseCurrentLocked(request: AuthenticatedRequest): Boolean =
        isCurrentLocked(request) && state.sdrLeaseId == request.sdrLeaseId

    private fun commitLeaseIfCurrent(
        request: AuthenticatedRequest,
        transform: (GatewayUiState) -> GatewayUiState,
    ): Boolean = synchronized(connectionLock) {
        if (!isLeaseCurrentLocked(request)) false else {
            state = transform(state)
            true
        }
    }

    private fun beginLease(request: AuthenticatedRequest, message: String): Boolean =
        commitLeaseIfCurrent(request) { it.copy(busy = true, status = message) }

    /** 代际检查与状态提交必须同一个临界区，不能先检查再单独写 state。 */
    private fun commitIfCurrent(
        request: AuthenticatedRequest,
        transform: (GatewayUiState) -> GatewayUiState,
    ): Boolean = synchronized(connectionLock) {
        if (!isCurrentLocked(request)) false else {
            state = transform(state)
            true
        }
    }

    private fun commitForGeneration(
        generation: Long,
        rotateGeneration: Boolean = false,
        transform: (GatewayUiState) -> GatewayUiState,
    ): Boolean = synchronized(connectionLock) {
        if (generation != connectionGeneration) false else {
            if (rotateGeneration) connectionGeneration++
            state = transform(state)
            true
        }
    }

    /** 端点数据只对产生它的地址有效；换地址后不能继续冒充新端点的现状。 */
    private fun GatewayUiState.clearEndpointData(): GatewayUiState = copy(
        busy = false,
        panoramaText = "",
        passesText = "",
        passesUpdatedUnix = 0L,
        panoramaStale = false,
        passesStale = false,
        passesReturned = null,
        passesCount = null,
        passesHours = null,
        passesMinAltDeg = null,
        skyText = "",
        skyUpdatedUnix = 0L,
        skyStale = false,
        nextPassName = "",
        nextPassRiseUnix = 0L,
        nextPassPeakUnix = 0L,
        nextPassRiseAzDeg = null,
        nextPassMaxAltDeg = null,
        nextPassDownlinkHz = null,
        nextPassDownlinkMode = "",
        nextPassDownlinkCount = null,
        nextPassDownlinkOptions = emptyList(),
        nextPassTrack = emptyList(),
        passChoices = emptyList(),
        passChoiceIndex = 0,
        authorityLatDeg = null,
        authorityLonDeg = null,
        authoritySiteSource = null,
        weatherText = "",
        weatherCloudPct = null,
        stargazingText = "",
        tonightText = "",
        authorityClockText = "",
        sdrText = "",
        sdrHeld = false,
        sdrLeaseId = "",
        spectrumText = "",
        spectrumLevels = emptyList(),
        statusText = "",
        hardwareText = "",
        statusUpdatedAtMs = null,
        statusUpdatedElapsedMs = null,
        statusStale = false,
        fuseText = "",
        fusedAzDeg = null,
        fusedAltDeg = null,
        fuseUpdatedUnix = 0L,
        fuseStale = false,
        rosterText = "",
        posesText = "",
    )

    fun updateHost(value: String) {
        synchronized(connectionLock) {
            val host = value.trim()
            if (host == state.host) return
            connectionGeneration++
            state = state.clearEndpointData().copy(
                host = host,
                status = "地址已更改：请刷新",
            )
        }
    }

    fun updatePortText(value: String) {
        synchronized(connectionLock) {
            val port = value.filter { it.isDigit() }.take(5)
            if (port == state.portText) return
            connectionGeneration++
            state = state.clearEndpointData().copy(
                portText = port,
                status = "地址已更改：请刷新",
            )
        }
    }

    fun updateCode(value: String) {
        synchronized(connectionLock) {
            state = state.copy(code = value.filter { it.isDigit() }.take(6))
        }
    }

    private fun failIfCurrent(message: String, request: AuthenticatedRequest) {
        commitIfCurrent(request) { it.copy(busy = false, status = message) }
    }

    private fun begin(request: AuthenticatedRequest, message: String): Boolean =
        commitIfCurrent(request) { it.copy(busy = true, status = message) }

    private fun authenticationFailureState(): GatewayUiState = state.copy(
        token = "",
        paired = false,
        authInvalid = true,
        deviceId = "",
        status = GATEWAY_AUTH_INVALID_MESSAGE,
    ).clearEndpointData()

    /**
     * 所有已认证请求的统一 401 出口：清掉本机凭据与旧摘要，停止后续请求。
     * 返回 true 表示调用方必须覆盖原来的 403/503/断网处理。
     * 内部请求用精确快照重载；公开入口可要求调用方所观察的代际。
     */
    /** 长生命周期 SDR 会话捕获代次，旧会话的 401 不得清除新配对。 */
    fun currentConnectionGeneration(): Long = synchronized(connectionLock) {
        connectionGeneration
    }

    fun handleAuthenticationFailure(
        error: Throwable,
        expectedGeneration: Long? = null,
    ): Boolean = synchronized(connectionLock) {
        if ((error as? DeviceGatewayException)?.status != 401 ||
            (expectedGeneration != null && expectedGeneration != connectionGeneration)
        ) {
            false
        } else {
            connectionGeneration++
            state = authenticationFailureState()
            true
        }
    }

    private fun handleAuthenticationFailure(
        error: Throwable,
        request: AuthenticatedRequest,
    ): Boolean = synchronized(connectionLock) {
        if ((error as? DeviceGatewayException)?.status != 401 || !isCurrentLocked(request)) {
            false
        } else {
            connectionGeneration++
            state = authenticationFailureState()
            true
        }
    }

    /**
     * 局域网发现桌面网关（UDP 8772）：找到后自动填地址/端口并清掉旧凭据，
     * 配对码仍由用户输入；没找到时如实说明并保持原地址不动。
     * 阻塞调用（最长约 2.2 s），UI 必须放到 IO 线程执行。
     */
    fun discoverDesktop() {
        synchronized(connectionLock) {
            if (state.busy || state.discovering) return
            state = state.copy(
                discovering = true,
                status = "正在局域网寻找桌面网关（UDP ${LanGatewayDiscovery.DISCOVERY_PORT}）…",
            )
        }
        val found = runCatching {
            discoverGateway(LanGatewayDiscovery.DEFAULT_TIMEOUT_MS)
        }.getOrNull()
        synchronized(connectionLock) {
            if (found == null) {
                state = state.copy(
                    discovering = false,
                    status = "没找到桌面网关：确认电脑端已启动网关并选了局域网地址、" +
                        "手机/头显连同一个 Wi-Fi，或手动填地址",
                )
                return
            }
            connectionGeneration++
            state = state.clearEndpointData().copy(
                host = found.host,
                portText = found.port.toString(),
                token = "",
                paired = false,
                authInvalid = false,
                deviceId = "",
                discovering = false,
                status = "已发现「${found.name}」${found.host}:${found.port}；填配对码后点「配对」",
            )
        }
    }

    /** 用配对码换 token；成功后本机保留 token（进程内）并标记已配对。 */
    fun pair() {
        val request = synchronized(connectionLock) {
            val host = state.host.trim()
            val port = state.portText.toIntOrNull()
            if (host.isEmpty()) {
                state = state.copy(
                    busy = false,
                    status = "请先填桌面地址（局域网 IP，如 192.168.1.20）",
                )
                return@synchronized null
            }
            if (port == null || port !in 1..65535) {
                state = state.copy(busy = false, status = "端口不合法：请填 1–65535")
                return@synchronized null
            }
            if (!Regex("^\\d{6}$").matches(state.code)) {
                state = state.copy(busy = false, status = "配对码必须是 6 位数字")
                return@synchronized null
            }
            connectionGeneration++
            state = state.copy(busy = true, status = "配对中…")
            PairRequest(
                generation = connectionGeneration,
                host = host,
                port = port,
                code = state.code,
                deviceName = state.deviceName,
                role = state.role,
            )
        } ?: return
        try {
            val response = clientFactory(request.host, request.port)
                .pair(request.code, request.deviceName, request.role)
            val token = response.get("token").takeIf { it != null && it.isJsonPrimitive }
                ?.asString.orEmpty()
            if (token.isEmpty()) {
                commitForGeneration(request.generation) {
                    it.copy(busy = false, status = "配对失败：回执缺少 token")
                }
                return
            }
            val deviceId = response.get("device")
                ?.takeIf { it.isJsonObject }?.asJsonObject
                ?.get("id")?.takeIf { it.isJsonPrimitive }?.asString.orEmpty()
            // 凭据替换必须再次旋转代际：配对请求悬挂期间，SDR 工作可能已用旧 token
            // 捕获了本代次；仅提交新 token 会让它的迟到 401 误清新凭据。
            val committed = commitForGeneration(request.generation, rotateGeneration = true) {
                it.copy(
                    busy = false, token = token, paired = true, authInvalid = false,
                    deviceId = deviceId,
                    sdrText = "",
                    sdrHeld = false,
                    sdrLeaseId = "",
                    statusText = "",
                    hardwareText = "",
                    statusUpdatedAtMs = null,
                    statusUpdatedElapsedMs = null,
                    statusStale = false,
                    status = "已配对 · ${request.role} · ${request.host}:${request.port}")
            }
            if (committed) {
                val store = synchronized(connectionLock) { pairingStore }
                // 落盘失败只影响下次是否要重输地址，不能把已成功的配对改判为失败。
                runCatching { store?.save(request.host, request.port.toString(), deviceId) }
                // 生产环境已开轮询时，配对成功立刻抓一次过境与全景：
                // 站址不能等到下一个 5 分钟周期，否则首屏一直用示例站址。
                val pollingNow = synchronized(connectionLock) { polling }
                if (pollingNow) {
                    pollScope.launch {
                        pollMutex.withLock {
                            if (state.paired && !state.busy) refreshPasses(silent = true)
                        }
                    }
                    pollScope.launch {
                        pollMutex.withLock {
                            if (state.paired && !state.busy) refreshPanorama(silent = true)
                        }
                    }
                }
            }
        } catch (e: IllegalArgumentException) {
            val friendly = FriendlyError.line(e.message, "配对失败")
            commitForGeneration(request.generation) {
                it.copy(busy = false, status = friendly)
            }
        } catch (e: DeviceGatewayException) {
            val friendly = FriendlyError.line(e.message, "配对失败", e.status, e.errorCode)
            commitForGeneration(request.generation) {
                it.copy(busy = false, status = friendly)
            }
        }
    }

    /** 必须在 readyClient/clientFactory 之前捕获代际、token 与端点。 */
    private fun requestSnapshot(): AuthenticatedRequest? = synchronized(connectionLock) {
        if (state.authInvalid) return@synchronized null
        if (!state.paired || state.token.isEmpty()) {
            state = state.copy(busy = false, status = "未配对：先完成配对")
            return@synchronized null
        }
        val port = state.portText.toIntOrNull()
        if (state.host.isEmpty() || port == null || port !in 1..65535) {
            state = state.copy(busy = false, status = "地址或端口不合法")
            return@synchronized null
        }
        AuthenticatedRequest(
            generation = connectionGeneration,
            token = state.token,
            host = state.host.trim(),
            port = port,
            role = state.role,
            deviceId = state.deviceId,
            sdrLeaseId = state.sdrLeaseId,
        )
    }

    private fun readyClient(request: AuthenticatedRequest): DeviceGatewayClient? {
        if (!isCurrent(request)) return null
        return try {
            clientFactory(request.host, request.port)
        } catch (e: IllegalArgumentException) {
            failIfCurrent("地址不合法：${e.message}", request)
            null
        }
    }

    /**
     * 已认证读取与 JSON 整理的唯一失败边界。HTTP 200 里的错误字段类型/数字格式
     * 属于协议失败，不能以未检查异常逃出 UI 协程并留下 busy=true。
     * 401 仍走统一鉴权出口；失败提交继续由调用方按各自 stale/清空语义处理。
     */
    private inline fun <T> readAuthenticatedPayload(
        request: AuthenticatedRequest,
        onFailure: (DeviceGatewayException) -> Unit,
        read: () -> T,
    ): T? {
        try {
            return read()
        } catch (e: DeviceGatewayException) {
            if (handleAuthenticationFailure(e, request)) return null
            onFailure(e)
        } catch (e: RuntimeException) {
            onFailure(DeviceGatewayException(
                "回执格式错误：${e.message ?: e.javaClass.simpleName}", 200))
        }
        return null
    }

    /**
     * 拉一次权威端全景（站址/天气/今夜）。
     *
     * [silent]=true 供后台轮询：不抢面板的 busy/状态文案，失败只把已有摘要标陈旧；
     * 这样「站址自动跟随桌面 GNSS/手填」不会把用户正在看的操作提示刷掉。
     */
    fun refreshPanorama(silent: Boolean = false) {
        val request = requestSnapshot() ?: return
        val client = readyClient(request) ?: return
        if (!silent && !begin(request, "读取全景中…")) return
        if (silent) {
            // 静默轮询不进入 busy；面板正在操作时直接跳过这一轮。
            val idle = synchronized(connectionLock) { !state.busy }
            if (!idle) return
        }
        val parsed = readAuthenticatedPayload(request, onFailure = { e ->
            commitIfCurrent(request) { current ->
                if (silent) {
                    // 后台失败：有上次结果就只标陈旧；一次都没成功过则完全静默，
                    // 不把「后台拿不到」写进用户可见的状态行（手动刷新才报原因）。
                    if (current.panoramaText.isNotBlank()) {
                        current.copy(busy = false, panoramaStale = true)
                    } else {
                        current
                    }
                } else {
                    staleOrFail(current, current.panoramaStale,
                        current.panoramaText.isNotBlank(), "全景", e.message ?: "未知错误")
                }
            }
        }) {
            val json = client.panorama(request.token)
            PanoramaBits(
                GatewayFormat.panoramaSummary(json),
                GatewayFormat.siteFix(json),
                GatewayFormat.siteSource(json),
                GatewayFormat.weatherLine(json),
                GatewayFormat.cloudPercent(json),
                GatewayFormat.stargazingIndexSummary(json),
                GatewayFormat.tonightLine(json),
                GatewayFormat.authorityClockLine(json, clock() / 1000),
            )
        } ?: return
        commitIfCurrent(request) {
            val next = it.copy(
                busy = false,
                panoramaText = parsed.summary,
                panoramaStale = false,
                authorityLatDeg = parsed.site?.first,
                authorityLonDeg = parsed.site?.second,
                authoritySiteSource = parsed.siteSource,
                weatherText = parsed.weather,
                weatherCloudPct = parsed.cloudPct,
                stargazingText = parsed.stargazing,
                tonightText = parsed.tonight,
                authorityClockText = parsed.clock,
            )
            // 静默成功也不覆盖状态行：那条文案可能属于用户正在做的另一件事。
            if (silent) next else next.copy(status = "全景已更新")
        }
    }

    /**
     * 拉一次权威端当前天空视图（`/sky`）；桌面没有新鲜快照时如实报 503。
     * 失败保留上次摘要并标「未联网·上次结果」，不把旧视图当当前天空。
     */
    fun refreshSky() {
        val request = requestSnapshot() ?: return
        val client = readyClient(request) ?: return
        if (!begin(request, "读取天空快照中…")) return
        val parsed = readAuthenticatedPayload(request, onFailure = { e ->
            commitIfCurrent(request) { current ->
                staleOrFail(current, current.skyStale,
                    current.skyText.isNotBlank(), "天空", e.message ?: "未知错误")
            }
        }) {
            val json = client.sky(request.token)
            if (!GatewayFormat.isSkyViewEnvelope(json)) {
                throw DeviceGatewayException("天空快照缺 schema/ok/stars/view 字段", 200)
            }
            val nowSec = clock() / 1000
            val age = GatewayFormat.skyAgeSeconds(json)
            // 用权威端给的年龄反推快照时刻：面板的「x 秒前/陈旧」才反映真实年龄，
            // 不把一次成功刷新的时刻当成快照时刻。
            val captured = if (age != null) (nowSec - age).coerceAtLeast(0L) else nowSec
            Triple(GatewayFormat.skySummary(json), GatewayFormat.isSkyViewStale(json), captured)
        } ?: return
        val (summary, providerStale, capturedUnix) = parsed
        commitIfCurrent(request) {
            it.copy(
                busy = false,
                skyText = summary,
                skyUpdatedUnix = capturedUnix,
                // 回执陈旧不等于断网：不置 skyStale，只用年龄标签表达陈旧。
                skyStale = false,
                status = if (providerStale) "天空快照已更新（权威端标陈旧）"
                else "天空快照已更新")
        }
    }

    fun refreshRoster() {
        val request = requestSnapshot() ?: return
        val client = readyClient(request) ?: return
        if (!begin(request, "读取名册中…")) return
        val summary = readAuthenticatedPayload(request, onFailure = { e ->
            // 名册没有「上次结果」语义：失败就清空，避免把旧名单当现状。
            commitIfCurrent(request) {
                it.copy(
                    busy = false,
                    rosterText = "",
                    status = "名册读取失败：${e.message ?: "未知错误"}")
            }
        }) {
            GatewayFormat.rosterSummary(client.roster(request.token))
        } ?: return
        commitIfCurrent(request) {
            it.copy(
                busy = false,
                rosterText = summary,
                status = "名册已更新")
        }
    }

    fun refreshPoses() {
        val request = requestSnapshot() ?: return
        val client = readyClient(request) ?: return
        if (!begin(request, "读取位姿中…")) return
        val summary = readAuthenticatedPayload(request, onFailure = { e ->
            // 与名册同理：失败清空，不把旧位姿当现状。
            commitIfCurrent(request) {
                it.copy(
                    busy = false,
                    posesText = "",
                    status = "位姿读取失败：${e.message ?: "未知错误"}")
            }
        }) {
            GatewayFormat.posesSummary(client.poses(request.token))
        } ?: return
        commitIfCurrent(request) {
            it.copy(
                busy = false,
                posesText = summary,
                status = "位姿已更新")
        }
    }

    fun refreshPasses(silent: Boolean = false) {
        if (silent && state.busy) return
        val request = requestSnapshot() ?: return
        val client = readyClient(request) ?: return
        if (!silent && !begin(request, "读取过境中…")) return
        // 用注入的时钟，测试才能固定「现在」；与状态刷新同一时间口径。
        val nowUnix = clock() / 1000
        val parsed = try {
            readAuthenticatedPayload(request, onFailure = { e ->
                commitIfCurrent(request) { current ->
                    staleOrFail(current, current.passesStale,
                        current.passesText.isNotBlank(), "过境", e.message ?: "未知错误")
                }
            }) {
                val json = client.passes(request.token)
                val targets = GatewayFormat.passTargets(json, nowUnix)
                PassesReply(
                    summary = GatewayFormat.passesSummary(json),
                    targets = targets,
                    tleAgeHours = GatewayFormat.tleAgeHours(json),
                    returned = json.getAsJsonArray("passes")?.size() ?: 0,
                    count = GatewayFormat.passesCount(json),
                    hours = GatewayFormat.passesHours(json),
                    minAltDeg = GatewayFormat.passesMinAltDeg(json),
                )
            }
        } finally {
            // 协程取消等未进入常规失败回调的路径也不能留下永久 busy=true。
            commitIfCurrent(request) { current ->
                if (current.busy) current.copy(busy = false) else current
            }
        } ?: return
        val (summary, targets) = parsed
        commitIfCurrent(request) { current ->
            // 刷新不得把「当前选中过境」重置回第一条：用户可能正用它跟多普勒。
            // 同名同升起时刻还在新列表里就继续选中它；它真的消失了才退回第一条，
            // 并在手动刷新时说明换了哪一条。
            val previousName = current.nextPassName
            val previousRise = current.nextPassRiseUnix
            val keep = if (previousName.isBlank()) -1 else targets.indexOfFirst {
                it.name == previousName && it.riseUnix == previousRise
            }
            val index = if (keep >= 0) keep else 0
            val droppedNote = when {
                keep > 0 -> "过境已更新（仍选中 $previousName）"
                keep < 0 && previousName.isNotBlank() && targets.isNotEmpty() ->
                    "过境已更新（原来选中的 $previousName 不在新列表里，改选第一条）"
                keep < 0 && previousName.isNotBlank() ->
                    "过境已更新（原来选中的 $previousName 已不可追）"
                parsed.returned == 0 -> "过境已更新：这次窗口内 0 条过境"
                targets.isEmpty() ->
                    "过境已更新：取到的 ${parsed.returned} 条都不可追" +
                        "（已落地平线或缺方位/峰值）"
                else -> "过境已更新"
            }
            withPassChoice(
                current.copy(
                    busy = false,
                    passesText = summary,
                    passesUpdatedUnix = nowUnix,
                    passesStale = false,
                    tleAgeHours = parsed.tleAgeHours,
                    passesReturned = parsed.returned,
                    passesCount = parsed.count,
                    passesHours = parsed.hours,
                    passesMinAltDeg = parsed.minAltDeg,
                    passChoices = targets,
                    status = if (silent) current.status else droppedNote,
                ),
                targets.getOrNull(index),
                index = index,
            )
        }
    }

    /**
     * 在已取到的过境列表里切到下一条（HUD「换过境」）。
     * 不足两条时什么都不做；切换后扁平字段整体换新，多普勒/轨迹/SDR 预填
     * 自然跟着换，不保留上一条的残留。
     *
     * 只在**仍可追**的过境里循环：列表要等刷新才更新，里面可能还留着已经
     * 落地平线的过境；「换过境」不该把用户带到一条已经结束的卫星上。全部
     * 都已结束时保持现选中项不动（界面按行状态如实标注）。
     */
    fun selectNextPass() {
        synchronized(connectionLock) {
            val current = state
            val choices = current.passChoices
            if (choices.size <= 1) return
            val nowUnix = clock() / 1000L
            var index = current.passChoiceIndex
            repeat(choices.size) {
                index = (index + 1) % choices.size
                if (passUsableAt(choices[index], nowUnix)) {
                    state = withPassChoice(current, choices[index], index)
                    return
                }
            }
        }
    }

    /**
     * 这条过境此刻是否还值得追：按 LOS（`losUnix` → 轨迹末点 → 峰值兜底）
     * 与 60 s 容差判断，与 [GatewayFormat.passTargets] 的筛选同口径。
     */
    private fun passUsableAt(pass: PassTarget, nowUnix: Long): Boolean {
        val los = when {
            pass.losUnix > 0L -> pass.losUnix
            pass.track.isNotEmpty() -> pass.track.last().unix
            else -> pass.peakUnix
        }
        return los >= nowUnix - 60L
    }

    /**
     * 选中指定的那一条过境（工作台「今晚」按行点「收听」时用）。
     *
     * 光把频点预填进面板不够：面板里的「下一条过境」轨迹/多普勒仍会被
     * 上一条选中项带走，结果是用第 2 条过境的频率跟第 1 条过境的轨迹。
     * 这里按「同名 + 同一升起时刻」在现有列表里定位，定位不到就不改状态
     * （返回 false），绝不凭空塞一条列表里没有的过境。
     */
    fun selectPass(pass: PassTarget): Boolean {
        synchronized(connectionLock) {
            val current = state
            val index = current.passChoices.indexOfFirst {
                it.name == pass.name && it.riseUnix == pass.riseUnix
            }
            if (index < 0) return false
            state = withPassChoice(current, current.passChoices[index], index)
            return true
        }
    }

    /** 扁平 nextPass* 字段整体换成 [target]；null 表示清空，不留上一条残留。 */
    private fun withPassChoice(
        base: GatewayUiState,
        target: PassTarget?,
        index: Int = 0,
    ): GatewayUiState = base.copy(
        passChoiceIndex = if (target == null) 0 else index,
        nextPassName = target?.name ?: "",
        nextPassRiseUnix = target?.riseUnix ?: 0L,
        nextPassPeakUnix = target?.peakUnix ?: 0L,
        nextPassRiseAzDeg = target?.riseAzDeg,
        nextPassMaxAltDeg = target?.maxAltDeg,
        nextPassDownlinkHz = target?.downlinkHz,
        nextPassDownlinkMode = target?.downlinkMode.orEmpty(),
        nextPassDownlinkCount = target?.downlinkCount,
        nextPassDownlinkOptions = target?.downlinkOptions.orEmpty(),
        nextPassTrack = target?.track.orEmpty(),
    )

    /**
     * 失败时的两种诚实结局（M4.3）：
     * - 有上次结果：保留旧摘要并标记 stale，状态行说明「未联网·上次结果」；
     * - 没有：明确说无上次结果，让用户回看包内内容（不凭空造摘要）。
     */
    private fun staleOrFail(
        state: GatewayUiState,
        stale: Boolean,
        hasLast: Boolean,
        kind: String,
        reason: String,
    ): GatewayUiState {
        if (!hasLast) {
            val status = if (kind == "融合位姿") {
                "融合位姿失败：$reason。" +
                    "现在可回工作台「刷新融合」重试，或确认手机端正在发送位姿。"
            } else {
                "${kind}失败：$reason（无上次结果，请回看包内内容）"
            }
            return state.copy(busy = false, status = status)
        }
        val prefix = if (stale) "仍未联网" else "未联网"
        // 融合位姿保留「融合位姿失败」前缀（其它面板沿用「未联网：…上次结果」），
        // 但陈旧标签仍统一走 GatewayFormat.STALE_OFFLINE_TAG。
        val status = if (kind == "融合位姿") {
            "融合位姿失败：$reason${GatewayFormat.STALE_OFFLINE_TAG}"
        } else {
            "$prefix：${kind}显示上次结果（$reason）"
        }
        val next = state.copy(busy = false, status = status)
        return when (kind) {
            "全景" -> next.copy(panoramaStale = true)
            "过境" -> next.copy(passesStale = true)
            "天空" -> next.copy(skyStale = true)
            "融合位姿" -> next.copy(fuseStale = true)
            else -> next.copy(statusStale = true)
        }
    }

    // ------------------------------------------------------------ SDR 授权

    /** 拉一次两机融合位姿（M3.2 的只读消费端）；不可用时只显示权威端原因。 */
    fun refreshFuse(silent: Boolean = false) {
        if (silent && state.busy) return
        val request = requestSnapshot() ?: return
        val client = readyClient(request) ?: return
        if (!silent && !begin(request, "读取融合位姿中…")) return
        val parsed = readAuthenticatedPayload(request, onFailure = { e ->
            commitIfCurrent(request) { current ->
                staleOrFail(current, current.fuseStale,
                    current.fuseText.isNotBlank(), "融合位姿", e.message ?: "未知错误")
            }
        }) {
            val json = client.fusedPose(request.token)
            Triple(
                GatewayFormat.fuseSummary(json),
                GatewayFormat.fuseFix(json),
                clock() / 1000,
            )
        } ?: return
        val (summary, fix, atUnix) = parsed
        commitIfCurrent(request) {
            it.copy(
                busy = false,
                fuseText = summary,
                fusedAzDeg = fix?.first,
                fusedAltDeg = fix?.second,
                // 不可用时清零时间戳：HUD 不会拿上一次的有效指向继续用。
                fuseUpdatedUnix = if (fix != null) atUnix else 0L,
                fuseStale = false,
                // 后台轮询不覆盖用户正在看的操作提示。
                status = if (silent) it.status else "融合位姿已更新")
        }
    }

    /** 拉一次桌面只读频谱快照（M2.6）；没有可读帧时如实报 503 原因。 */
    fun refreshSpectrum() {
        val request = requestSnapshot() ?: return
        val client = readyClient(request) ?: return
        if (!begin(request, "读取频谱快照中…")) return
        val snapshot = readAuthenticatedPayload(request, onFailure = { e ->
            failIfCurrent("频谱快照失败：${e.message}", request)
        }) {
            val data = client.spectrum(request.token)
            GatewayFormat.spectrumSummary(data) to GatewayFormat.spectrumLevels(data)
        } ?: return
        commitIfCurrent(request) {
            it.copy(
                busy = false,
                spectrumText = snapshot.first,
                spectrumLevels = snapshot.second,
                status = "频谱快照已更新")
        }
    }

    /** 拉一次桌面状态（站址/SDR/GNSS/租约/缺项）；失败保留旧值并标 stale。 */
    fun refreshStatus(silent: Boolean = false) {
        if (silent && state.busy) return
        val request = requestSnapshot() ?: return
        val client = readyClient(request) ?: return
        if (!silent && !begin(request, "读取桌面状态中…")) return
        val snapshot = readAuthenticatedPayload(request, onFailure = { e ->
            commitIfCurrent(request) { current ->
                staleOrFail(current, current.statusStale,
                    current.statusText.isNotBlank(), "桌面状态", e.message ?: "未知错误")
            }
        }) {
            val data = client.status(request.token)
            if (!GatewayFormat.isDesktopStatusEnvelope(data)) {
                throw DeviceGatewayException("状态回执缺 schema/at_utc/authority/station/sdr/gnss/missing 字段", 200)
            }
            if (!GatewayFormat.isDesktopStatusFresh(data, clock())) {
                throw DeviceGatewayException("状态快照源时间不新鲜或硬件数据时间缺失", 200)
            }
            val updatedAtMs = clock()
            val updatedElapsedMs = elapsedClock()
            StatusSnapshot(
                GatewayFormat.statusSummary(data),
                GatewayFormat.hardwareSummary(data),
                updatedAtMs,
                updatedElapsedMs,
                GatewayFormat.gnssFix(data),
                GatewayFormat.gnssFixAgeS(data),
            )
        } ?: return
        commitIfCurrent(request) {
            it.copy(
                busy = false,
                statusText = snapshot.statusText,
                hardwareText = snapshot.hardwareText,
                statusUpdatedAtMs = snapshot.updatedAtMs,
                statusUpdatedElapsedMs = snapshot.updatedElapsedMs,
                statusStale = false,
                gnssFix = snapshot.gnssFix,
                gnssFixAgeS = snapshot.gnssFixAgeS,
                // 后台轮询不覆盖用户正在看的操作提示。
                status = if (silent) it.status else "桌面状态已更新")
        }
    }

    private data class StatusSnapshot(
        val statusText: String,
        val hardwareText: String,
        val updatedAtMs: Long,
        val updatedElapsedMs: Long,
        val gnssFix: Boolean?,
        val gnssFixAgeS: Double?,
    )

    fun refreshSdrStatus() {
        val request = requestSnapshot() ?: return
        val client = readyClient(request) ?: return
        if (!beginLease(request, "读取 SDR 授权中…")) return
        val snapshot = readAuthenticatedPayload(request, onFailure = { e ->
            commitLeaseIfCurrent(request) {
                it.copy(busy = false, status = "SDR 状态失败：${e.message}")
            }
        }) {
            val data = client.sdrStatus(request.token)
            val summary = GatewayFormat.sdrSummary(data, request.deviceId)
            val active = data.get("active")?.takeIf { it.isJsonPrimitive }
                ?.asJsonPrimitive?.isBoolean == true &&
                data.getAsJsonPrimitive("active").asBoolean
            val lease = data.get("lease")?.takeIf { it.isJsonObject }?.asJsonObject
            val held = active && request.deviceId.isNotBlank() &&
                lease?.stringField("device_id") == request.deviceId
            summary to held
        } ?: return
        commitLeaseIfCurrent(request) {
            it.copy(
                busy = false,
                sdrText = snapshot.first,
                sdrHeld = snapshot.second,
                sdrLeaseId = if (snapshot.second) it.sdrLeaseId else "",
                status = "SDR 授权已更新",
            )
        }
    }

    private data class IssuedSdrLease(
        val leaseId: String,
        val renewed: Boolean,
        val summary: String,
    )

    private fun JsonObject.stringField(key: String): String? =
        get(key)?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }
            ?.asString?.trim()?.takeIf { it.isNotEmpty() }

    /** v2 签发回执必须完整且确属本机；任何半成功回执都不改持有状态。 */
    private fun validatedSdrIssuance(
        data: JsonObject,
        request: AuthenticatedRequest,
    ): IssuedSdrLease {
        if (data.stringField("schema") != "mbdsdr.sdr-lease/2") {
            throw DeviceGatewayException("SDR 签发回执 schema 不是 mbdsdr.sdr-lease/2", 200)
        }
        if (data.get("ok")?.takeIf { it.isJsonPrimitive }
                ?.asJsonPrimitive?.isBoolean != true || !data.getAsJsonPrimitive("ok").asBoolean) {
            throw DeviceGatewayException("SDR 签发回执 ok 不是 true", 200)
        }
        if (data.get("exclusive")?.takeIf { it.isJsonPrimitive }
                ?.asJsonPrimitive?.isBoolean != true ||
            !data.getAsJsonPrimitive("exclusive").asBoolean) {
            throw DeviceGatewayException("SDR 签发回执 exclusive 不是 true", 200)
        }
        val renewedEl = data.get("renewed")
        if (renewedEl?.isJsonPrimitive != true || !renewedEl.asJsonPrimitive.isBoolean) {
            throw DeviceGatewayException("SDR 签发回执 renewed 不是布尔值", 200)
        }
        val renewed = renewedEl.asBoolean
        val lease = data.get("lease")?.takeIf { it.isJsonObject }?.asJsonObject
            ?: throw DeviceGatewayException("SDR 签发回执缺 lease 明细", 200)
        val leaseId = lease.stringField("lease_id")
            ?: throw DeviceGatewayException("SDR 签发回执缺 lease.lease_id", 200)
        if (request.deviceId.isBlank() || lease.stringField("device_id") != request.deviceId) {
            throw DeviceGatewayException("SDR 签发回执 lease.device_id 不是本机", 200)
        }
        if (lease.stringField("role") != request.role) {
            throw DeviceGatewayException("SDR 签发回执 lease.role 与当前角色不符", 200)
        }
        if (request.sdrLeaseId.isBlank()) {
            if (renewed) {
                throw DeviceGatewayException("SDR 新申请回执意外声明续租", 200)
            }
        } else if (!renewed || leaseId != request.sdrLeaseId) {
            throw DeviceGatewayException("SDR 续租回执未确认同一 lease_id", 200)
        }
        return IssuedSdrLease(
            leaseId = leaseId,
            renewed = data.getAsJsonPrimitive("renewed").asBoolean,
            summary = GatewayFormat.sdrSummary(wrapLeaseAsStatus(data), request.deviceId),
        )
    }

    /** 申请/续租 SDR 独占授权；只续租本机已成功保留的 v2 lease_id。 */
    fun requestSdrLease(purpose: String? = null) {
        val request = requestSnapshot() ?: return
        if (request.role != "headset") {
            failIfCurrent("当前角色 ${request.role} 不能申请 SDR 授权（仅 headset）", request)
            return
        }
        val client = readyClient(request) ?: return
        if (!beginLease(request, "申请 SDR 授权中…")) return
        val issued = readAuthenticatedPayload(request, onFailure = { e ->
            commitLeaseIfCurrent(request) {
                it.copy(busy = false, status = "SDR 授权失败：${e.message}")
            }
        }) {
            val data = client.sdrLeaseV2(
                request.token,
                request.role,
                purpose,
                request.sdrLeaseId.takeIf { it.isNotBlank() },
            )
            validatedSdrIssuance(data, request)
        } ?: return
        commitLeaseIfCurrent(request) {
            it.copy(
                busy = false,
                sdrLeaseId = issued.leaseId,
                sdrHeld = true,
                sdrText = issued.summary,
                status = if (issued.renewed) "SDR 授权已续租" else "SDR 授权已签发",
            )
        }
    }

    fun releaseSdrLease() {
        val request = requestSnapshot() ?: return
        if (request.sdrLeaseId.isBlank()) {
            commitIfCurrent(request) {
                it.copy(
                    busy = false,
                    status = "SDR 释放失败：本机没有可释放的租约 ID（请先申请授权）",
                )
            }
            return
        }
        val client = readyClient(request) ?: return
        if (!beginLease(request, "释放 SDR 授权中…")) return
        val released = readAuthenticatedPayload(request, onFailure = { e ->
            // 409/陈旧 ID 只报错；保留原 ID 与摘要，不能冒充释放成功。
            commitLeaseIfCurrent(request) {
                it.copy(busy = false, status = "SDR 释放失败：${e.message}")
            }
        }) {
            val data = client.sdrReleaseV2(request.token, request.sdrLeaseId)
            if (data.stringField("schema") != "mbdsdr.sdr-lease/2" ||
                data.get("ok")?.takeIf { it.isJsonPrimitive }
                    ?.asJsonPrimitive?.isBoolean != true || !data.getAsJsonPrimitive("ok").asBoolean ||
                data.stringField("lease_id") != request.sdrLeaseId
            ) {
                throw DeviceGatewayException(
                    "SDR 释放回执未确认本机租约状态" +
                        (data.stringField("reason")?.let { "：$it" }.orEmpty()),
                    200,
                )
            }
            val releasedEl = data.get("released")
            if (releasedEl?.isJsonPrimitive != true || !releasedEl.asJsonPrimitive.isBoolean) {
                throw DeviceGatewayException("SDR 释放回执 released 不是布尔值", 200)
            }
            releasedEl.asBoolean
        } ?: return
        commitLeaseIfCurrent(request) {
            it.copy(
                busy = false,
                sdrLeaseId = "",
                sdrHeld = false,
                sdrText = "SDR 授权：本机已释放",
                status = if (released) "SDR 授权已释放"
                else "SDR 授权已释放（权威端已无生效租约）",
            )
        }
    }

    /** 把 `/sdr/lease` 的签发回执（lease/rtl_tcp 平铺）套成状态信封，复用同一摘要。 */
    private fun wrapLeaseAsStatus(leaseResponse: JsonObject): JsonObject {
        val out = JsonObject()
        out.addProperty("active", true)
        leaseResponse.get("lease")?.let { out.add("lease", it) }
        leaseResponse.get("rtl_tcp")?.let { out.add("rtl_tcp", it) }
        return out
    }
}
