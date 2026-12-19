package mbdsdr.app

import android.content.Intent
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodChannel
import kotlin.concurrent.thread

// ============================================================================
// [云已编译·真机待验] 本文件 Kotlin 由 B3 契约（docs/learn/phase4/audits/B3-mobile-native.md）
// 生成。云 VM 已用 Android SDK 36 真编译出 debug APK（见 docs/learn/phase6/P1-release-build.md），
// 但无真机、未链接设备、未真机运行。待真机验证：
//   ① 实时收听：start/write → AudioTrack 出声；
//   ② 文件回放：startFile → 从 .wav PCM 块入队、onComplete/onPosition 回调、进度准确；
//   ③ USB GNSS：枚举 → 申请权限 → open → onData 吐出 NMEA 字节。
// 未在真机验证前，UI 不得宣称"实时收听/文件回放/USB-GNSS 已可用"。
// ============================================================================

class MainActivity : FlutterActivity() {

    private val AUDIO_CHANNEL = "mbdsdr/audio"
    private val AUDIO_STREAM_CHANNEL = "mbdsdr/audio_stream"
    private val USB_SERIAL_CHANNEL = "mbdsdr/usb_serial"
    private val CAMERA_CHANNEL = "mbdsdr/camera"
    private val NFC_CHANNEL = "mbdsdr/nfc"
    private val LIGHT_CHANNEL = "mbdsdr/light"
    companion object {
        const val ACTION_USB_PERMISSION = "mbdsdr.app.USB_PERMISSION"
    }

