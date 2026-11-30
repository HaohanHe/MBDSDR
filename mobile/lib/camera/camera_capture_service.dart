// ============================================================================
// CameraCaptureService —— 手机相机取帧（`camera` 插件）与上传副本加工。
// ----------------------------------------------------------------------------
// * 枚举后置相机、按场景开流、设变焦、拍一帧；
// * 时间戳只记录 `takePicture()` 的应用时钟窗口（插件不暴露曝光时刻）；
// * 上传副本：烘焙 EXIF 方向 → 限制最长边 → JPEG 重编码 → 体积上限；
//   超限直接失败，不截断/不伪造；
// * 原始 JPEG 复制到应用文档目录 `captures/`，路径只留本机。
//
// 诚实边界
// --------
// * Android 的 CameraX 实现不报告 `lensType`，物理长焦/潜望是否参与成像
//   只能由真机验证；本服务不推断。
// * 帧时间戳精度、相机权限弹窗行为、`ResolutionPreset.max` 的实际分辨率
//   都必须在真机上验证（见交付说明）。
// ============================================================================

import 'dart:io';
import 'dart:isolate';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:camera/camera.dart';
import 'package:crypto/crypto.dart';
import 'package:image/image.dart' as img;
import 'package:path_provider/path_provider.dart';

import 'camera_scene.dart';
import 'captured_frame.dart';

/// 上行副本最长边（像素）。再大对指向解算帮助有限，却会把 JSON 撑爆。
const int kCaptureUploadMaxEdgePx = 1600;

/// 上行副本 JPEG 体积上限（字节）。与桌面网关 `CAPTURE_MAX_BYTES` 对齐。
const int kCaptureUploadMaxBytes = 1024 * 1024;

/// 相机侧的稳定错误（中文原因 + 原始 code），页面直接展示。
class CameraCaptureException implements Exception {
  const CameraCaptureException(this.message, {this.code});

  final String message;
  final String? code;

  @override
  String toString() => message;
}

/// 把 `camera` 插件的错误码翻成人话；未知码保留原始 code/描述。
String cameraErrorMessage(CameraException error) => switch (error.code) {
  'CameraAccessDenied' => '相机权限被拒绝：请在系统设置中允许本应用使用相机',
  'CameraAccessDeniedWithoutPrompt' => '相机权限之前已被拒绝，系统不再弹窗：请到系统设置手动开启',
  'CameraAccessRestricted' => '相机访问受限（设备策略/家长控制）',
  'cameraPermission' => '相机权限不可用',
  'cameraNotFound' => '没有找到可用相机',
  'CameraInUse' => '相机正被其他应用占用',
  _ => '相机错误 ${error.code}：${error.description ?? '无描述'}',
};

class CameraCaptureService {
  CameraCaptureService({
    DateTime Function()? clock,
    Future<List<CameraDescription>> Function()? availableCamerasProvider,
    Future<Directory> Function()? capturesDirProvider,
  }) : _clock = clock ?? DateTime.now,
       _availableCameras =
           availableCamerasProvider ?? availableCameras,
       _capturesDir = capturesDirProvider ?? _defaultCapturesDir;

  final DateTime Function() _clock;
  final Future<List<CameraDescription>> Function() _availableCameras;
  final Future<Directory> Function() _capturesDir;

  /// 只返回后置相机；枚举失败抛 [CameraCaptureException]。
  Future<List<CameraDescription>> listBackCameras() async {
    try {
      final List<CameraDescription> cameras = await _availableCameras();
      return cameras
          .where(
            (CameraDescription c) =>
                c.lensDirection == CameraLensDirection.back,
          )
          .toList(growable: false);
    } on CameraException catch (e) {
      throw CameraCaptureException(cameraErrorMessage(e), code: e.code);
    } catch (e) {
      throw CameraCaptureException('相机枚举失败：$e');
    }
  }

  /// 打开指定相机并等待初始化完成（会触发系统权限弹窗）。
  Future<CameraController> open(CameraDescription description) async {
    final CameraController controller = CameraController(
      description,
      ResolutionPreset.max,
      enableAudio: false,
    );
    try {
      await controller.initialize();
      return controller;
    } on CameraException catch (e) {
      await _disposeQuietly(controller);
      throw CameraCaptureException(cameraErrorMessage(e), code: e.code);
    } catch (e) {
      await _disposeQuietly(controller);
      throw CameraCaptureException('相机初始化失败：$e');
    }
  }

  Future<void> close(CameraController controller) => _disposeQuietly(controller);

