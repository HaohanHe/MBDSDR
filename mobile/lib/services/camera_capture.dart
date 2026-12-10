import 'dart:convert';
import 'dart:math' as math;

import 'package:flutter/services.dart';

/// 手机相机观测帧：原生侧拍完即缩放/重编码，Dart 侧只组装可校验的
/// `mbdsdr.camera-capture/1` 信封。拍摄由系统相机完成，因此镜头方向/类型
/// 未知时如实上报 `unknown`，不编造传感器安装角。
class CameraCaptureException implements Exception {
  const CameraCaptureException(this.code, this.message);

  final String code;
  final String message;

  @override
  String toString() => message;
}

class CameraCaptureService {
  const CameraCaptureService({
    MethodChannel channel = const MethodChannel('mbdsdr/camera'),
    math.Random? random,
  }) : _channel = channel,
       _random = random;

  final MethodChannel _channel;
  final math.Random? _random;

  Future<Map<String, Object?>> capture({
    int maxDimension = 1600,
    int jpegQuality = 85,
    String? frameId,
  }) async {
    if (maxDimension < 320 || maxDimension > 4000) {
      throw const CameraCaptureException(
        'bad_max_dimension',
        'maxDimension 必须在 320..4000',
      );
    }
    if (jpegQuality < 40 || jpegQuality > 100) {
      throw const CameraCaptureException(
        'bad_jpeg_quality',
        'jpegQuality 必须在 40..100',
      );
    }
    final Map<String, Object?>? raw = await _channel
        .invokeMapMethod<String, Object?>('capture', <String, Object?>{
          'maxDimension': maxDimension,
          'jpegQuality': jpegQuality,
        });
    if (raw == null) {
      throw const CameraCaptureException(
        'camera_unavailable',
        '系统相机没有返回帧',
      );
    }
    return buildCaptureEnvelope(raw, frameId: frameId, random: _random);
  }
}

/// 纯函数：把原生回执组装成网关 `capture` 对象；任何缺字段/类型不符直接抛错，
/// 不补造“看起来正常”的默认值。
Map<String, Object?> buildCaptureEnvelope(
  Map<String, Object?> raw, {
  String? frameId,
  math.Random? random,
}) {
  final double capturedAt = _number(raw['capturedAtUtc'], 'capturedAtUtc');
  final double windowMs = _number(raw['captureWindowMs'], 'captureWindowMs');
  final int width = _integer(raw['widthPx'], 'widthPx');
  final int height = _integer(raw['heightPx'], 'heightPx');
  final int sourceWidth = _integer(raw['sourceWidthPx'], 'sourceWidthPx');
  final int sourceHeight = _integer(raw['sourceHeightPx'], 'sourceHeightPx');
  final int byteLength = _integer(raw['byteLength'], 'byteLength');
  final int quality = _integer(raw['jpegQuality'], 'jpegQuality');
  final String data = _string(raw['dataBase64'], 'dataBase64');
  final String sha256 = _string(raw['sha256'], 'sha256');
  final String cameraName = _string(raw['cameraName'], 'cameraName');
  final String mime = _string(raw['mime'], 'mime');
  final String lensDirection =
      _string(raw['lensDirection'] ?? 'unknown', 'lensDirection');
  final String lensType = _string(raw['lensType'] ?? 'unknown', 'lensType');
  final Object? orientationRaw = raw['sensorOrientationDeg'];
  final int? sensorOrientation = orientationRaw == null
      ? null
      : _integer(orientationRaw, 'sensorOrientationDeg');
  final double? focalLengthMm = _optionalNumber(
    raw['focalLengthMm'],
    'focalLengthMm',
    min: 0.1,
    max: 2000.0,
  );
  final int? focalLength35mm = _optionalInteger(
    raw['focalLength35mm'],
    'focalLength35mm',
    min: 1,
    max: 2000,
  );
  final bool downscaled = raw['downscaled'] == true;

  if (!const <String>{'image/jpeg', 'image/png'}.contains(mime)) {
    throw CameraCaptureException('bad_mime', '不支持的图像类型：$mime');
  }
  if (width < 1 || height < 1 || sourceWidth < 1 || sourceHeight < 1) {
    throw const CameraCaptureException('bad_dimensions', '图像尺寸必须为正');
  }
  if (byteLength < 1 || byteLength > 1024 * 1024) {
    throw const CameraCaptureException(
      'bad_byte_length',
      '单帧解码后必须在 1..1048576 字节',
    );
  }
  if (quality < 1 || quality > 100) {
    throw const CameraCaptureException('bad_jpeg_quality', 'jpegQuality 越界');
  }
  if (!RegExp(r'^[0-9a-f]{64}$').hasMatch(sha256)) {
    throw const CameraCaptureException(
      'bad_sha256',
      'sha256 必须是 64 位小写 hex',
    );
  }
  if (!const <String>{'front', 'back', 'external', 'unknown'}
      .contains(lensDirection)) {
    throw CameraCaptureException(
      'bad_lens_direction',
      'lensDirection 不受支持：$lensDirection',
    );
  }
  if (!const <String>{'wide', 'telephoto', 'ultraWide', 'unknown'}
      .contains(lensType)) {
    throw CameraCaptureException(
      'bad_lens_type',
      'lensType 不受支持：$lensType',
    );
  }
  if (sensorOrientation != null &&
      !const <int>{0, 90, 180, 270}.contains(sensorOrientation)) {
    throw const CameraCaptureException(
      'bad_sensor_orientation',
      'sensorOrientationDeg 必须是 0/90/180/270 或 null',
    );
  }
  if (windowMs < 0 || windowMs > 60000) {
    throw const CameraCaptureException(
      'bad_capture_window',
      'captureWindowMs 必须在 0..60000',
    );
  }
  final List<int> decoded;
  try {
    decoded = base64Decode(data);
  } on FormatException {
    throw const CameraCaptureException('bad_base64', 'dataBase64 不是合法 base64');
  }
  if (decoded.length != byteLength) {
    throw const CameraCaptureException(
      'byte_length_mismatch',
      'byteLength 与 base64 解码长度不一致',
    );
  }

  final String id = frameId == null || frameId.trim().isEmpty
      ? _newFrameId(capturedAt, random)
      : frameId.trim();
  if (id.length > 128) {
    throw const CameraCaptureException('bad_frame_id', 'frameId 不能超过 128 字符');
  }
  final double uncertainty = math.min(windowMs / 2.0, 30000.0);
  final double? horizontalFov = _horizontalFovDeg(width, height, focalLength35mm);
  return <String, Object?>{
    'schema': 'mbdsdr.camera-capture/1',
    'frame_id': id,
    'captured_at_utc': capturedAt,
    'time_basis': 'app_clock_mid_take_picture',
    'capture_window_ms': windowMs,
    'timestamp_uncertainty_ms': uncertainty,
    'camera': <String, Object?>{
      'name': cameraName,
      'lens_direction': lensDirection,
      'lens_type': lensType,
      'sensor_orientation_deg': sensorOrientation,
      // 焦距来自 EXIF，缺测为 null；FOV 只是按 35mm 等效焦距换算的近似值，
      // 主点/畸变未标定，因此 fov_calibrated 恒为 false。
      'focal_length_mm': focalLengthMm,
      'focal_length_35mm': focalLength35mm,
      'horizontal_fov_deg': horizontalFov,
      'fov_source': horizontalFov == null
          ? 'unavailable'
          : 'exif_35mm_equivalent',
      'fov_calibrated': false,
    },
    // 系统相机不回读变焦：标称 1.0，并用 zoom_readback/optical_confirmed
    // 双 false 明确告诉上层“这不是硬件回读值”。
    'lens': <String, Object?>{
      'scene': 'standard',
      'requested_zoom': 1.0,
      'applied_zoom': 1.0,
      'min_zoom': 1.0,
      'max_zoom': 1.0,
      'zoom_readback': false,
      'optical_confirmed': false,
    },
    'image': <String, Object?>{
      'mime': mime,
      'encoding': 'base64',
      'width_px': width,
      'height_px': height,
      'source_width_px': sourceWidth,
      'source_height_px': sourceHeight,
      'byte_length': byteLength,
      'sha256': sha256,
      'downscaled': downscaled,
      'jpeg_quality': quality,
      'data': data,
    },
  };
}