    private lateinit var audioChannel: MethodChannel
    private lateinit var audioStreamChannel: MethodChannel
    private lateinit var usbChannel: MethodChannel
    private lateinit var audioEngine: AudioEngine
    private var usb: UsbSerialHost? = null
    private lateinit var cameraCapture: CameraCapture
    private lateinit var nfcBridge: NfcGatewayBridge
    private lateinit var lightBridge: LightSensorBridge

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)

        audioStreamChannel = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, AUDIO_STREAM_CHANNEL)
        val mainHandler = Handler(Looper.getMainLooper())
        audioEngine = AudioEngine { reason, streamGeneration ->
            // AudioTrack.write runs on its writer thread; MethodChannel calls stay on platform main.
            mainHandler.post {
                audioStreamChannel.invokeMethod(
                    "onStreamFailed",
                    mapOf("reason" to reason, "streamGeneration" to streamGeneration)
                )
            }
        }

        // ---- mbdsdr/audio：实时流式出声 + 文件回放 ----
        audioChannel = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, AUDIO_CHANNEL)
        audioChannel.setMethodCallHandler { call, result ->
            when (call.method) {
                // 实时流契约（见 platform_pcm_sink.dart）：48k/mono/16bit 小端。
                "start" -> {
                    val sr = call.argument<Int>("sampleRate") ?: 48000
                    val ch = call.argument<Int>("channels") ?: 1
                    val streamGeneration = call.argument<Int>("streamGeneration") ?: 0
                    audioEngine.startStream(sr, ch, streamGeneration)
                    result.success(null)
                }
                "write" -> {
                    val pcm = call.argument<ByteArray>("pcm")
                    if (pcm == null || pcm.isEmpty()) {
                        result.error("invalid_pcm", "PCM frame must not be null or empty", null)
                    } else if (audioEngine.writeStream(pcm)) {
                        result.success(null)
                    } else {
                        result.error(
                            "stream_not_running",
                            "Live audio stream has stopped; call start again",
                            null
                        )
                    }
                }
                "setVolume" -> {
                    val v = (call.argument<Double>("volume") ?: 1.0).toFloat()
                    audioEngine.setVolume(v)
                    result.success(null)
                }
                "setMuted" -> {
                    val m = call.argument<Boolean>("muted") ?: false
                    audioEngine.setMuted(m)
                    result.success(null)
                }
                "dispose" -> {
                    try {
                        audioEngine.stopStream()
                        result.success(null)
                    } catch (t: Throwable) {
                        result.error("dispose_failed", t.message, t.stackTraceToString())
                    }
                }
                // ---- 文件回放契约（见 audio/file_player.dart）----
                "startFile" -> {
                    val path = call.argument<String>("path")
                    val sr = call.argument<Int>("sampleRate") ?: 48000
                    val ch = call.argument<Int>("channels") ?: 1
                    val generation = call.argument<Number>("generation")?.toLong() ?: 0L
                    if (path != null) {
                        try {
                            audioEngine.startFile(path, sr, ch, generation, audioChannel)
                            result.success(null)
                        } catch (t: Throwable) {
                            result.error("start_failed", t.message, t.stackTraceToString())
                        }
                    } else {
                        result.error("invalid_path", "File playback path must not be null", null)
                    }
                }
                "pauseFile" -> { audioEngine.pauseFile(); result.success(null) }
                "resumeFile" -> { audioEngine.resumeFile(); result.success(null) }
                "stopFile" -> {
                    try {
                        audioEngine.stopFile()
                        result.success(null)
                    } catch (t: Throwable) {
                        result.error("stop_failed", t.message, t.stackTraceToString())
                    }
                }
                "filePosition" -> result.success(audioEngine.filePosition())
                else -> result.notImplemented()
            }
        }

        // ---- mbdsdr/usb_serial：USB host 读 NMEA ----
        usbChannel = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, USB_SERIAL_CHANNEL)
        usb = UsbSerialHost(this, usbChannel)
        usbChannel.setMethodCallHandler { call, result ->
            when (call.method) {
                "listDevices" -> result.success(usb!!.listDevices())
                "open" -> {
                    val id = call.argument<Int>("deviceId") ?: -1
                    val baud = call.argument<Int>("baud") ?: 9600
                    val requestGeneration = call.argument<Long>("requestGeneration") ?: 0L
                    usb!!.open(id, baud, requestGeneration) { response ->
                        result.success(response)
                    }
                }
                "close" -> {
                    val requestGeneration = call.argument<Long>("requestGeneration") ?: 0L
                    usb!!.close(requestGeneration)
                    result.success(null)
                }
                else -> result.notImplemented()
            }
        }

        // ---- mbdsdr/gnss_keepalive：USB GNSS 后台守护前台服务 ----
        val keepAliveChannel = MethodChannel(
            flutterEngine.dartExecutor.binaryMessenger, "mbdsdr/gnss_keepalive"
        )
        keepAliveChannel.setMethodCallHandler { call, result ->
            when (call.method) {
                "start" -> {
                    try {
                        GnssKeepAliveService.start(this)
                        result.success(true)
                    } catch (t: Throwable) {
                        result.error("keepalive_start_failed", t.message, null)
                    }
                }
                "stop" -> {
                    try {
                        GnssKeepAliveService.stop(this)
                        result.success(true)
                    } catch (t: Throwable) {
                        result.error("keepalive_stop_failed", t.message, null)
                    }
                }
                else -> result.notImplemented()
            }
        }

        // ---- mbdsdr/camera：系统相机拍照 → 缩放/重编码/摘要 ----
        cameraCapture = CameraCapture(this)
        val cameraChannel = MethodChannel(
            flutterEngine.dartExecutor.binaryMessenger, CAMERA_CHANNEL
        )
        cameraChannel.setMethodCallHandler { call, result ->
            when (call.method) {
                "capture" -> cameraCapture.capture(
                    call.argument<Int>("maxDimension") ?: 1600,
                    call.argument<Int>("jpegQuality") ?: 85,
                    result,
                )
                else -> result.notImplemented()
            }
        }

        // ---- mbdsdr/nfc：NFC 碰一碰读写网关地址（NDEF URI，不含配对码） ----
        nfcBridge = NfcGatewayBridge(this)
        val nfcChannel = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, NFC_CHANNEL)
        nfcChannel.setMethodCallHandler { call, result ->
            when (call.method) {
                "isAvailable" -> result.success(nfcBridge.isAvailable())
                "startRead" -> nfcBridge.startRead(
                    call.argument<Number>("timeoutMs")?.toLong() ?: 30_000L,
                    result,
                )
                "startWrite" -> nfcBridge.startWrite(
                    call.argument<String>("uri") ?: "",
                    call.argument<Number>("timeoutMs")?.toLong() ?: 30_000L,
                    result,
                )
                "cancel" -> nfcBridge.cancel(result)
                else -> result.notImplemented()
            }
        }

        // ---- mbdsdr/light：环境光 lux 流（星图夜间模式自适应） ----
        lightBridge = LightSensorBridge(this)
        EventChannel(
            flutterEngine.dartExecutor.binaryMessenger, LIGHT_CHANNEL
        ).setStreamHandler(lightBridge)
    }

    override fun onPause() {
        if (::nfcBridge.isInitialized) nfcBridge.pause()
        super.onPause()
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (::cameraCapture.isInitialized &&
            cameraCapture.onActivityResult(requestCode, resultCode)
        ) {
            return
        }
        super.onActivityResult(requestCode, resultCode, data)
    }

    override fun onDestroy() {
        if (::nfcBridge.isInitialized) nfcBridge.dispose()
        if (::lightBridge.isInitialized) lightBridge.dispose()
        if (::audioEngine.isInitialized) {
            try {
                audioEngine.dispose()
            } catch (t: Throwable) {
                Log.e("MainActivity", "Audio cleanup failed during Activity destroy", t)
            }
        }
        if (::audioChannel.isInitialized) audioChannel.setMethodCallHandler(null)
        if (::audioStreamChannel.isInitialized) audioStreamChannel.setMethodCallHandler(null)
        if (::usbChannel.isInitialized) usbChannel.setMethodCallHandler(null)
        try {
            usb?.dispose()
        } catch (t: Throwable) {
            Log.e("MainActivity", "USB cleanup failed during Activity destroy", t)
        }
        usb = null
        super.onDestroy()
    }
}

