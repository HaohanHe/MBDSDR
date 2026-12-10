import 'dart:convert';
import 'dart:math' as math;

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/services/camera_capture.dart';

Map<String, Object?> _raw({int byteLength = 4}) {
  final List<int> bytes = <int>[0xff, 0xd8, 0xff, 0xd9];
  return <String, Object?>{
    'capturedAtUtc': 1770000000.0,
    'captureWindowMs': 1200.0,
    'cameraName': '系统相机',
    'lensDirection': 'unknown',
    'lensType': 'unknown',
    'sensorOrientationDeg': null,
    'mime': 'image/jpeg',
    'widthPx': 64,
    'heightPx': 48,
    'sourceWidthPx': 128,
    'sourceHeightPx': 96,
    'byteLength': byteLength,
    'sha256': 'a' * 64,
    'downscaled': true,
    'jpegQuality': 85,
    'dataBase64': base64Encode(bytes),
  };
}

void main() {
  test('camera envelope keeps unknown lens facts and honest uncertainty', () {
    final Map<String, Object?> envelope = buildCaptureEnvelope(
      _raw(),
      frameId: 'frame-1',
      random: math.Random(1),
    );
    expect(envelope['schema'], 'mbdsdr.camera-capture/1');
    expect(envelope['frame_id'], 'frame-1');
    expect(envelope['time_basis'], 'app_clock_mid_take_picture');
    expect(envelope['timestamp_uncertainty_ms'], 600.0);
    final Map<String, Object?> camera =
        envelope['camera']! as Map<String, Object?>;
    expect(camera['lens_direction'], 'unknown');
    expect(camera['lens_type'], 'unknown');
    expect(camera['sensor_orientation_deg'], isNull);
    // 没有 EXIF 焦距就不猜：FOV 为空且标注 unavailable。
    expect(camera['focal_length_mm'], isNull);
    expect(camera['focal_length_35mm'], isNull);
    expect(camera['horizontal_fov_deg'], isNull);
    expect(camera['fov_source'], 'unavailable');
    expect(camera['fov_calibrated'], isFalse);
    final Map<String, Object?> image =
        envelope['image']! as Map<String, Object?>;
    expect(image['byte_length'], 4);
    expect(image['downscaled'], isTrue);
    expect(image['encoding'], 'base64');
  });

  test('camera envelope generates a frame id when omitted', () {
    final Map<String, Object?> envelope = buildCaptureEnvelope(
      _raw(),
      random: math.Random(7),
    );
    expect(envelope['frame_id'], startsWith('phone-1770000000000-'));
  });

  test('byte length / sha / mime mismatches are rejected', () {
    expect(
      () => buildCaptureEnvelope(_raw(byteLength: 5)),
      throwsA(isA<CameraCaptureException>()),
    );
    expect(
      () => buildCaptureEnvelope(
        <String, Object?>{..._raw(), 'sha256': 'xyz'},
      ),
      throwsA(isA<CameraCaptureException>()),
    );
    expect(
      () => buildCaptureEnvelope(
        <String, Object?>{..._raw(), 'mime': 'image/gif'},
      ),
      throwsA(isA<CameraCaptureException>()),
    );
  });

  test('exif focal length yields an approximate uncalibrated fov', () {
    final Map<String, Object?> envelope = buildCaptureEnvelope(
      <String, Object?>{
        ..._raw(),
        'focalLengthMm': 4.25,
        'focalLength35mm': 26,
        'widthPx': 4000,
        'heightPx': 3000,
      },
      frameId: 'frame-fov',
    );
    final Map<String, Object?> camera =
        envelope['camera']! as Map<String, Object?>;
    expect(camera['focal_length_mm'], 4.25);
    expect(camera['focal_length_35mm'], 26);
    expect(camera['fov_source'], 'exif_35mm_equivalent');
    // 4000×3000 + 26mm 等效：水平 FOV 约 67.3°（对角线 43.27mm 换算）。
    expect(camera['horizontal_fov_deg']! as double, closeTo(67.3, 0.3));
    expect(camera['fov_calibrated'], isFalse);
  });

  test('bad focal length values are rejected instead of guessed', () {
    for (final Object? bad in <Object?>['4.25', 0.0, 5000.0]) {
      expect(
        () => buildCaptureEnvelope(
          <String, Object?>{..._raw(), 'focalLengthMm': bad},
        ),
        throwsA(isA<CameraCaptureException>()),
        reason: 'focalLengthMm=$bad',
      );
    }
    for (final Object? bad in <Object?>['26', 0, 5000]) {
      expect(
        () => buildCaptureEnvelope(
          <String, Object?>{..._raw(), 'focalLength35mm': bad},
        ),
        throwsA(isA<CameraCaptureException>()),
        reason: 'focalLength35mm=$bad',
      );
    }
  });
}
