package com.mbdsdr.spatial.net

import android.content.Context

/**
 * 只持久化配对所需的桌面地址、端口与上次的设备 id。
 *
 * 配对码与 token 是凭据，仍只留在进程内，不写磁盘；重启后用户只需重新输入
 * 6 位配对码，不必再找地址。
 */
data class SavedGatewayPairing(
    val host: String,
    val portText: String,
    val deviceId: String,
)

interface GatewayPairingStore {
    fun load(): SavedGatewayPairing?
    fun save(host: String, portText: String, deviceId: String)
}

/** 头显本地 SharedPreferences 实现；不依赖额外加密库，存的内容不是凭据。 */
class SharedPrefsGatewayPairingStore(context: Context) : GatewayPairingStore {
    private val prefs = context.applicationContext
        .getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    override fun load(): SavedGatewayPairing? {
        val host = prefs.getString(KEY_HOST, "").orEmpty().trim()
        val portText = prefs.getString(KEY_PORT, "").orEmpty().trim()
        if (host.isEmpty() || portText.isEmpty()) return null
        return SavedGatewayPairing(
            host = host,
            portText = portText,
            deviceId = prefs.getString(KEY_DEVICE_ID, "").orEmpty(),
        )
    }

    override fun save(host: String, portText: String, deviceId: String) {
        prefs.edit()
            .putString(KEY_HOST, host.trim())
            .putString(KEY_PORT, portText.trim())
            .putString(KEY_DEVICE_ID, deviceId)
            .apply()
    }

    private companion object {
        const val PREFS_NAME = "mbdsdr_gateway_pairing"
        const val KEY_HOST = "host"
        const val KEY_PORT = "port"
        const val KEY_DEVICE_ID = "device_id"
    }
}