// ============================================================================
// AudioEngine：实时流 AudioTrack + 文件回放（第二个 AudioTrack MODE_STREAM 读 WAV）。
// [Android 源码/JVM 清理逻辑已编译验证；真机音频与 USB GNSS 仍需设备验收]
// ============================================================================
private class AudioEngine(private val emitStreamFailure: (String, Int) -> Unit) {
    @Volatile private var liveStream: LiveStreamGeneration? = null
    private val streamLock = Any()
    private var streamWriter: Thread? = null
    private val pendingLiveCleanup = mutableListOf<LiveStreamGeneration>()
    private val pendingFileCleanup = mutableListOf<FilePlaybackResources>()
    private val filePlayback = PlaybackRegistry<FilePlaybackResources>()
    // 文件回放泵跑在 mbdsdr-file-player 线程；MethodChannel 必须在 Android 主线程调用
    //（真机试点播直接 FATAL：Methods marked with @UiThread must be executed on the main thread）。
    private val mainHandler = Handler(Looper.getMainLooper())
    @Volatile private var fileGeneration = 0L

    // 实时流写线程：MethodChannel 回调跑在 Android 主线程上，而 AudioTrack.write
    // 是阻塞调用（软/无声设备或缓冲满时能卡住数秒）。若在这里直接写，主线程会被
    // 拖住，系统报「Input dispatching timed out（>5s）」——2026-11-22 模拟器实测
    // 的 ANR 就是这个形态（debug/profile 都复现，与 Dart 侧无关）。
    // 改为有界队列 + 专用写线程：调用方只入队立即返回；队列满时丢最旧帧保实时。
    // 轨道和队列作为同一代发布/退役，旧写线程不能清理或写坏新一代。

