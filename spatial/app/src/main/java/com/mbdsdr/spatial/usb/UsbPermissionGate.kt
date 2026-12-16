package com.mbdsdr.spatial.usb

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.os.Handler
import android.os.Looper
import androidx.core.content.ContextCompat

/**
 * USB 设备授权门：对 UsbManager.requestPermission 的一次性等待封装。
 *
 * PICO OS 6 基线是 Android 14（API 34），这里有两处必须遵守的硬约束：
 * - PendingIntent 必须带 FLAG_MUTABLE：系统要往 Intent 里写 EXTRA_DEVICE /
 *   EXTRA_PERMISSION_GRANTED，IMMUTABLE 会把结果整包丢掉；
 * - 运行时注册的接收器必须显式给导出标志：权限结果用 RECEIVER_NOT_EXPORTED
 *   （广播由系统经本应用的 PendingIntent 投递，不需要对外导出，也防第三方冒充放行）。
 *
 * 同一时刻只保留一个在途请求：新请求会把旧请求以 false 结束，不静默悬挂；
 * 超时（默认 90 秒）同样按「未授予」回调。请在主线程调用。
 */
class UsbPermissionGate(private val context: Context) {
    private val handler = Handler(Looper.getMainLooper())
    private var active: PendingUsbPermission? = null

    fun hasPermission(device: UsbDevice): Boolean {
        val manager = context.getSystemService(Context.USB_SERVICE) as? UsbManager ?: return false
        return manager.hasPermission(device)
    }

    fun request(
        device: UsbDevice,
        timeoutMs: Long = DEFAULT_TIMEOUT_MS,
        onResult: (Boolean) -> Unit,
    ) {
        active?.settle(false)
        val manager = context.getSystemService(Context.USB_SERVICE) as? UsbManager
        if (manager == null) {
            onResult(false)
            return
        }
        if (manager.hasPermission(device)) {
            onResult(true)
            return
        }
        val pending = PendingUsbPermission(context, handler, onResult)
        active = pending
        pending.arm(timeoutMs)
        try {
            manager.requestPermission(device, permissionIntent())
        } catch (e: RuntimeException) {
            pending.settle(false)
        }
    }

    private fun permissionIntent(): PendingIntent = PendingIntent.getBroadcast(
        context,
        0,
        Intent(ACTION_USB_PERMISSION).setPackage(context.packageName),
        PendingIntent.FLAG_MUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )

    private class PendingUsbPermission(
        private val context: Context,
        private val handler: Handler,
        private val onResult: (Boolean) -> Unit,
    ) {
        private var settled = false
        private var timeout: Runnable? = null
        private var receiver: BroadcastReceiver? = null

        fun arm(timeoutMs: Long) {
            val localReceiver = object : BroadcastReceiver() {
                override fun onReceive(ctx: Context?, intent: Intent?) {
                    if (intent?.action != ACTION_USB_PERMISSION) return
                    settle(intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false))
                }
            }
            receiver = localReceiver
            ContextCompat.registerReceiver(
                context,
                localReceiver,
                IntentFilter(ACTION_USB_PERMISSION),
                ContextCompat.RECEIVER_NOT_EXPORTED,
            )
            val timer = Runnable { settle(false) }
            timeout = timer
            handler.postDelayed(timer, timeoutMs)
        }

        fun settle(granted: Boolean) {
            if (settled) return
            settled = true
            timeout?.let { handler.removeCallbacks(it) }
            timeout = null
            receiver?.let { runCatching { context.unregisterReceiver(it) } }
            receiver = null
            onResult(granted)
        }
    }

    companion object {
        const val ACTION_USB_PERMISSION = "com.mbdsdr.spatial.USB_PERMISSION"
        const val DEFAULT_TIMEOUT_MS = 90_000L
    }
}
