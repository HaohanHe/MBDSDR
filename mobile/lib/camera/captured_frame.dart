// ============================================================================
// CapturedFrame —— 一次相机拍摄的可上传观测载荷（`mbdsdr.camera-capture/1`）。
// ----------------------------------------------------------------------------
// * 只在手机本地生成；`toCaptureJson()` 产生的对象挂在 `sky-pose/1` 的
//   `capture` 字段上，随现有 `POST /pose` 通道上报。
// * 时间口径：相机插件不暴露传感器曝光时刻，也没有可靠的 EXIF 读取；
//   这里记录 `takePicture()` 调用窗口的起止，取中点作为 `captured_at_utc`，
//   并把窗口一半作为 `timestamp_uncertainty_ms`。这是**应用时钟**的估计，
//   不是曝光时间戳；真机精度必须实测（见交付说明）。
// * 上传副本会烘焙 EXIF 方向并缩到短边/长边上限，避免把 4K 原图塞进
//   JSON；原始 JPEG 另存应用文档目录，路径只留在手机上，不上行。
// ============================================================================

import 'dart:convert';
import 'dart:typed_data';

import 'package:camera/camera.dart';

import 'camera_scene.dart';

/// 上行 capture 块 schema。
const String kCameraCaptureSchema = 'mbdsdr.camera-capture/1';

/// 时间来源：应用时钟围绕 `takePicture()` 的窗口（当前唯一实现）。
const String kCaptureTimeBasisAppClock = 'app_clock_mid_take_picture';

/// 一帧观测。
class CapturedFrame {
  const CapturedFrame({
    required this.frameId,
    required this.capturedAtUtc,
    required this.captureWindowMs,
    required this.timestampUncertaintyMs,
    required this.scene,
    required this.cameraName,
    required this.lensDirection,
    required this.lensType,
    required this.sensorOrientationDeg,
    required this.requestedZoom,
    required this.appliedZoom,
    required this.minZoom,
    required this.maxZoom,
    required this.zoomReadback,
    required this.opticalConfirmed,
    required this.uploadBytes,
    required this.widthPx,
    required this.heightPx,
    required this.sourceWidthPx,
    required this.sourceHeightPx,
    required this.downscaled,
    required this.jpegQuality,
    required this.sha256Hex,
    required this.localPath,
    required this.localPersisted,
  });

  /// 本地唯一帧 id（时间 + 随机数），桌面按它取回原图。
  final String frameId;

  /// 拍摄时刻估计（UTC，取 `takePicture()` 窗口中点）。
  final DateTime capturedAtUtc;

  /// `takePicture()` 从发起到返回的耗时（毫秒）。
  final double captureWindowMs;

  /// 时间戳不确定度（毫秒）：窗口一半。
  final double timestampUncertaintyMs;

  final CameraScene scene;
  final String cameraName;
  final CameraLensDirection lensDirection;
  final CameraLensType lensType;
  final int sensorOrientationDeg;

  /// 场景请求的 zoom（用户意图）。
  final double requestedZoom;

  /// 最后一次成功写入控制器的 zoom（插件没有 getZoomLevel，不能回读）。
  final double appliedZoom;
  final double minZoom;
  final double maxZoom;

  /// 倍率是否有设备回读。`camera` 0.11/0.12 恒为 false（只有指令值）。
  final bool zoomReadback;

  /// 是否可确认为光学成像（见 [opticalZoomConfirmed]）。
  final bool opticalConfirmed;

  /// 已烘焙方向、缩小/重编码后的 JPEG（上行副本）。
  final Uint8List uploadBytes;

  final int widthPx;
  final int heightPx;

  /// 相机原始 JPEG 尺寸（未缩放前）。
  final int sourceWidthPx;
  final int sourceHeightPx;

  final bool downscaled;
  final int jpegQuality;
  final String sha256Hex;

  /// 手机本地原图路径（不上行）。
  final String localPath;

  /// 原图是否成功复制到应用文档目录（false 时 [localPath] 是插件临时目录）。
  final bool localPersisted;

  /// 姿态 `t_utc` 应使用拍摄时刻，而不是发送时刻。
  double get tUtcSeconds => capturedAtUtc.microsecondsSinceEpoch / 1000000.0;

  /// 本地时区的 `HH:mm:ss.SSS`，界面展示用。
  String get localTimeText {
    final DateTime local = capturedAtUtc.toLocal();
    String two(int value) => value.toString().padLeft(2, '0');
    return '${two(local.hour)}:${two(local.minute)}:${two(local.second)}.'
        '${local.millisecond.toString().padLeft(3, '0')}';
  }

  Map<String, dynamic> toCaptureJson() => <String, dynamic>{
    'schema': kCameraCaptureSchema,
    'frame_id': frameId,
    'captured_at_utc': tUtcSeconds,
    'time_basis': kCaptureTimeBasisAppClock,
    'capture_window_ms': captureWindowMs,
    'timestamp_uncertainty_ms': timestampUncertaintyMs,
    'camera': <String, dynamic>{
      'name': cameraName,
      'lens_direction': cameraLensDirectionWireName(lensDirection),
      'lens_type': cameraLensTypeWireName(lensType),
      'sensor_orientation_deg': sensorOrientationDeg,
    },
    'lens': <String, dynamic>{
      'scene': scene.wireName,
      'requested_zoom': requestedZoom,
      'applied_zoom': appliedZoom,
      'min_zoom': minZoom,
      'max_zoom': maxZoom,
      'zoom_readback': zoomReadback,
      'optical_confirmed': opticalConfirmed,
    },
    'image': <String, dynamic>{
      'mime': 'image/jpeg',
      'encoding': 'base64',
      'width_px': widthPx,
      'height_px': heightPx,
      'source_width_px': sourceWidthPx,
      'source_height_px': sourceHeightPx,
      'downscaled': downscaled,
      'jpeg_quality': jpegQuality,
      'byte_length': uploadBytes.length,
      'sha256': sha256Hex,
      'data': base64Encode(uploadBytes),
    },
  };
}