  /// 读取控制器的变焦范围；平台不支持时回退到安全值。
  ///
  /// `camera` 0.11/0.12 没有 `getZoomLevel`（只能设、不能回读），所以这里
  /// 不返回“当前倍率”；调用方必须自己记录最后一次成功设置的倍率。
  Future<({double min, double max})> readZoomRange(
    CameraController controller,
  ) async {
    final double min = await _readZoom(
      controller.getMinZoomLevel,
      fallback: 1.0,
    );
    final double rawMax = await _readZoom(
      controller.getMaxZoomLevel,
      fallback: math.max(min, 1.0),
    );
    return (min: min, max: math.max(min, rawMax));
  }

  /// 拍一帧并加工成可上行载荷。
  ///
  /// [requestedZoom] 是用户/场景要求的倍率；[appliedZoom] 是调用方最后一次
  /// **成功设置**的倍率。`camera` 插件不支持回读，所以载荷里显式写
  /// `zoom_readback=false`，不把“指令值”冒充成“设备读数”。
  Future<CapturedFrame> captureFrame({
    required CameraController controller,
    required CameraDescription description,
    required CameraScene scene,
    required double requestedZoom,
    required double appliedZoom,
  }) async {
    if (!controller.value.isInitialized) {
      throw const CameraCaptureException('相机尚未初始化，不能拍摄');
    }
    final double minZoom = await _readZoom(
      controller.getMinZoomLevel,
      fallback: 1.0,
    );
    final double maxZoom = math.max(
      minZoom,
      await _readZoom(
        controller.getMaxZoomLevel,
        fallback: math.max(minZoom, appliedZoom),
      ),
    );

    final DateTime startedAt = _clock().toUtc();
    final Stopwatch stopwatch = Stopwatch()..start();
    late final XFile shot;
    try {
      shot = await controller.takePicture();
    } on CameraException catch (e) {
      throw CameraCaptureException('拍摄失败：${cameraErrorMessage(e)}', code: e.code);
    } catch (e) {
      throw CameraCaptureException('拍摄失败：$e');
    } finally {
      stopwatch.stop();
    }
    final int windowMs = stopwatch.elapsedMilliseconds;
    // 用单调 stopwatch 的半窗推算中点，避免 wall clock 在拍摄期间被校准/跳变。
    final DateTime capturedAtUtc = startedAt.add(
      Duration(milliseconds: windowMs ~/ 2),
    );
    final double uncertaintyMs = math.max(0.0, windowMs / 2.0);

    final Uint8List originalBytes;
    try {
      originalBytes = await shot.readAsBytes();
    } catch (e) {
      throw CameraCaptureException('读取相机帧失败：$e');
    }

    final _ProcessedImage processed;
    try {
      processed = await _processForUpload(originalBytes);
    } on CameraCaptureException {
      rethrow;
    } catch (e) {
      throw CameraCaptureException('观测帧加工失败：$e');
    }

    final String frameId = _newFrameId(capturedAtUtc);
    String localPath = shot.path;
    bool localPersisted = false;
    try {
      final Directory dir = await _capturesDir();
      await dir.create(recursive: true);
      final File dest = File('${dir.path}/$frameId.jpg');
      await dest.writeAsBytes(originalBytes, flush: true);
      localPath = dest.path;
      localPersisted = true;
    } catch (_) {
      // 原图落盘失败不伪造成功：仍保留插件临时路径，并在界面上说明。
      localPersisted = false;
    }

    final String sha256Hex = sha256.convert(processed.bytes).toString();
    return CapturedFrame(
      frameId: frameId,
      capturedAtUtc: capturedAtUtc,
      captureWindowMs: windowMs.toDouble(),
      timestampUncertaintyMs: uncertaintyMs,
      scene: scene,
      cameraName: description.name,
      lensDirection: description.lensDirection,
      lensType: description.lensType,
      sensorOrientationDeg: description.sensorOrientation,
      requestedZoom: requestedZoom,
      appliedZoom: appliedZoom.clamp(minZoom, maxZoom).toDouble(),
      minZoom: minZoom,
      maxZoom: maxZoom,
      zoomReadback: false,
      opticalConfirmed: opticalZoomConfirmed(
        lensType: description.lensType,
        scene: scene,
        appliedZoom: appliedZoom.clamp(minZoom, maxZoom).toDouble(),
        minZoom: minZoom,
      ),
      uploadBytes: processed.bytes,
      widthPx: processed.width,
      heightPx: processed.height,
      sourceWidthPx: processed.sourceWidth,
      sourceHeightPx: processed.sourceHeight,
      downscaled: processed.downscaled,
      jpegQuality: processed.quality,
      sha256Hex: sha256Hex,
      localPath: localPath,
      localPersisted: localPersisted,
    );
  }

