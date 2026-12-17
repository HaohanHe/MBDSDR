package mbdsdr.app

import android.app.Activity
import android.nfc.NdefMessage
import android.nfc.NdefRecord
import android.nfc.NfcAdapter
import android.nfc.Tag
import android.nfc.tech.Ndef
import android.nfc.tech.NdefFormatable
import android.os.Handler
import android.os.Looper
import io.flutter.plugin.common.MethodChannel

/**
 * NFC 碰一碰桥（mbdsdr/nfc）：读/写 NDEF 标签里的 MBDSDR 网关 URI。
 *
 * 安全边界：只读写网关地址（mbdsdr://gateway?host=..&port=.. 或 mbdsdr://discover），
 * 配对码/token 不写入标签、不从标签读取；native 只负责把标签原文交给 Dart 解析，
 * 解析与校验（parseNfcGatewayUri）在 Dart 侧做纯函数单测。
 *
 * 未在真机贴卡验证前：UI 只把它当作「读取/写入」入口，失败/超时如实提示。
 */
class NfcGatewayBridge(private val activity: Activity) : NfcAdapter.ReaderCallback {
    private val main = Handler(Looper.getMainLooper())
    private var pending: MethodChannel.Result? = null
    private var pendingWriteUri: String? = null
    private var timeout: Runnable? = null

    private fun adapter(): NfcAdapter? = try {
        NfcAdapter.getDefaultAdapter(activity)
    } catch (_: Throwable) {
        null
    }

    fun isAvailable(): Boolean {
        val a = adapter() ?: return false
        return try {
            a.isEnabled
        } catch (_: Throwable) {
            false
        }
    }

    fun startRead(timeoutMs: Long, result: MethodChannel.Result) {
        val a = adapter()
        if (a == null) {
            result.success(mapOf("status" to "unavailable"))
            return
        }
        if (!a.isEnabled) {
            result.success(mapOf("status" to "disabled"))
            return
        }
        pendingWriteUri = null
        if (!beginSession(a, timeoutMs, result)) return
    }

    fun startWrite(uri: String, timeoutMs: Long, result: MethodChannel.Result) {
        val a = adapter()
        if (a == null) {
            result.success(mapOf("status" to "unavailable"))
            return
        }
        if (!a.isEnabled) {
            result.success(mapOf("status" to "disabled"))
            return
        }
        if (uri.isBlank()) {
            result.error("invalid_uri", "URI must not be blank", null)
            return
        }
        pendingWriteUri = uri
        if (!beginSession(a, timeoutMs, result)) return
    }

    fun cancel(result: MethodChannel.Result) {
        finish(mapOf("status" to "cancelled"))
        result.success(mapOf("status" to "cancelled"))
    }

    /** 页面离开前台/销毁时清掉挂起请求，避免旧 Result 永远不回。 */
    fun pause() {
        if (pending != null) finish(mapOf("status" to "cancelled"))
    }

    fun dispose() {
        pendingWriteUri = null
        if (pending != null) finish(mapOf("status" to "cancelled"))
    }

    private fun beginSession(a: NfcAdapter, timeoutMs: Long, result: MethodChannel.Result): Boolean {
        // 若已有挂起的请求，先以取消结束，避免 Result 泄漏。
        if (pending != null) finish(mapOf("status" to "cancelled"))
        pending = result
        val flags = NfcAdapter.FLAG_READER_NFC_A or
            NfcAdapter.FLAG_READER_NFC_B or
            NfcAdapter.FLAG_READER_NFC_F or
            NfcAdapter.FLAG_READER_NFC_V
        try {
            a.enableReaderMode(activity, this, flags, null)
        } catch (t: Throwable) {
            pending = null
            pendingWriteUri = null
            result.error("nfc_error", t.message ?: "enableReaderMode failed", null)
            return false
        }
        val t = Runnable { finish(mapOf("status" to "timeout")) }
        timeout?.let { main.removeCallbacks(it) }
        timeout = t
        main.postDelayed(t, timeoutMs.coerceIn(1_000L, 120_000L))
        return true
    }

    private fun finish(payload: Map<String, Any?>?) {
        val a = adapter()
        try {
            a?.disableReaderMode(activity)
        } catch (_: Throwable) {
        }
        timeout?.let { main.removeCallbacks(it) }
        timeout = null
        pendingWriteUri = null
        val r = pending ?: return
        pending = null
        main.post { r.success(payload) }
    }

