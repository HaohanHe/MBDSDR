package mbdsdr.app

/** Pure USB event mapping, separated from Android for deterministic JVM tests. */
internal fun usbOpenFailureMap(
    requestGeneration: Long,
    deviceId: Int,
    baud: Int,
    kind: UsbSerialFailureKind,
    reason: String,
): Map<String, Any> = mapOf(
    "requestGeneration" to requestGeneration,
    "generation" to requestGeneration,
    "sessionId" to 0L,
    "deviceId" to deviceId,
    "baud" to baud,
    "kind" to when (kind) {
        UsbSerialFailureKind.READ_FAILED -> "read_failed"
        UsbSerialFailureKind.DETACHED -> "detached"
        UsbSerialFailureKind.PERMISSION_DENIED -> "permission_denied"
        UsbSerialFailureKind.OPEN_FAILED -> "open_failed"
    },
    "reason" to reason,
)