  static Future<void> _disposeQuietly(CameraController controller) async {
    try {
      await controller.dispose();
    } catch (_) {
      // 初始化失败的控制器可能拒绝 dispose；保持原始错误更值钱。
    }
  }

  static Future<double> _readZoom(
    Future<double> Function() read, {
    required double fallback,
  }) async {
    try {
      final double value = await read();
      return value.isFinite ? value : fallback;
    } catch (_) {
      return fallback;
    }
  }

  static Future<Directory> _defaultCapturesDir() async {
    final Directory docs = await getApplicationDocumentsDirectory();
    return Directory('${docs.path}/captures');
  }

  static String _newFrameId(DateTime atUtc) {
    final int seed = math.Random().nextInt(0xFFFFFF);
    return 'cap-${atUtc.millisecondsSinceEpoch}-'
        '${seed.toRadixString(16).padLeft(6, '0')}';
  }

  static Future<_ProcessedImage> _processForUpload(Uint8List original) async {
    final Map<String, Object?> result = await Isolate.run(
      () => _shrinkForUpload(original),
    );
    final Object? error = result['error'];
    if (error is String) throw CameraCaptureException(error);
    return _ProcessedImage(
      bytes: result['bytes']! as Uint8List,
      width: result['width']! as int,
      height: result['height']! as int,
      sourceWidth: result['source_width']! as int,
      sourceHeight: result['source_height']! as int,
      downscaled: result['downscaled']! as bool,
      quality: result['quality']! as int,
    );
  }
}

/// 在独立 isolate 里解码/转正/缩放/重编码，避免 4K JPEG 卡 UI。
///
/// 返回 map 而不是抛异常：跨 isolate 的异常会变成 RemoteError，
/// 丢掉可读原因；用 `error` 字段把中文原因原样带回主 isolate。
Map<String, Object?> _shrinkForUpload(Uint8List original) {
  final img.Image? decoded = img.decodeImage(original);
  if (decoded == null) {
    return <String, Object?>{'error': '相机返回的图像无法解码'};
  }
  final img.Image upright = img.bakeOrientation(decoded);
  final int sourceWidth = upright.width;
  final int sourceHeight = upright.height;

  img.Image output = upright;
  bool downscaled = false;
  final int maxEdge = math.max(sourceWidth, sourceHeight);
  if (maxEdge > kCaptureUploadMaxEdgePx) {
    final double scale = kCaptureUploadMaxEdgePx / maxEdge;
    output = img.copyResize(
      upright,
      width: math.max(1, (sourceWidth * scale).round()),
      height: math.max(1, (sourceHeight * scale).round()),
      interpolation: img.Interpolation.average,
    );
    downscaled = true;
  }

  int quality = 88;
  Uint8List encoded = img.encodeJpg(output, quality: quality);
  while (encoded.length > kCaptureUploadMaxBytes && quality > 56) {
    quality -= 8;
    encoded = img.encodeJpg(output, quality: quality);
  }
  while (encoded.length > kCaptureUploadMaxBytes && output.width > 640) {
    output = img.copyResize(
      output,
      width: math.max(1, (output.width * 0.8).round()),
      height: math.max(1, (output.height * 0.8).round()),
      interpolation: img.Interpolation.average,
    );
    downscaled = true;
    encoded = img.encodeJpg(output, quality: quality);
  }
  if (encoded.length > kCaptureUploadMaxBytes) {
    return <String, Object?>{
      'error': '压缩后的观测帧仍超过 1 MiB 上限，未上传（不截断伪造）',
    };
  }
  return <String, Object?>{
    'bytes': encoded,
    'width': output.width,
    'height': output.height,
    'source_width': sourceWidth,
    'source_height': sourceHeight,
    'downscaled': downscaled,
    'quality': quality,
  };
}

class _ProcessedImage {
  const _ProcessedImage({
    required this.bytes,
    required this.width,
    required this.height,
    required this.sourceWidth,
    required this.sourceHeight,
    required this.downscaled,
    required this.quality,
  });

  final Uint8List bytes;
  final int width;
  final int height;
  final int sourceWidth;
  final int sourceHeight;
  final bool downscaled;
  final int quality;
}