    override fun onTagDiscovered(tag: Tag) {
        val uriToWrite = pendingWriteUri
        if (uriToWrite != null) {
            val ok = writeUriToTag(tag, uriToWrite)
            finish(
                if (ok) mapOf("status" to "written", "uri" to uriToWrite)
                else mapOf("status" to "write_failed")
            )
            return
        }
        val text = readTagText(tag)
        finish(
            if (text != null) mapOf("status" to "read", "text" to text)
            else mapOf("status" to "empty")
        )
    }

    private fun readTagText(tag: Tag): String? {
        val ndef = Ndef.get(tag) ?: return null
        try {
            ndef.connect()
            val msg = ndef.ndefMessage ?: return null
            for (rec in msg.records) {
                val uri = decodeUri(rec)
                if (uri != null && uri.isNotEmpty()) return uri
                val text = decodeText(rec)
                if (text != null && text.isNotEmpty()) return text
            }
            // 其它记录（如 MIME JSON）：尝试按 UTF-8 原文交给 Dart 解析。
            for (rec in msg.records) {
                if (rec.payload != null && rec.payload.isNotEmpty()) {
                    val raw = String(rec.payload, Charsets.UTF_8).trim()
                    if (raw.startsWith("mbdsdr://") || raw.startsWith("{")) return raw
                }
            }
            return null
        } catch (_: Throwable) {
            return null
        } finally {
            try {
                ndef.close()
            } catch (_: Throwable) {
            }
        }
    }

    private fun decodeUri(rec: NdefRecord): String? {
        if (rec.tnf != NdefRecord.TNF_WELL_KNOWN) return null
        if (!rec.type.contentEquals(NdefRecord.RTD_URI)) return null
        val payload = rec.payload ?: return null
        if (payload.isEmpty()) return null
        val prefix = URI_PREFIXES.getOrElse(payload[0].toInt() and 0xFF) { "" }
        return prefix + String(payload, 1, payload.size - 1, Charsets.UTF_8)
    }

    private fun decodeText(rec: NdefRecord): String? {
        if (rec.tnf != NdefRecord.TNF_WELL_KNOWN) return null
        if (!rec.type.contentEquals(NdefRecord.RTD_TEXT)) return null
        val payload = rec.payload ?: return null
        if (payload.isEmpty()) return null
        val status = payload[0].toInt() and 0xFF
        val langLen = status and 0x3F
        if (1 + langLen > payload.size) return null
        val encoding = if ((status and 0x80) != 0) Charsets.UTF_16 else Charsets.UTF_8
        return String(payload, 1 + langLen, payload.size - 1 - langLen, encoding)
    }

    private fun writeUriToTag(tag: Tag, uri: String): Boolean {
        val message = NdefMessage(arrayOf(NdefRecord.createUri(uri)))
        try {
            val ndef = Ndef.get(tag)
            if (ndef != null) {
                ndef.connect()
                try {
                    if (!ndef.isWritable) return false
                    if (message.toByteArray().size > ndef.maxSize) return false
                    ndef.writeNdefMessage(message)
                    return true
                } finally {
                    try {
                        ndef.close()
                    } catch (_: Throwable) {
                    }
                }
            }
            val formatable = NdefFormatable.get(tag) ?: return false
            formatable.connect()
            try {
                formatable.format(message)
                return true
            } finally {
                try {
                    formatable.close()
                } catch (_: Throwable) {
                }
            }
        } catch (_: Throwable) {
            return false
        }
    }

    companion object {
        // NFC Forum URI 前缀码表（RTD_URI 第 0 字节）。
        private val URI_PREFIXES = arrayOf(
            "", "http://www.", "https://www.", "http://", "https://", "tel:",
            "mailto:", "ftp://anonymous:anonymous@", "ftp://ftp.", "ftps://",
            "sftp://", "smb://", "nfs://", "ftp://", "dav://", "news:",
            "telnet://", "imap:", "rtsp://", "urn:", "pop:", "sip:", "sips:",
            "tftp:", "btspp://", "btl2cap://", "btgoep://", "tcpobex://",
            "irdaobex://", "file://", "urn:epc:id:", "urn:epc:tag:",
            "urn:epc:pat:", "urn:epc:raw:", "urn:epc:", "urn:nfc:"
        )
    }
}
