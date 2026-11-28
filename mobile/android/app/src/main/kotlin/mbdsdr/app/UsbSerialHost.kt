package mbdsdr.app

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbEndpoint
import android.hardware.usb.UsbInterface
import android.hardware.usb.UsbManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import io.flutter.plugin.common.MethodChannel
import kotlin.concurrent.thread

/** Android USB host lifecycle. Every worker owns an immutable session resource bundle. */
internal class UsbSerialHost(
    private val act: MainActivity,
    private val channel: MethodChannel,
) {
    private data class PermissionRequest(
        val token: Long,
        val requestGeneration: Long,
        val deviceId: Int,
        val baud: Int,
    )

    private data class BulkInEndpoint(
        val usbInterface: UsbInterface,
        val endpoint: UsbEndpoint,
    )

    private val registry = UsbSessionRegistry<UsbDeviceConnection>()
    // Connections that failed before registry admission also remain owned until
    // a later close/dispose confirms their physical release.
    private val unpublishedCloseLock = Any()
    private val unpublishedCloseRetry = mutableListOf<UsbDeviceConnection>()
    private val handler = Handler(Looper.getMainLooper())
    private var pending: PermissionRequest? = null
    private var nextPermissionToken = 0L

    private val usbManager: UsbManager?
        get() = act.getSystemService(Context.USB_SERVICE) as? UsbManager

    private val permissionReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (!registry.isEnabled || intent.action != MainActivity.ACTION_USB_PERMISSION) return
            val token = intent.getLongExtra(EXTRA_PERMISSION_TOKEN, -1L)
            val request = pending
            if (request == null || request.token != token) return
            pending = null
            val manager = usbManager ?: return
            val device = manager.deviceList.values.firstOrNull { it.deviceId == request.deviceId }
            if (device == null) {
                emitOpenFailure(request, UsbSerialFailureKind.OPEN_FAILED, "USB device disappeared before permission completed")
                return
            }
            if (!intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false)) {
                emitOpenFailure(request, UsbSerialFailureKind.PERMISSION_DENIED, "USB serial permission denied")
                return
            }
            // Permission completion retries the original deviceId/baud; Dart never has to call open again.
            val bulkIn = bulkInEndpoint(device)
            if (bulkIn == null) {
                emitOpenFailure(request, UsbSerialFailureKind.OPEN_FAILED, "USB bulk IN endpoint disappeared")
            } else {
                thread(start = true, isDaemon = true, name = "mbdsdr-usb-permission-${request.requestGeneration}") {
                    start(device, bulkIn.endpoint, bulkIn.usbInterface, bulkIn.usbInterface.id, request.baud, request.requestGeneration)
                }
            }
        }
    }

    private val detachReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (!registry.isEnabled) return
            when (intent.action) {
                UsbManager.ACTION_USB_DEVICE_DETACHED -> {
                    val device = intent.getParcelableExtra(UsbManager.EXTRA_DEVICE, UsbDevice::class.java)
                    val id = device?.deviceId ?: return
                    val pendingRequest = pending
                    if (pendingRequest?.deviceId == id) {
                        pending = null
                        emitOpenFailure(pendingRequest, UsbSerialFailureKind.DETACHED, "USB device detached while waiting for permission")
                    }
                    val session = registry.current()
                    val generation = session?.generation ?: 0L
                    if (session != null && session.deviceId == id) {
                        registry.fail(session, UsbSerialFailureKind.DETACHED, "USB device detached", { it.close() }) { failure ->
                            emit("onFailed", failureMap(failure, session.requestGeneration))
                        }
                    }
                    post("onDetached", mapOf(
                        "requestGeneration" to (session?.requestGeneration ?: registry.requestGeneration),
                        "generation" to generation,
                        "deviceId" to id,
                    ))
                }
                UsbManager.ACTION_USB_DEVICE_ATTACHED -> post("onAttached", emptyMap<String, Any>())
            }
        }
    }

    init {
        val permissionFlags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            Context.RECEIVER_NOT_EXPORTED
        } else 0
        val systemFlags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            Context.RECEIVER_EXPORTED
        } else 0
        act.registerReceiver(permissionReceiver, IntentFilter(MainActivity.ACTION_USB_PERMISSION), permissionFlags)
        act.registerReceiver(detachReceiver, IntentFilter().apply {
            addAction(UsbManager.ACTION_USB_DEVICE_DETACHED)
            addAction(UsbManager.ACTION_USB_DEVICE_ATTACHED)
        }, systemFlags)
    }

    fun listDevices(): List<Map<String, Any>> {
        val manager = usbManager ?: return emptyList()
        return manager.deviceList.values.map { device ->
            mapOf(
                "deviceId" to device.deviceId,
                "productName" to (device.productName ?: ""),
                "manufacturerName" to (device.manufacturerName ?: ""),
                "vidPid" to String.format("%04X:%04X", device.vendorId, device.productId),
                "hasBulkIn" to (bulkInEndpoint(device) != null),
                "serialCandidate" to UsbSerialConfigurator.isSerialCandidate(
                    device.vendorId,
                    device.productId,
                    cdcCommunicationInterface(device) != null,
                ),
            )
        }
    }

    fun open(
        deviceId: Int,
        baud: Int,
        requestGeneration: Long,
        callback: (Map<String, Any>) -> Unit,
    ) {
        fun reply(response: Map<String, Any>) {
            handler.post { callback(response) }
        }
        if (!registry.beginRequest(requestGeneration)) {
            reply(mapOf("status" to "stopped", "requestGeneration" to requestGeneration))
            return
        }
        fun fail(kind: UsbSerialFailureKind, reason: String) {
            val request = PermissionRequest(requestGeneration, requestGeneration, deviceId, baud)
            emitOpenFailure(request, kind, reason)
            reply(mapOf("status" to "failed", "reason" to reason, "requestGeneration" to requestGeneration))
        }
        if (baud <= 0) {
            fail(UsbSerialFailureKind.OPEN_FAILED, "Baud must be positive")
            return
        }
        val manager = usbManager
        if (manager == null) {
            fail(UsbSerialFailureKind.OPEN_FAILED, "Device has no USB host service")
            return
        }
        val device = manager.deviceList.values.firstOrNull { it.deviceId == deviceId }
        if (device == null) {
            fail(UsbSerialFailureKind.OPEN_FAILED, "USB device not found")
            return
        }
        val bulkIn = bulkInEndpoint(device)
        if (bulkIn == null) {
            fail(UsbSerialFailureKind.OPEN_FAILED, "USB device has no bulk IN endpoint")
            return
        }
        if (!manager.hasPermission(device)) {
            pending?.let {
                if (it.deviceId == deviceId && it.baud == baud) {
                    // Keep the permission token but bind its callback to the newest request.
                    pending = it.copy(requestGeneration = requestGeneration)
                    reply(mapOf("status" to "permission_pending", "requestGeneration" to requestGeneration))
                    return
                }
            }
            val token = ++nextPermissionToken
            pending = PermissionRequest(token, requestGeneration, deviceId, baud)
            val intent = Intent(MainActivity.ACTION_USB_PERMISSION)
                .putExtra(EXTRA_PERMISSION_TOKEN, token)
                .setPackage(act.packageName)
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                PendingIntent.FLAG_MUTABLE
            } else 0
            val permissionCallback = PendingIntent.getBroadcast(act, token.toInt(), intent, flags)
            manager.requestPermission(device, permissionCallback)
            reply(mapOf("status" to "permission_pending", "requestGeneration" to requestGeneration))
            return
        }
        thread(start = true, isDaemon = true, name = "mbdsdr-usb-open-$requestGeneration") {
            val response = start(device, bulkIn.endpoint, bulkIn.usbInterface, bulkIn.usbInterface.id, baud, requestGeneration)
            reply(response)
        }
    }

    private fun start(
        device: UsbDevice,
        endpoint: UsbEndpoint,
        usbInterface: UsbInterface,
        interfaceNumber: Int,
        baud: Int,
        requestGeneration: Long,
    ): Map<String, Any> {
        val attempt = registry.beginOpen(requestGeneration)
            ?: return mapOf("status" to "stopped", "requestGeneration" to requestGeneration)
        return try {
            startWithOpenAttempt(
                device, endpoint, usbInterface, interfaceNumber, baud, requestGeneration,
            )
        } finally {
            registry.finishOpen(attempt)
        }
    }

    private fun startWithOpenAttempt(
        device: UsbDevice,
        endpoint: UsbEndpoint,
        usbInterface: UsbInterface,
        interfaceNumber: Int,
        baud: Int,
        requestGeneration: Long,
    ): Map<String, Any> {
        val manager = usbManager ?: return mapOf("status" to "failed", "requestGeneration" to requestGeneration)
        val connection = try {
            manager.openDevice(device)
        } catch (t: Throwable) {
            emitOpenFailure(PermissionRequest(requestGeneration, requestGeneration, device.deviceId, baud), UsbSerialFailureKind.OPEN_FAILED, "openDevice threw ${t.javaClass.simpleName}: ${t.message}")
            return mapOf("status" to "failed", "requestGeneration" to requestGeneration)
        } ?: run {
            emitOpenFailure(PermissionRequest(requestGeneration, requestGeneration, device.deviceId, baud), UsbSerialFailureKind.OPEN_FAILED, "openDevice returned null")
            return mapOf("status" to "failed", "requestGeneration" to requestGeneration)
        }

        if (!connection.claimInterface(usbInterface, true)) {
            val closeFailure = closeUnpublishedConnection(connection)
            val reason = buildString {
                append("Unable to claim USB interface ${usbInterface.id}")
                if (closeFailure != null) {
                    append("; cleanup close threw ${closeFailure.javaClass.simpleName}: ")
                    append(closeFailure.message ?: "no message")
                }
            }
            emitOpenFailure(PermissionRequest(requestGeneration, requestGeneration, device.deviceId, baud), UsbSerialFailureKind.OPEN_FAILED, reason)
            return mapOf("status" to "failed", "reason" to reason, "requestGeneration" to requestGeneration)
        }

        val knownChip = UsbSerialConfigurator.identify(device.vendorId, device.productId)
        val cdcInterface = if (knownChip == null) cdcCommunicationInterface(device) else null
        val chip = knownChip ?: cdcInterface?.let { UsbSerialChip.CDC_ACM }
        val baudConfigured: Boolean
        val limitation: String?
        try {
            if (chip == null) {
                baudConfigured = false
                limitation = "未识别的 USB 串口芯片，仅透传模块当前速率"
            } else {
                val version = if (chip == UsbSerialChip.CH340) readCh340Version(connection) else 0
                val pl2303Type = if (chip == UsbSerialChip.PL2303) detectPl2303Type(connection) else null
                val configurationInterface = if (chip == UsbSerialChip.CDC_ACM) {
                    cdcInterface!!.id
                } else {
                    interfaceNumber
                }
                val plan = UsbSerialConfigurator.configure(
                    chip,
                    baud,
                    configurationInterface,
                    version,
                    pl2303Type,
                )
                for (transfer in plan) {
                    executeTransfer(connection, transfer)
                }
                baudConfigured = true
                limitation = null
            }
        } catch (t: Throwable) {
            val closeFailure = closeUnpublishedConnection(connection)
            val reason = buildString {
                append("USB 串口初始化失败: ${t.javaClass.simpleName}: ${t.message ?: "no message"}")
                if (closeFailure != null) {
                    append("; cleanup close threw ${closeFailure.javaClass.simpleName}: ")
                    append(closeFailure.message ?: "no message")
                }
            }
            emitOpenFailure(PermissionRequest(requestGeneration, requestGeneration, device.deviceId, baud), UsbSerialFailureKind.OPEN_FAILED, reason)
            return mapOf("status" to "failed", "reason" to reason, "requestGeneration" to requestGeneration)
        }

        val session = try {
            when (val admission = registry.openIfAdmitted(
                deviceId = device.deviceId,
                baud = baud,
                connection = connection,
                endpoint = endpoint,
                requestGeneration = requestGeneration,
                startThread = { owned ->
                    thread(start = true, isDaemon = true, name = "mbdsdr-usb-${owned.sessionId}") {
                        UsbSerialReadPump.run(
                            session = owned,
                            isCurrent = { registry.isCurrent(owned) },
                            read = { conn, ep, buffer -> conn.bulkTransfer(ep as UsbEndpoint, buffer, buffer.size, 200) },
                            emitData = { bytes ->
                                if (registry.isCurrent(owned)) {
                                    handler.post {
                                        if (registry.isEnabled && registry.isCurrent(owned)) {
                                            channel.invokeMethod("onData", mapOf(
                                                "requestGeneration" to requestGeneration,
                                                "generation" to owned.generation,
                                                "sessionId" to owned.sessionId,
                                                "deviceId" to owned.deviceId,
                                                "baud" to owned.baud,
                                                "bytes" to bytes,
                                            ))
                                        }
                                    }
                                }
                            },
                            emitFailure = { failure ->
                                registry.fail(owned, failure.kind, failure.reason, { it.close() }) { terminal ->
                                    emit("onFailed", failureMap(terminal, requestGeneration))
                                }
                            },
                        )
                    }
                },
                closeConnection = { it.close() },
            )) {
                is UsbSerialAdmission.Accepted -> admission.session
                is UsbSerialAdmission.Rejected -> {
                    val closeFailure = admission.closeFailure
                    if (closeFailure != null) {
                        val reason = "Late USB open was rejected, but close threw ${closeFailure.javaClass.simpleName}: ${closeFailure.message ?: "no message"}"
                        emitOpenFailure(PermissionRequest(requestGeneration, requestGeneration, device.deviceId, baud), UsbSerialFailureKind.OPEN_FAILED, reason)
                        return mapOf("status" to "failed", "reason" to reason, "requestGeneration" to requestGeneration)
                    }
                    return mapOf("status" to "stopped", "requestGeneration" to requestGeneration)
                }
            }
        } catch (t: Throwable) {
            val closeFailure = if (registry.tookCleanupOwnership(connection)) {
                null
            } else {
                closeUnpublishedConnection(connection)
            }
            val detail = if (closeFailure == null) "" else "; cleanup close also threw ${closeFailure.javaClass.simpleName}: ${closeFailure.message ?: "no message"}"
            if (closeFailure != null) t.addSuppressed(closeFailure)
            val reason = "Unable to publish USB session: ${t.javaClass.simpleName}: ${t.message ?: "no message"}$detail"
            emitOpenFailure(PermissionRequest(requestGeneration, requestGeneration, device.deviceId, baud), UsbSerialFailureKind.OPEN_FAILED, reason)
            return mapOf("status" to "failed", "reason" to reason, "requestGeneration" to requestGeneration)
        }
        if (!registry.isCurrent(session)) {
            return mapOf("status" to "failed", "reason" to "USB session ended while opening", "requestGeneration" to requestGeneration)
        }
        val opened = sessionMap(session, requestGeneration, baudConfigured, limitation)
        emit("onOpened", opened)
        return opened.toMutableMap().apply {
            this["status"] = "opened"
            this["requestGeneration"] = requestGeneration
        }
    }

    private fun readCh340Version(connection: UsbDeviceConnection): Int {
        val buffer = ByteArray(2)
        val transferred = connection.controlTransfer(0xC0, 0x5F, 0, 0, buffer, buffer.size, 1000)
        if (transferred != buffer.size) throw java.io.IOException("CH340 version read returned $transferred")
        return buffer[0].toInt() and 0xFF
    }

    private fun detectPl2303Type(connection: UsbDeviceConnection): Pl2303Type {
        val descriptor = UsbSerialConfigurator.parsePl2303Descriptor(connection.rawDescriptors)
            ?: throw java.io.IOException("Invalid PL2303 device descriptor")
        val needsStatusProbe = descriptor.bcdUsb == 0x200 &&
            descriptor.bcdDevice in setOf(0x0300, 0x0500)
        val supportsHxStatus = if (needsStatusProbe) {
            val buffer = ByteArray(1)
            connection.controlTransfer(0xC0, 0x01, 0x8080, 0, buffer, buffer.size, 1000) == 1
        } else {
            false
        }
        return UsbSerialConfigurator.detectPl2303Type(descriptor, supportsHxStatus)
            ?: throw java.io.IOException("Unsupported PL2303 type")
    }

    private fun executeTransfer(connection: UsbDeviceConnection, transfer: UsbControlTransfer) {
        val expected = transfer.expectedLength
        val buffer = if (transfer.requestType and 0x80 != 0) {
            ByteArray(expected)
        } else {
            transfer.data?.toByteArray() ?: ByteArray(0)
        }
        if (buffer.size != expected) {
            throw java.io.IOException("control payload size ${buffer.size} does not match $expected")
        }
        val transferred = connection.controlTransfer(
            transfer.requestType,
            transfer.request,
            transfer.value,
            transfer.index,
            buffer,
            expected,
            transfer.timeoutMs,
        )
        if (transferred != expected) {
            throw java.io.IOException(
                "control 0x${transfer.request.toString(16)} returned $transferred, expected $expected"
            )
        }
    }

    fun close(requestGeneration: Long) {
        if (pending?.requestGeneration == requestGeneration) pending = null
        // MethodChannel receives this IOException as an error reply instead of false success.
        var failure: Throwable? = null
        try {
            registry.close { it.close() }
        } catch (t: Throwable) {
            failure = t
        }
        try {
            retryUnpublishedCloses()
        } catch (t: Throwable) {
            if (failure == null) failure = t else failure.addSuppressed(t)
        }
        failure?.let { throw it }
    }

    fun dispose() {
        pending = null
        try {
            registry.dispose { it.close() }
        } catch (t: Throwable) {
            // onDestroy has no MethodChannel result to fail; keep the teardown and report in logcat.
            Log.e("UsbSerialHost", "USB session close failed during dispose", t)
        }
        try {
            retryUnpublishedCloses()
        } catch (t: Throwable) {
            Log.e("UsbSerialHost", "Unpublished USB connection close failed during dispose", t)
        }
        try { act.unregisterReceiver(permissionReceiver) } catch (_: Throwable) { }
        try { act.unregisterReceiver(detachReceiver) } catch (_: Throwable) { }
    }

    private fun closeUnpublishedConnection(connection: UsbDeviceConnection): Throwable? = try {
        connection.close()
        synchronized(unpublishedCloseLock) { unpublishedCloseRetry.remove(connection) }
        null
    } catch (t: Throwable) {
        synchronized(unpublishedCloseLock) {
            if (!unpublishedCloseRetry.contains(connection)) unpublishedCloseRetry.add(connection)
        }
        t
    }

    private fun retryUnpublishedCloses() {
        val connections = synchronized(unpublishedCloseLock) { unpublishedCloseRetry.toList() }
        var failure: Throwable? = null
        for (connection in connections) {
            val error = closeUnpublishedConnection(connection)
            if (error != null) {
                if (failure == null) failure = error else failure.addSuppressed(error)
            }
        }
        failure?.let { throw it }
    }

    private fun emitOpenFailure(request: PermissionRequest, kind: UsbSerialFailureKind, reason: String) {
        emit("onFailed", usbOpenFailureMap(request.requestGeneration, request.deviceId, request.baud, kind, reason))
    }

    private fun failureMap(failure: UsbSerialFailure, requestGeneration: Long): Map<String, Any> = mapOf(
        "requestGeneration" to requestGeneration,
        "generation" to failure.generation,
        "sessionId" to failure.sessionId,
        "deviceId" to failure.deviceId,
        "baud" to failure.baud,
        "kind" to when (failure.kind) {
            UsbSerialFailureKind.READ_FAILED -> "read_failed"
            UsbSerialFailureKind.DETACHED -> "detached"
            UsbSerialFailureKind.PERMISSION_DENIED -> "permission_denied"
            UsbSerialFailureKind.OPEN_FAILED -> "open_failed"
        },
        "reason" to failure.reason,
    )

    private fun sessionMap(
        session: UsbSerialSession<UsbDeviceConnection>,
        requestGeneration: Long,
        baudConfigured: Boolean,
        limitation: String?,
    ): Map<String, Any> = buildMap {
        put("requestGeneration", requestGeneration)
        put("generation", session.generation)
        put("sessionId", session.sessionId)
        put("deviceId", session.deviceId)
        put("baud", session.baud)
        put("baudConfigured", baudConfigured)
        if (limitation != null) put("limitation", limitation)
    }

    private fun emit(method: String, arguments: Map<String, Any>) {
        if (!registry.isEnabled) return
        handler.post { if (registry.isEnabled) channel.invokeMethod(method, arguments) }
    }

    private fun post(method: String, arguments: Map<String, Any>) {
        if (registry.isEnabled) handler.post { if (registry.isEnabled) channel.invokeMethod(method, arguments) }
    }

    private fun cdcCommunicationInterface(device: UsbDevice): UsbInterface? {
        for (index in 0 until device.interfaceCount) {
            val item = device.getInterface(index)
            if (item.interfaceClass == 0x02 && item.interfaceSubclass == 0x02) {
                return item
            }
        }
        return null
    }

    private fun bulkInEndpoint(device: UsbDevice): BulkInEndpoint? {
        for (index in 0 until device.interfaceCount) {
            val item = device.getInterface(index)
            for (endpointIndex in 0 until item.endpointCount) {
                val endpoint = item.getEndpoint(endpointIndex)
                if (endpoint.direction == UsbConstants.USB_DIR_IN &&
                    endpoint.type == UsbConstants.USB_ENDPOINT_XFER_BULK) {
                    return BulkInEndpoint(item, endpoint)
                }
            }
        }
        return null
    }

    companion object {
        const val EXTRA_PERMISSION_TOKEN = "mbdsdr.usb.permission_token"
    }
}
