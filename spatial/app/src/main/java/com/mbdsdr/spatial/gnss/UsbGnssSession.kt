package com.mbdsdr.spatial.gnss

import android.content.Context
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbManager
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import com.hoho.android.usbserial.driver.UsbSerialPort
import com.hoho.android.usbserial.driver.UsbSerialProber
import java.util.Locale

/**
 * USB 串口 GNSS 直插会话（usb-serial-for-android 3.12.0，MIT）。
 *
 * - 只认库里已有驱动的 USB 串口芯片（CH340/CH341/CP2102/FTDI/PL2303/CDC 等），
 *   不认识就如实拒绝，不猜协议；
 * - 打开端口后按 [baudrates] 逐档试读，窗口内累计 ≥3 条校验和正确的 NMEA 才锁定
 *   波特率（口径与桌面自有实现 mbdsdr_ai/serial_gnss.py 的 auto_detect 一致）；
 * - 读线程逐行喂 [GnssFixMerger]，状态经 [onUpdate] 回到主线程；
 * - 不写盘、不写包；断线即收尾并如实报告。
 */
class UsbGnssSession(
    context: Context,
    private val baudrates: List<Int> = DEFAULT_BAUDRATES,
    private val detectWindowMs: Long = DETECT_WINDOW_MS,
    private val onUpdate: (GnssFixSnapshot, String) -> Unit,
    private val onClosed: () -> Unit = {},
) {
    private val appContext = context.applicationContext
    private val mainHandler = Handler(Looper.getMainLooper())
    private val merger = GnssFixMerger()
    @Volatile
    private var running = false
    @Volatile
    private var activeBaud: Int? = null
    private var thread: Thread? = null

    fun start(device: UsbDevice): Boolean {
        if (running) return true
        val manager = appContext.getSystemService(Context.USB_SERVICE) as? UsbManager
        if (manager == null) {
            publish("系统没有 USB 服务", GnssFixSnapshot.NONE)
            return false
        }
        if (!manager.hasPermission(device)) {
            publish("未授权：先在「本地设备」卡里点「授权」", GnssFixSnapshot.NONE)
            return false
        }
        val driver = UsbSerialProber.getDefaultProber().probeDevice(device)
        if (driver == null) {
            publish(
                "不是已支持的 USB 串口（库内驱动：CH340/CH341/CP2102/FTDI/PL2303/CDC）",
                GnssFixSnapshot.NONE,
            )
            return false
        }
        val connection = manager.openDevice(device)
        if (connection == null) {
            publish("无法打开 USB 设备（可能被其他应用占用）", GnssFixSnapshot.NONE)
            return false
        }
        val port = driver.ports.firstOrNull()
        if (port == null) {
            connection.close()
            publish("串口设备没有可用端口", GnssFixSnapshot.NONE)
            return false
        }
        running = true
        publish("正在探测波特率（${baudrates.joinToString("/")}）…", GnssFixSnapshot.NONE)
        val t = Thread({ runSession(port, connection) }, "mbdsdr-usb-gnss")
        t.isDaemon = true
        thread = t
        t.start()
        return true
    }

    fun stop() {
        if (!running && thread == null) return
        running = false
        thread?.interrupt()
    }

    private fun runSession(port: UsbSerialPort, connection: UsbDeviceConnection) {
        var failed = false
        try {
            if (!openPort(port, connection)) {
                failed = true
                publish("无法打开串口端口", GnssFixSnapshot.NONE)
                return
            }
            val baud = detectBaud(port)
            if (baud == null) {
                if (running) {
                    failed = true
                    publish(
                        "未读到合法 NMEA（波特率 ${baudrates.joinToString("/")} 都试过）；" +
                            "核对模块波特率或换用库内支持的串口芯片",
                        GnssFixSnapshot.NONE,
                    )
                }
                return
            }
            activeBaud = baud
            readLoop(port)
        } catch (e: Exception) {
            if (running) {
                failed = true
                publish(
                    "串口读取中断：${e.javaClass.simpleName}: ${e.message.orEmpty()}",
                    GnssFixSnapshot.NONE,
                )
            }
        } finally {
            runCatching { port.close() }
            runCatching { connection.close() }
            val wasRunning = running
            running = false
            activeBaud = null
            if (wasRunning && !failed) publish("已断开", GnssFixSnapshot.NONE)
            // 会话线程无论正常停止、拔线还是读失败都会走到这里；通知持有者清掉
            // connected/fix，避免拔线后仍显示「断开 GNSS」且无法再点「连接 GNSS」。
            mainHandler.post { onClosed() }
        }
    }

    private fun openPort(port: UsbSerialPort, connection: UsbDeviceConnection): Boolean = try {
        port.open(connection)
        true
    } catch (e: Exception) {
        false
    }

    private fun detectBaud(port: UsbSerialPort): Int? {
        val buf = ByteArray(512)
        for (baud in baudrates) {
            if (!running) return null
            merger.reset()
            val splitter = NmeaLineSplitter()
            try {
                port.setParameters(baud, 8, UsbSerialPort.STOPBITS_1, UsbSerialPort.PARITY_NONE)
            } catch (e: Exception) {
                continue
            }
            val deadline = SystemClock.elapsedRealtime() + detectWindowMs
            var accepted = 0
            while (running && SystemClock.elapsedRealtime() < deadline && accepted < MIN_VALID_LINES) {
                accepted += readAndFeed(port, buf, splitter)
            }
            if (accepted >= MIN_VALID_LINES) return baud
        }
        return null
    }

    private fun readLoop(port: UsbSerialPort) {
        val buf = ByteArray(1024)
        val splitter = NmeaLineSplitter()
        var lastPublish = 0L
        publish("GNSS 已连接（${activeBaud} baud）· 等待定位…")
        while (running) {
            readAndFeed(port, buf, splitter)
            val now = SystemClock.elapsedRealtime()
            if (now - lastPublish >= PUBLISH_INTERVAL_MS) {
                lastPublish = now
                val snap = merger.snapshot()
                val text = if (snap.hasFix) {
                    "GNSS 已连接（${activeBaud} baud）· 定位有效"
                } else {
                    "GNSS 已连接（${activeBaud} baud）· 等待有效定位…"
                }
                publish(text, snap)
            }
        }
    }

    /** 读一块并喂行解析；返回本次通过的合法语句数。非超时类异常视为断线向上抛。 */
    private fun readAndFeed(port: UsbSerialPort, buf: ByteArray, splitter: NmeaLineSplitter): Int {
        val n = try {
            port.read(buf, READ_TIMEOUT_MS)
        } catch (e: Exception) {
            if (!running) return 0
            val msg = (e.message ?: "").lowercase(Locale.US)
            if (msg.contains("timeout") || msg.contains("timed out")) return 0
            throw e
        }
        if (n <= 0) return 0
        var accepted = 0
        for (line in splitter.feed(buf, n)) {
            if (merger.feed(line)) accepted += 1
        }
        return accepted
    }

    private fun publish(text: String, snapshot: GnssFixSnapshot? = null) {
        val snap = snapshot ?: merger.snapshot()
        mainHandler.post { onUpdate(snap, text) }
    }

    companion object {
        val DEFAULT_BAUDRATES: List<Int> = listOf(9600, 38400, 115200, 57600, 4800)
        const val DETECT_WINDOW_MS = 1500L
        const val MIN_VALID_LINES = 3
        const val READ_TIMEOUT_MS = 250
        const val PUBLISH_INTERVAL_MS = 500L
    }
}
