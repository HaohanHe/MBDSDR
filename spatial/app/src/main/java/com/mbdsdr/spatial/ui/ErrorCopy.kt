package com.mbdsdr.spatial.ui

/**
 * 面向用户的两段式错误文案：
 * - [headline] 出了什么事（人话，不带 URL / 异常类名 / 内部错误码）
 * - [detail]   原始信息原样保留供排查（永不吞掉技术细节）
 *
 * 纯 Kotlin 对象（仿 UsbHostReport 的纯函数先例），JVM 单测见 FriendlyErrorTest。
 */
data class FriendlyText(
    val headline: String,
    val detail: String,
)

object FriendlyError {
    const val UNKNOWN_DETAIL = "未知错误"
    const val FALLBACK_REASON = "操作没有成功"
    const val FALLBACK_UNKNOWN_REASON = "操作没有成功，也没有拿到更多信息；稍后重试"

    /**
     * @param raw 原始错误串（e.message / exceptionOrNull()?.message 等），可为空
     * @param context 动作短语，如「配对失败」「打开工作台失败」
     * @param status HTTP 状态码（网关异常时带）
     * @param errorCode 网关返回的稳定错误码（如 bad_code / locked / sdr_leased）
     */
    fun translate(
        raw: String?,
        context: String = "",
        status: Int? = null,
        errorCode: String? = null,
    ): FriendlyText {
        val detail = raw?.trim().orEmpty().ifEmpty { UNKNOWN_DETAIL }
        val reason = reasonFor(detail, status, errorCode)
        val headline = if (context.isBlank()) reason else "$context：$reason"
        return FriendlyText(headline, detail)
    }

    /**
     * 单行文案（状态栏 / 提示条用）：人话标题 + 括号里的原始 detail。
     * detail 为空或是「未知错误」或已包含在标题里时不重复追加。
     */
    fun line(
        raw: String?,
        context: String = "",
        status: Int? = null,
        errorCode: String? = null,
    ): String {
        val t = translate(raw, context, status, errorCode)
        return if (t.detail == UNKNOWN_DETAIL || t.headline.contains(t.detail)) {
            t.headline
        } else {
            "${t.headline}（${t.detail}）"
        }
    }

    internal fun reasonFor(detail: String, status: Int?, errorCode: String?): String {
        val lower = detail.lowercase()
        val code = errorCode?.lowercase().orEmpty()
        return when {
            status == 429 || code == "locked" ||
                detail.contains("锁定") || detail.contains("配对失败过多") ->
                "错误次数太多，暂时被锁定；稍等一会儿，在电脑端重新查看配对码再试"
            code == "bad_code" || detail.contains("配对码不正确") || detail.contains("配对码错误") ||
                detail.contains("配对码已轮换") || detail.contains("配对码或已轮换") ->
                "配对码不正确或已轮换；在电脑端「多设备网关」里看当前 6 位码再输入"
            detail.contains("IPv4") || detail.contains("主机必须") ->
                "桌面地址要填局域网 IPv4 地址（例如 192.168.1.20）"
            code == "bad_role" || detail.contains("角色必须是") ->
                "设备角色不合法；在电脑端改用头显角色配对"
            code == "command_role_denied" || (detail.contains("角色") && detail.contains("不能")) ->
                "当前设备角色没有这项权限；在电脑端改用头显角色配对"
            status == 401 || code == "unauthorized" || lower.contains("unauthorized") ||
                detail.contains("缺少或无效的设备 token") ->
                "未通过网关验证；重新配对或重新输入配对码"
            (status == 409 && code !in setOf("sdr_lease_stale", "no_lease", "not_holder") &&
                !detail.contains("租约")) || code == "sdr_busy_desktop" || code == "sdr_leased" ||
                detail.contains("占用") || detail.contains("借用中") ->
                "SDR 正被桌面端或其他设备使用；等对方释放后再试"
            code == "sdr_lease_stale" || code == "no_lease" || code == "not_holder" ||
                detail.contains("租约") ->
                "SDR 授权租约已失效；重新申请授权"
            lower.contains("connection refused") || lower.contains("connectexception") ||
                lower.contains("failed to connect") || detail.contains("连不上") ->
                "连不上桌面网关；确认电脑端 MBDSDR 已启动「多设备网关」，并与本机在同一局域网"
            lower.contains("timed out") || lower.contains("timeout") ||
                lower.contains("sockettimeout") ->
                "桌面网关响应超时；检查电脑端是否仍在运行后重试"
            lower.contains("unknownhost") || lower.contains("unable to resolve host") ||
                lower.contains("no address associated") ->
                "找不到这台电脑；检查地址是否填错、是否在同一局域网"
            detail.contains("不是 JSON") || detail.contains("不是 Json") ->
                "这个地址上的服务不像 MBDSDR 网关（或网关版本过旧）；核对地址与端口"
            status == 404 || code == "not_found" ->
                "桌面网关没有这个接口；确认电脑端与头显端是同一版本"
            status != null && status >= 500 ->
                "桌面网关内部出错；查看电脑端日志或稍后重试"
            status != null && status in 400..499 ->
                "请求被桌面网关拒绝；检查输入后重试"
            detail == UNKNOWN_DETAIL ->
                FALLBACK_UNKNOWN_REASON
            else ->
                FALLBACK_REASON
        }
    }
}