String _newFrameId(double capturedAtUtc, math.Random? random) {
  final int millis = (capturedAtUtc * 1000).round();
  final int salt = (random ?? math.Random.secure()).nextInt(1 << 32);
  return 'phone-$millis-${salt.toRadixString(16).padLeft(8, '0')}';
}

/// 全画幅 36×24mm 的对角线长度（mm），用于把 35mm 等效焦距换成对角视场。
const double _fullFrameDiagonalMm = 43.2666153;

/// 由 35mm 等效焦距和图像宽高估算水平视场角（度）。
///
/// 35mm 等效焦距定义在对角线上，所以先算对角 FOV，再按像素宽/对角像素
/// 比例投影到水平方向。这是几何近似：没有主点、畸变、数字变焦/裁切信息，
/// 不能当标定值用。缺焦距返回 null，绝不按机型猜。
double? _horizontalFovDeg(int widthPx, int heightPx, int? focalLength35mm) {
  if (focalLength35mm == null) return null;
  final double diagonalFov =
      2 * math.atan(_fullFrameDiagonalMm / (2.0 * focalLength35mm));
  final double diagonalPx = math.sqrt(
    (widthPx * widthPx + heightPx * heightPx).toDouble(),
  );
  final double horizontal =
      2 * math.atan((widthPx / diagonalPx) * math.tan(diagonalFov / 2));
  return horizontal * 180.0 / math.pi;
}

double? _optionalNumber(
  Object? value,
  String name, {
  required double min,
  required double max,
}) {
  if (value == null) return null;
  if (value is! num || !value.isFinite) {
    throw CameraCaptureException('bad_field', '$name 必须是有限数字或省略');
  }
  final double number = value.toDouble();
  if (number < min || number > max) {
    throw CameraCaptureException('bad_field', '$name 必须在 $min..$max 或省略');
  }
  return number;
}

int? _optionalInteger(
  Object? value,
  String name, {
  required int min,
  required int max,
}) {
  if (value == null) return null;
  if (value is! int || value < min || value > max) {
    throw CameraCaptureException('bad_field', '$name 必须是 $min..$max 的整数或省略');
  }
  return value;
}

double _number(Object? value, String name) {
  if (value is num && value.isFinite) return value.toDouble();
  throw CameraCaptureException('bad_field', '$name 必须是有限数字');
}

int _integer(Object? value, String name) {
  if (value is int) return value;
  if (value is double && value.isFinite && value == value.roundToDouble()) {
    return value.toInt();
  }
  throw CameraCaptureException('bad_field', '$name 必须是整数');
}

String _string(Object? value, String name) {
  if (value is String && value.trim().isNotEmpty) return value.trim();
  throw CameraCaptureException('bad_field', '$name 必须是非空字符串');
}
