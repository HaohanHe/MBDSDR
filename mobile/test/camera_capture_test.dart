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
}
