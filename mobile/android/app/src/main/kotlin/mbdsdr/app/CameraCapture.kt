package mbdsdr.app

import android.app.Activity
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import android.media.ExifInterface
import android.net.Uri
import android.provider.MediaStore
import androidx.core.content.FileProvider
import io.flutter.plugin.common.MethodChannel
import java.io.ByteArrayOutputStream
import java.io.File
import java.security.MessageDigest
import java.util.concurrent.Executors
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * 系统相机拍照通道（mbdsdr/camera）。
 *
 * 不引入 CameraX/第三方包：用 ACTION_IMAGE_CAPTURE 借系统相机取景，回到
 * 应用后统一缩放/重编码，并把真实可验证的尺寸、字节数、sha256 交给 Dart。
 * 系统相机不暴露镜头朝向/传感器安装角——这两项如实返回 unknown/null，
 * 绝不用 0 度或 back 冒充。
 */
class CameraCapture(private val activity: Activity) {

    companion object {
        const val REQUEST_CODE = 9101
        private const val MAX_BYTES = 1024 * 1024
    }

    private var pending: MethodChannel.Result? = null
    private var outputFile: File? = null
    private var startedAt = 0L
    private var maxDimension = 1600
    private var jpegQuality = 85
    private var cameraName = "system-camera"
    private val worker = Executors.newSingleThreadExecutor()

    fun capture(maxDim: Int, quality: Int, result: MethodChannel.Result) {
        if (pending != null) {
            result.error("camera_busy", "已有一次拍摄正在进行", null)
            return
        }
        val intent = Intent(MediaStore.ACTION_IMAGE_CAPTURE)
        val directory = File(activity.cacheDir, "captures").apply { mkdirs() }
        val file = File(directory, "capture_${System.currentTimeMillis()}.jpg")
        val uri: Uri = try {
            FileProvider.getUriForFile(
                activity, "${activity.packageName}.fileprovider", file
            )
        } catch (e: Throwable) {
            result.error("camera_provider_missing", e.message ?: e.javaClass.simpleName, null)
            return
        }
        intent.putExtra(MediaStore.EXTRA_OUTPUT, uri)
        intent.addFlags(
            Intent.FLAG_GRANT_WRITE_URI_PERMISSION or Intent.FLAG_GRANT_READ_URI_PERMISSION
        )
        val resolved = intent.resolveActivity(activity.packageManager)
        if (resolved == null) {
            result.error("camera_unavailable", "没有可用的系统相机应用", null)
            return
        }
        cameraName = try {
            activity.packageManager.getActivityInfo(resolved, 0)
                .loadLabel(activity.packageManager).toString()
        } catch (_: Throwable) {
            "system-camera"
        }
        pending = result
        outputFile = file
        startedAt = System.currentTimeMillis()
        maxDimension = maxDim
        jpegQuality = quality
        activity.startActivityForResult(intent, REQUEST_CODE)
    }

    /** 返回 true 表示本次结果由相机通道消费，调用方无需再转交。 */
    fun onActivityResult(requestCode: Int, resultCode: Int): Boolean {
        if (requestCode != REQUEST_CODE) return false
        val result = pending ?: return true
        pending = null
        val endedAt = System.currentTimeMillis()
        val file = outputFile
        outputFile = null
        val windowMs = (endedAt - startedAt).toDouble().coerceAtLeast(0.0)
        if (resultCode != Activity.RESULT_OK || file == null || !file.exists() ||
            file.length() == 0L
        ) {
            result.error("cancelled", "用户取消或没有产生图像", null)
            file?.delete()
            return true
        }
        if (windowMs > 60_000.0) {
            result.error("capture_window_too_long", "从打开相机到拍照超过 60 秒", null)
            file.delete()
            return true
        }
        val capturedAt = (startedAt + endedAt) / 2000.0
        worker.execute {
            try {
                val payload = process(file, capturedAt, windowMs)
                activity.runOnUiThread { result.success(payload) }
            } catch (e: Throwable) {
                activity.runOnUiThread {
                    result.error("capture_failed", e.message ?: e.javaClass.simpleName, null)
                }
            } finally {
                file.delete()
            }
        }
        return true
    }

