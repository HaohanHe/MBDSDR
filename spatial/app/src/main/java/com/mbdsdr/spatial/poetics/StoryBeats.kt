package com.mbdsdr.spatial.poetics

/**
 * 首戴脚本的外部状态：每一步能不能正常展示，只由这些布尔值决定。
 *
 * 这些值都来自事实层/平台层（星表、手势授权、导览门槛、网关配对），
 * 叙事层不自己推断「应该可用」。缺省一律按不可用处理，宁可少说一句。
 */
data class IntroState(
    val baseReady: Boolean,
    val baseFailure: String?,
    val handReady: Boolean,
    val handReason: String?,
    val tourAvailable: Boolean,
    val tarotAvailable: Boolean,
    val gatewayPaired: Boolean,
)

/**
 * 一步 story beat。[atSec] 是进入沉浸后的秒数（相对，不依赖墙钟）。
 * [degraded] 为 true 表示这一步已降级成「说明为什么不能用」。
 */
data class StoryBeat(
    val atSec: Int,
    val line: String,
    val degraded: Boolean = false,
)

/**
 * 首次戴上 3 分钟脚本（spec §8.2）。
 *
 * 三条约束：
 * - 只决定「此刻该说哪一句」，不驱动任何自动操作（不自动开始接收、不自动翻牌）；
 * - 任一步失败只降级该步，不中断整段，也不隐藏后续步骤；
 * - 每屏只有一句叙事，调用方按 [beatAt] 取当前步即可。
 */
object StoryBeats {
    /** 整段脚本的时长；超过之后 HUD 回到常驻的「今夜」一行。 */
    const val TOTAL_SEC = 180

    private val timed = listOf(0, 20, 50, 80, 120, 150)

    fun beats(f: SkyFacts, s: IntroState): List<StoryBeat> {
        val tonight = Narrative.tonightLine(f)
        return listOf(
            StoryBeat(
                timed[0],
                if (s.baseReady) {
                    "星空已就位：这是按真实星表画的天球，不是贴图动画。"
                } else if (s.baseFailure != null) {
                    "星表加载失败：${s.baseFailure}。此刻只能看时间与设备状态，星名不可用。"
                } else {
                    "星表加载中：星点会先出来，名称稍后补齐。"
                },
                degraded = !s.baseReady,
            ),
            StoryBeat(
                timed[1],
                if (s.handReady) {
                    "抬手指一颗星，停一秒，我告诉你它叫什么。"
                } else {
                    "手部追踪不可用" + (s.handReason?.let { "（$it）" } ?: "") +
                        "；用控制台的「方位/高度」步进同样能指星。"
                },
                degraded = !s.handReady,
            ),
            StoryBeat(timed[2], tonight, degraded = false),
            StoryBeat(
                timed[3],
                if (s.tourAvailable) {
                    "今夜导览可以从月亮开始；点「控制台 → 导览」一步一步看，不想看就停下。"
                } else {
                    "这一刻没有地平线以上的亮目标，导览跳过；可在控制台把时间快进，或换一个站址再看。"
                },
                degraded = !s.tourAvailable,
            ),
            StoryBeat(
                timed[4],
                if (s.tarotAvailable) {
                    "也可以翻开一张星象牌：每张牌都指一个此刻真的在天上的目标。"
                } else {
                    "此刻没有可指的牌面目标，星象牌只作叙事，先不翻。"
                },
                degraded = !s.tarotAvailable,
            ),
            StoryBeat(
                timed[5],
                if (s.gatewayPaired) {
                    // 配对不等于「正在接收」：只指到真的能做的两件事——
                    // 工作台「今晚」列表，与常驻 HUD 的 SDR/GNSS 链路行。
                    "实时链路已就绪：工作台「今晚」列的是未来 24 小时真能追的" +
                        "过境；桌面 SDR/GNSS 状态常驻在 HUD 链路行。"
                } else {
                    "现在是示例站址，方位不代表你窗外；可加载观测包，或进「工作台 → 网关」配对手机/桌面。"
                },
                degraded = !s.gatewayPaired,
            ),
        )
    }

    /**
     * 当前该显示的一步：取 [elapsedSec] 之前最后一个到时的 beat。
     * 负数按 0 处理；超过 [TOTAL_SEC] 仍返回最后一步，由调用方决定是否收起。
     */
    fun beatAt(beats: List<StoryBeat>, elapsedSec: Int): StoryBeat? {
        if (beats.isEmpty()) return null
        val t = elapsedSec.coerceAtLeast(0)
        return beats.lastOrNull { it.atSec <= t } ?: beats.first()
    }

    /** 开场是否已结束；调用方据此把 HUD 还给常驻读数。 */
    fun finished(elapsedSec: Int): Boolean = elapsedSec >= TOTAL_SEC
}
