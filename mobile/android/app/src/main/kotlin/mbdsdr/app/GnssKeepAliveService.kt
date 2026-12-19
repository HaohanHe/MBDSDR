package mbdsdr.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder

/**
 * USB GNSS 后台守护前台服务。
 *
 * 手机端「USB GNSS 实时在线」：应用退到后台后 Android 可能冻结/回收进程，
 * 串口读取与自动重连会随之停掉。本项目在 USB GNSS 曾经连上后启动本服务，
 * 用常驻通知如实告知用户「守护中」，并让读取/重连继续在后台工作。
 * 仅与已授权/已打开的 USB 串口设备相关（connectedDevice 类型）。
 */
class GnssKeepAliveService : Service() {

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val notification = buildNotification()
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(
                    NOTIFICATION_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE,
                )
            } else {
                startForeground(NOTIFICATION_ID, notification)
            }
        } catch (t: Throwable) {
            // 系统拒绝前台服务（例如后台启动限制）：记录并自行停止，不崩进程；
            // Dart 侧对调用失败保持静默，GNSS 读取照常在前台工作。
            android.util.Log.w("GnssKeepAlive", "startForeground failed", t)
            stopSelf()
            return START_NOT_STICKY
        }
        return START_STICKY
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            if (manager.getNotificationChannel(CHANNEL_ID) == null) {
                val channel = NotificationChannel(
                    CHANNEL_ID,
                    "USB GNSS 后台守护",
                    NotificationManager.IMPORTANCE_LOW,
                )
                channel.description = "保持 USB GNSS 串口在后台读取定位与自动重连"
                manager.createNotificationChannel(channel)
            }
        }
    }

    private fun buildNotification(): Notification {
        val openIntent = Intent(this, MainActivity::class.java)
        val pendingFlags = PendingIntent.FLAG_UPDATE_CURRENT or
            (if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) PendingIntent.FLAG_IMMUTABLE else 0)
        val contentIntent = PendingIntent.getActivity(this, 0, openIntent, pendingFlags)
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
        }
        return builder
            .setContentTitle("MBDSDR")
            .setContentText("USB GNSS 守护中：后台读取定位，支持自动重连")
            .setSmallIcon(R.drawable.ic_stat_pass)
            .setContentIntent(contentIntent)
            .setOngoing(true)
            .build()
    }

    companion object {
        const val CHANNEL_ID = "mbdsdr_gnss_keepalive"
        const val NOTIFICATION_ID = 4401

        fun start(context: Context) {
            val intent = Intent(context, GnssKeepAliveService::class.java)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, GnssKeepAliveService::class.java))
        }
    }
}