    private fun makeTrack(sr: Int, ch: Int): AudioTrack {
        val channelMask = if (ch >= 2)
            AudioFormat.CHANNEL_OUT_STEREO else AudioFormat.CHANNEL_OUT_MONO
        val minBuf = AudioTrack.getMinBufferSize(sr, channelMask, AudioFormat.ENCODING_PCM_16BIT)
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            AudioTrack(
                AudioManager.STREAM_MUSIC, sr, channelMask,
                AudioFormat.ENCODING_PCM_16BIT,
                maxOf(minBuf * 2, 8192), AudioTrack.MODE_STREAM
            )
        } else {
            @Suppress("DEPRECATION")
            AudioTrack(
                AudioManager.STREAM_MUSIC, sr, channelMask,
                AudioFormat.ENCODING_PCM_16BIT,
                maxOf(minBuf * 2, 8192), AudioTrack.MODE_STREAM
            )
        }
    }

    fun startStream(sr: Int, ch: Int, streamGeneration: Int) {
        stopStream()
        val track = makeTrack(sr, ch)
        val generation = LiveStreamGeneration(
            streamGeneration = streamGeneration,
            setVolume = { track.setVolume(it) },
            stopTrack = { track.stop() },
            releaseTrack = { track.release() },
        )
        try {
            track.play()
        } catch (t: Throwable) {
            try {
                generation.close()
            } catch (cleanup: Throwable) {
                synchronized(streamLock) { pendingLiveCleanup.add(generation) }
                t.addSuppressed(cleanup)
            }
            throw t
        }
        synchronized(streamLock) {
            liveStream = generation
            val writer = thread(start = false, name = "mbdsdr-audio-writer") {
                while (liveStream === generation) {
                    val pcm = try {
                        generation.queue.poll(200, java.util.concurrent.TimeUnit.MILLISECONDS)
                    } catch (_: InterruptedException) {
                        return@thread
                    } ?: continue
                    when (val outcome = drainPcmFrame(
                        pcm = pcm,
                        isCurrent = { liveStream === generation },
                        write = { buffer, offset, length -> track.write(buffer, offset, length) }
                    )) {
                        PcmDrainResult.Complete -> Unit
                        PcmDrainResult.Retired -> return@thread
                        is PcmDrainResult.Failed -> {
                            failStream(generation, outcome.reason)
                            return@thread
                        }
                    }
                }
            }
            streamWriter = writer
            writer.start()
        }
    }

    fun writeStream(pcm: ByteArray): Boolean = synchronized(streamLock) {
        val generation = liveStream ?: return false
        // 非阻塞入队：满了丢最旧的帧（实时性优先于完整性）。
        if (!generation.queue.offer(pcm)) {
            generation.queue.poll()
            generation.queue.offer(pcm)
        }
        true
    }

    fun setVolume(v: Float) { liveStream?.setVolume?.invoke(v) }
    fun setMuted(m: Boolean) { liveStream?.setVolume?.invoke(if (m) 0f else 1f) }

    fun stopStream() {
        val retired = synchronized(streamLock) {
            val previous = liveStream
            liveStream = null
            streamWriter?.interrupt()
            streamWriter = null
            previous?.queue?.clear()
            previous
        }
        // 不 join 写线程：AudioTrack.write 可能阻塞，不能拖住 Flutter 主线程。
        val failures = mutableListOf<Throwable>()
        val pending = synchronized(streamLock) { pendingLiveCleanup.toList() }
        for (generation in pending) {
            try {
                generation.close()
                synchronized(streamLock) { pendingLiveCleanup.remove(generation) }
            } catch (t: Throwable) {
                failures.add(t)
            }
        }
        retired?.let { generation ->
            try {
                generation.close()
            } catch (t: Throwable) {
                synchronized(streamLock) { pendingLiveCleanup.add(generation) }
                failures.add(t)
            }
        }
        if (failures.isNotEmpty()) {
            val primary = java.io.IOException("Live audio stop did not release every track", failures.first())
            failures.drop(1).forEach(primary::addSuppressed)
            throw primary
        }
    }

    private fun failStream(generation: LiveStreamGeneration, reason: String) {
        synchronized(streamLock) {
            // stop/start 可能先赢；旧代的失败既不能释放新轨道，也不能冒充新代失败。
            if (liveStream !== generation) return
            liveStream = null
            if (streamWriter === Thread.currentThread()) streamWriter = null
            generation.queue.clear()
            val visibleReason = try {
                generation.close()
                reason
            } catch (cleanup: Throwable) {
                pendingLiveCleanup.add(generation)
                "$reason; audio cleanup failed: ${cleanup.message}"
            }
            // 在锁内投递，保证失败事件不会排到随后启动的新一代之后。
            emitStreamFailure(visibleReason, generation.streamGeneration)
        }
    }

    // ---- 文件回放：每代独立 session/轨道/文件句柄/计数；纯泵在 FilePlayback.kt ----
    fun startFile(path: String, sr: Int, ch: Int, generation: Long, channel: MethodChannel) {
        retryPendingFileCleanup()
        var resources: FilePlaybackResources? = null
        try {
            val f = java.io.RandomAccessFile(path, "r")
            resources = FilePlaybackResources(
                stopTrack = { },
                releaseTrack = { },
                closeFile = { f.close() },
            )
            val track = makeTrack(sr, ch)
            val preparedResources = FilePlaybackResources(
                stopTrack = { track.stop() },
                releaseTrack = { track.release() },
                closeFile = { f.close() },
            )
            resources = preparedResources
            // Headerless input is raw PCM. RIFF/WAVE must contain a bounded, non-empty data chunk.
            val source = parseFilePcm(f.length()) { offset, buffer ->
                f.seek(offset)
                f.read(buffer)
            }
            f.seek(source.dataOffset)
            val session = filePlayback.createSession(sr, source.dataLength, preparedResources)
            val pump = FilePlaybackPump(
                playback = filePlayback,
                session = session,
                read = { buffer, length -> f.read(buffer, 0, length) },
                write = { buffer, offset, length -> track.write(buffer, offset, length) },
                emitPosition = { position ->
                    if (fileGeneration == generation) {
                        mainHandler.post {
                            if (fileGeneration == generation) {
                                channel.invokeMethod("onPosition", position.toMethodMap(generation))
                            }
                        }
                    }
                },
                emitComplete = {
                    if (fileGeneration == generation) {
                        mainHandler.post {
                            if (fileGeneration == generation) {
                                channel.invokeMethod("onComplete", filePlayback.position().toMethodMap(generation))
                            }
                        }
                    }
                },
                emitFailure = { failure ->
                    if (fileGeneration == generation) {
                        mainHandler.post {
                            if (fileGeneration == generation) {
                                channel.invokeMethod("onFailed", failure.position.toMethodMap(generation))
                            }
                        }
                    }
                },
                sleep = { millis -> Thread.sleep(millis) },
                close = { preparedResources.close() },
                playbackHeadFrames = { track.playbackHeadPosition },
                bytesPerFrame = if (ch >= 2) 4 else 2
            )
            val worker = thread(start = false, name = "mbdsdr-file-player") { pump.run() }
            preparedResources.thread = worker

            // Commit only after preparation succeeds. Publishing retires A and drains its write
            // barrier; the token, audible track and worker must not move ahead of that publication.
            filePlayback.publish(session) { it.retire() }
            fileGeneration = generation
            track.play()
            worker.start()
        } catch (t: Throwable) {
            // A failed replacement is a stopped state, never A playing under B's token (or no token).
            var currentCleared = false
            try {
                currentCleared = filePlayback.stopCurrent { it.retire() } != null
            } catch (cleanup: Throwable) {
                t.addSuppressed(cleanup)
            }
            if (currentCleared || filePlayback.position().generation == 0L) {
                fileGeneration = 0L
            }
            resources?.let { unpublished ->
                try {
                    unpublished.retire()
                } catch (cleanup: Throwable) {
                    pendingFileCleanup.add(unpublished)
                    t.addSuppressed(cleanup)
                }
            }
            throw t
        }
    }

    fun pauseFile() { filePlayback.pauseCurrent() }
    fun resumeFile() { filePlayback.resumeCurrent() }

    fun stopFile() {
        val failures = mutableListOf<Throwable>()
        try {
            retryPendingFileCleanup()
        } catch (t: Throwable) {
            failures.add(t)
        }
        var currentCleared = false
        try {
            currentCleared = filePlayback.stopCurrent { it.retire() } != null
        } catch (t: Throwable) {
            failures.add(t)
        }
        if (currentCleared || filePlayback.position().generation == 0L) {
            fileGeneration = 0L
        }
        if (failures.isNotEmpty()) {
            val primary = java.io.IOException("File playback stop did not release every resource", failures.first())
            failures.drop(1).forEach(primary::addSuppressed)
            throw primary
        }
    }

    private fun retryPendingFileCleanup() {
        val failures = mutableListOf<Throwable>()
        val iterator = pendingFileCleanup.iterator()
        while (iterator.hasNext()) {
            val resources = iterator.next()
            try {
                resources.retire()
                iterator.remove()
            } catch (t: Throwable) {
                failures.add(t)
            }
        }
        if (failures.isNotEmpty()) {
            val primary = java.io.IOException("Unpublished file playback cleanup still failing", failures.first())
            failures.drop(1).forEach(primary::addSuppressed)
            throw primary
        }
    }

    fun filePosition(): Map<String, Any?> {
        val generation = fileGeneration
        val position = filePlayback.position()
        return position.toMethodMap(generation)
    }

    fun dispose() {
        val failures = mutableListOf<Throwable>()
        try {
            stopStream()
        } catch (t: Throwable) {
            failures.add(t)
        }
        try {
            stopFile()
        } catch (t: Throwable) {
            failures.add(t)
        }
        if (failures.isNotEmpty()) {
            val primary = java.io.IOException("AudioEngine dispose did not release every resource", failures.first())
            failures.drop(1).forEach(primary::addSuppressed)
            throw primary
        }
    }
}


