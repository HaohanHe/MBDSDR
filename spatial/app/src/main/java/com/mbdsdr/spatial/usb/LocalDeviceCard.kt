package com.mbdsdr.spatial.usb

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.mbdsdr.spatial.gnss.GnssFixFormat
import com.mbdsdr.spatial.gnss.LocalGnssHub
import com.mbdsdr.spatial.sdr.usb.LocalSdrHub
import com.mbdsdr.spatial.ui.ActionChip
import com.mbdsdr.spatial.ui.EmptyHint
import com.mbdsdr.spatial.ui.NoticeLine
import com.mbdsdr.spatial.ui.StatusChip
import com.mbdsdr.spatial.ui.UiTokens
import com.mbdsdr.spatial.ui.UiType
import com.pico.spatial.ui.design.Text

/**
 * 工作台「系统」页的本地设备能力卡：诚实汇报系统 USB host 声明、当前枚举到的
 * 外设，以及每个设备的授权状态。
 *
 * - 无 USB host / 无设备：走 EmptyHint 的诚实空态，不阻断任何既有路径；
 * - 热插拔：只在卡片位于组合树期间注册 ATTACHED / DETACHED 运行时接收器
 *   （Manifest 不声明 USB_DEVICE_ATTACHED intent-filter，插入外设不会重启界面、
 *   打断演示剧本）；
 * - GNSS 串口（U1）：授权后可连接/断开；NMEA 只进进程内存，站址要用户显式点
 *   「使用本地站址」才生效（见 LocalGnssHub）；
 * - 其它设备（SDR 等）：U0 阶段只到「枚举 + 授权」，能收什么由后续会话层接入后再报。
 */
@Composable
fun LocalDeviceCard(modifier: Modifier = Modifier) {
    val context = LocalContext.current
    val gate = remember { UsbPermissionGate(context) }
    var supported by remember { mutableStateOf(UsbHostProbe.hostSupported(context)) }
    var devices by remember { mutableStateOf(UsbHostProbe.usbDevices(context)) }
    var grantedNames by remember { mutableStateOf(emptySet<String>()) }
    var note by remember { mutableStateOf<String?>(null) }

    fun refresh() {
        supported = UsbHostProbe.hostSupported(context)
        devices = UsbHostProbe.usbDevices(context)
        val manager = context.getSystemService(Context.USB_SERVICE) as? UsbManager
        grantedNames = if (manager == null) {
            emptySet()
        } else {
            devices.filter { manager.hasPermission(it) }.map { it.deviceName }.toSet()
        }
        // SDR 直插（U2）：把「已授权的 RTL2832U」同步给 LocalSdrHub，SdrPanel 据此出现本地源选项。
        LocalSdrHub.refresh(context)
        if (devices.isEmpty()) note = null
    }

    DisposableEffect(Unit) {
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(ctx: Context?, intent: Intent?) {
                refresh()
            }
        }
        val filter = IntentFilter().apply {
            addAction(UsbManager.ACTION_USB_DEVICE_ATTACHED)
            addAction(UsbManager.ACTION_USB_DEVICE_DETACHED)
        }
        ContextCompat.registerReceiver(
            context,
            receiver,
            filter,
            ContextCompat.RECEIVER_NOT_EXPORTED,
        )
        onDispose { runCatching { context.unregisterReceiver(receiver) } }
    }

    val snapshot = LocalUsbSnapshot(supported, devices.map { UsbHostProbe.toLocalDevice(it) })

    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text("本地设备（USB 直插）", style = UiType.Value, color = UiTokens.TextPrimary)
                Text(
                    "能力协商：系统声明什么就报什么，不假装支持",
                    style = UiType.Caption,
                    color = UiTokens.TextMuted,
                )
            }
            ActionChip(text = "刷新", onClick = { refresh() })
        }
        if (!supported || devices.isEmpty()) {
            EmptyHint(UsbHostReport.headline(snapshot))
        } else {
            Text(
                UsbHostReport.headline(snapshot),
                style = UiType.Caption,
                color = UiTokens.TextSecondary,
            )
            for (device in devices) {
                LocalDeviceRow(
                    device = device,
                    granted = device.deviceName in grantedNames,
                    onRequestPermission = {
                        val local = UsbHostProbe.toLocalDevice(device)
                        gate.request(device) { ok ->
                            note = if (ok) {
                                "已授权：${local.idHex}（${local.label}）"
                            } else {
                                "未授权：${local.idHex}（${local.label}）"
                            }
                            refresh()
                        }
                    },
                    onConnectGnss = {
                        val local = UsbHostProbe.toLocalDevice(device)
                        LocalGnssHub.connect(context.applicationContext, device, local.idHex)
                    },
                    onDisconnectGnss = { LocalGnssHub.disconnect() },
                )
            }
        }
        note?.let { NoticeLine(it, UiTokens.Honest) }
    }
}

@Composable
private fun LocalDeviceRow(
    device: UsbDevice,
    granted: Boolean,
    onRequestPermission: () -> Unit,
    onConnectGnss: () -> Unit,
    onDisconnectGnss: () -> Unit,
) {
    val local = UsbHostProbe.toLocalDevice(device)
    val gnssDevice = local.capability == LocalUsbCapability.GNSS_SERIAL
    val thisGnssActive = gnssDevice && LocalGnssHub.connected && LocalGnssHub.deviceIdHex == local.idHex
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(UiTokens.NeutralTrack)
            .padding(10.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(
                    UsbHostReport.deviceLine(local),
                    style = UiType.Body,
                    color = UiTokens.TextPrimary,
                )
                Text(
                    UsbHostReport.readinessLine(local),
                    style = UiType.Caption,
                    color = UiTokens.TextSecondary,
                )
            }
            StatusChip(
                text = if (granted) "已授权" else "未授权",
                tone = if (granted) UiTokens.Success else UiTokens.TextTertiary,
            )
            if (!granted) {
                ActionChip(text = "授权", onClick = onRequestPermission)
            }
        }
        if (gnssDevice && granted) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                ActionChip(
                    text = if (thisGnssActive) "断开 GNSS" else "连接 GNSS",
                    onClick = { if (thisGnssActive) onDisconnectGnss() else onConnectGnss() },
                )
                if (thisGnssActive) {
                    ActionChip(
                        text = "使用本地站址",
                        on = LocalGnssHub.useLocalFix,
                        enabled = LocalGnssHub.fix.hasFix || LocalGnssHub.useLocalFix,
                        onClick = { LocalGnssHub.useLocalFix = !LocalGnssHub.useLocalFix },
                    )
                }
            }
        }
        if (thisGnssActive) {
            StatusChip(
                text = if (LocalGnssHub.fix.hasFix) "本地定位有效" else "等待有效定位",
                tone = if (LocalGnssHub.fix.hasFix) UiTokens.Success else UiTokens.Honest,
            )
            Text(
                LocalGnssHub.status,
                style = UiType.Caption,
                color = UiTokens.TextSecondary,
            )
            Text(
                GnssFixFormat.fixLine(LocalGnssHub.fix),
                style = UiType.Caption,
                color = UiTokens.TextPrimary,
            )
            if (LocalGnssHub.fix.hasFix) {
                Text(
                    GnssFixFormat.SOURCE_NOTE,
                    style = UiType.Caption,
                    color = UiTokens.TextMuted,
                )
            }
        }
    }
}
