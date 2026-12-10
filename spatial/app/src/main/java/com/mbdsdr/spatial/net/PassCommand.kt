package com.mbdsdr.spatial.net

/**
 * `headset.start_pass` 的本地解析：把 pass_id 解析成「对准 + 预填 SDR」。
 *
 * 只做接收前的准备，**不启动 SDR、不解调**——硬件确认仍由用户在面板里点。
 * pass_id 接受三种写法，任何歧义都拒绝，不按名字猜第一颗：
 * - `name@rise_unix`（由 `/passes` 的 name + rise_unix 拼出的规范 id）
 * - `name`（仅当本次快照里该名字唯一时）
 * - `next`（本次快照里最早的一条）
 */
object PassCommand {

    /** 成功时交给 HUD 的动作；[altDeg] 对 AOS 前是 5° 视轴提示，不是真实卫星高度。 */
    data class Action(
        val passId: String,
        val name: String,
        val azDeg: Double,
        val altDeg: Double,
        val downlinkHz: Double?,
        val downlinkMode: String,
        val presetMhz: Double?,
    )

    /** 失败原因；[code] 直接进命令回执，[message] 给人看。 */
    data class Rejection(val code: String, val message: String)

    sealed class Result {
        data class Ok(val action: Action) : Result()
        data class Fail(val rejection: Rejection) : Result()
    }

    const val DEFAULT_AOS_ALT_DEG = 5.0

    fun canonicalId(pass: PassTarget): String = "${pass.name}@${pass.riseUnix}"

    fun resolve(
        requested: String,
        passes: List<PassTarget>,
        nowUnix: Long,
        passesFresh: Boolean = true,
    ): Result {
        val key = requested.trim()
        if (key.isEmpty()) {
            return fail("missing_pass_id", "start_pass 需要 pass_id（规范写法 name@rise_unix）")
        }
        if (passes.isEmpty()) {
            return fail("no_passes", "当前没有可用过境；先在「头顶」刷新过境")
        }
        if (!passesFresh) {
            // 旧过境不能用来「开收」：先让用户刷新，避免按过期 AOS 对准。
            return fail("passes_stale", "过境数据已过期；先在「头顶」刷新过境再开收")
        }
        val match = when {
            // 不假设调用方一定排好序：next 明确取最早起飞的一条。
            key.equals("next", ignoreCase = true) -> listOf(passes.minBy { it.riseUnix })
            else -> passes.filter { pass ->
                key.equals(canonicalId(pass), ignoreCase = true) ||
                    key.equals(pass.name, ignoreCase = true)
            }
        }
        if (match.isEmpty()) {
            val choices = passes.take(3).joinToString(" / ") { canonicalId(it) }
            return fail("pass_not_found", "没有 pass_id=$key；可选 $choices")
        }
        if (match.size > 1) {
            val choices = match.joinToString(" / ") { canonicalId(it) }
            return fail("pass_ambiguous", "$key 对应多条过境，请用规范 id：$choices")
        }
        val pass = match.single()
        if (pass.peakUnix < nowUnix - 60L) {
            return fail("pass_ended", "${pass.name} 这条过境已结束；请刷新过境")
        }
        val point = PassTrack.pointAt(pass.track, nowUnix)
        val az = point?.first ?: pass.riseAzDeg
        // 轨迹时间范围外 pointAt 会夹到端点；没有轨迹时只提示 AOS 方位，
        // 高度不假装是真实卫星高度。
        val alt = point?.second ?: DEFAULT_AOS_ALT_DEG
        if (!az.isFinite() || !alt.isFinite() ||
            az < 0.0 || az >= 360.0 || alt < 0.0 || alt > 90.0
        ) {
            return fail("pass_bad_geometry", "${pass.name} 的方位/高度不合法，未对准")
        }
        val mode = pass.downlinkMode.trim()
        return Result.Ok(
            Action(
                passId = canonicalId(pass),
                name = pass.name,
                azDeg = az,
                altDeg = alt,
                downlinkHz = pass.downlinkHz,
                downlinkMode = mode,
                presetMhz = pass.downlinkHz?.div(1e6),
            ),
        )
    }

    private fun fail(code: String, message: String): Result =
        Result.Fail(Rejection(code, message))
}