private sealed class PcmDrainResult {
    object Complete : PcmDrainResult()
    object Retired : PcmDrainResult()
    data class Failed(val reason: String) : PcmDrainResult()
}

// Pure drain logic: positive short writes advance the offset; only a retired generation
// may interrupt a frame. Zero, negative, over-reported and thrown writes are terminal.
private fun drainPcmFrame(
    pcm: ByteArray,
    isCurrent: () -> Boolean,
    write: (ByteArray, Int, Int) -> Int
): PcmDrainResult {
    var offset = 0
    while (offset < pcm.size) {
        if (!isCurrent()) return PcmDrainResult.Retired
        val remaining = pcm.size - offset
        val written = try {
            write(pcm, offset, remaining)
        } catch (t: Throwable) {
            if (!isCurrent()) return PcmDrainResult.Retired
            val detail = t.message?.takeIf { it.isNotBlank() } ?: "no message"
            return PcmDrainResult.Failed(
                "AudioTrack.write threw ${t.javaClass.simpleName}: $detail"
            )
        }
        // A concurrent stop/start can retire the track while write is blocked.
        if (!isCurrent()) return PcmDrainResult.Retired
        if (written == 0) {
            return PcmDrainResult.Failed("AudioTrack.write made no progress (returned 0)")
        }
        if (written < 0) {
            return PcmDrainResult.Failed("AudioTrack.write failed with error code $written")
        }
        if (written > remaining) {
            return PcmDrainResult.Failed(
                "AudioTrack.write returned invalid byte count $written for $remaining remaining bytes"
            )
        }
        offset += written
    }
    return PcmDrainResult.Complete
}
