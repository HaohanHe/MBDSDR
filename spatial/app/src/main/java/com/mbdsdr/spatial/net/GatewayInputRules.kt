package com.mbdsdr.spatial.net

/**
 * 网关连接三件套（地址 / 端口 / 配对码）的校验与可读提示。
 *
 * [pair] 与界面提示共用这一份规则：界面上看到的原因，就是点「配对」时真正
 * 会失败的原因，不出现「界面说没问题、点了才报错」的两套口径。
 * 这是纯函数对象，JVM 单测可直接覆盖非法输入。
 */
object GatewayInputRules {
    const val HOST_EXAMPLE = "192.168.1.20"
    const val PORT_EXAMPLE = "8771"
    const val CODE_EXAMPLE = "123456"

    /** 合法返回 null；不合法返回一句能照做的可读提示。 */
    fun hostError(host: String): String? =
        if (host.trim().isEmpty()) {
            "请先填桌面地址（局域网 IP，如 $HOST_EXAMPLE）"
        } else {
            null
        }

    fun portError(portText: String): String? {
        val port = portText.trim().toIntOrNull()
        return if (port == null || port !in 1..65535) {
            "端口不合法：请填 1–65535 的整数，如 $PORT_EXAMPLE" +
                "（当前「${portText.trim()}」）"
        } else {
            null
        }
    }

    fun codeError(code: String): String? =
        if (!Regex("^\\d{6}$").matches(code)) {
            "配对码必须是 6 位数字，如 $CODE_EXAMPLE（当前 ${code.length} 位）"
        } else {
            null
        }

    /** 三项按「地址 → 端口 → 配对码」顺序给出第一条错误；全合法返回 null。 */
    fun firstError(host: String, portText: String, code: String): String? =
        hostError(host) ?: portError(portText) ?: codeError(code)
}