    private fun process(
        file: File,
        capturedAtUtc: Double,
        windowMs: Double,
    ): Map<String, Any?> {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(file.absolutePath, bounds)
        val sourceWidth = bounds.outWidth
        val sourceHeight = bounds.outHeight
        if (sourceWidth <= 0 || sourceHeight <= 0) {
            throw IllegalStateException("无法读取图像尺寸")
        }
        val options = BitmapFactory.Options().apply {
            inSampleSize = sampleSize(sourceWidth, sourceHeight, maxDimension)
        }
        var bitmap = BitmapFactory.decodeFile(file.absolutePath, options)
            ?: throw IllegalStateException("无法解码图像")

        val exif = try {
            ExifInterface(file.absolutePath)
        } catch (_: Throwable) {
            null
        }
        val rotation = exifRotation(exif)
        if (rotation != 0) {
            val rotated = Bitmap.createBitmap(
                bitmap, 0, 0, bitmap.width, bitmap.height,
                Matrix().apply { postRotate(rotation.toFloat()) }, true
            )
            if (rotated !== bitmap) bitmap.recycle()
            bitmap = rotated
        }

        val longest = max(bitmap.width, bitmap.height)
        val scale = min(1.0, maxDimension.toDouble() / longest.toDouble())
        var downscaled = rotation != 0 || options.inSampleSize > 1 || scale < 1.0
        if (scale < 1.0) {
            val targetWidth = (bitmap.width * scale).roundToInt().coerceAtLeast(1)
            val targetHeight = (bitmap.height * scale).roundToInt().coerceAtLeast(1)
            val scaled = Bitmap.createScaledBitmap(bitmap, targetWidth, targetHeight, true)
            if (scaled !== bitmap) bitmap.recycle()
            bitmap = scaled
            downscaled = true
        }

        var quality = jpegQuality.coerceIn(40, 100)
        var bytes = compress(bitmap, quality)
        while (bytes.size > MAX_BYTES && quality > 40) {
            quality -= 10
            bytes = compress(bitmap, quality)
        }
        if (bytes.size > MAX_BYTES) {
            throw IllegalStateException("单帧超过 1 MiB，拒绝上传")
        }
        val digest = MessageDigest.getInstance("SHA-256").digest(bytes)
        val sha = digest.joinToString("") { "%02x".format(it) }
        val width = bitmap.width
        val height = bitmap.height
        bitmap.recycle()
        // EXIF 只读真实存在的焦距；35mm 等效焦距用于近似 FOV，缺测返回 null，
        // 不按机型猜镜头。畸变/主点仍未标定，调用方不得把它当真标定。
        val focalMm = try {
            exif?.getAttributeDouble(ExifInterface.TAG_FOCAL_LENGTH, 0.0)
                ?.takeIf { it.isFinite() && it > 0.0 }
        } catch (_: Throwable) {
            null
        }
        val focal35 = try {
            exif?.getAttributeInt(ExifInterface.TAG_FOCAL_LENGTH_IN_35MM_FILM, 0)
                ?.takeIf { it in 1..2000 }
        } catch (_: Throwable) {
            null
        }
        return mapOf(
            "capturedAtUtc" to capturedAtUtc,
            "captureWindowMs" to windowMs,
            "cameraName" to cameraName,
            "lensDirection" to "unknown",
            "lensType" to "unknown",
            "sensorOrientationDeg" to null,
            "focalLengthMm" to focalMm,
            "focalLength35mm" to focal35,
            "mime" to "image/jpeg",
            "widthPx" to width,
            "heightPx" to height,
            "sourceWidthPx" to sourceWidth,
            "sourceHeightPx" to sourceHeight,
            "byteLength" to bytes.size,
            "sha256" to sha,
            "downscaled" to downscaled,
            "jpegQuality" to quality,
            "dataBase64" to android.util.Base64.encodeToString(
                bytes, android.util.Base64.NO_WRAP
            ),
        )
    }

    private fun compress(bitmap: Bitmap, quality: Int): ByteArray {
        val out = ByteArrayOutputStream()
        if (!bitmap.compress(Bitmap.CompressFormat.JPEG, quality, out)) {
            throw IllegalStateException("JPEG 编码失败")
        }
        return out.toByteArray()
    }

    private fun sampleSize(width: Int, height: Int, maxDim: Int): Int {
        var sample = 1
        while (width / (sample * 2) >= maxDim || height / (sample * 2) >= maxDim) {
            sample *= 2
        }
        return sample
    }

    private fun exifRotation(exif: ExifInterface?): Int {
        if (exif == null) return 0
        return try {
            when (exif.getAttributeInt(
                ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL
            )) {
                ExifInterface.ORIENTATION_ROTATE_90 -> 90
                ExifInterface.ORIENTATION_ROTATE_180 -> 180
                ExifInterface.ORIENTATION_ROTATE_270 -> 270
                else -> 0
            }
        } catch (_: Throwable) {
            0
        }
    }
}
