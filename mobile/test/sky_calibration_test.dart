import 'dart:convert';
import 'dart:math' as math;

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/sky_calibration.dart';

List<CalibrationObservation> _offsetObservations() => <CalibrationObservation>[
  const CalibrationObservation(
    knownAzDeg: 100,
    knownAltDeg: 40,
    readAzDeg: 99,
    readAltDeg: 39,
  ),
  const CalibrationObservation(
    knownAzDeg: 130,
    knownAltDeg: 50,
    readAzDeg: 129,
    readAltDeg: 49,
  ),
];

Map<String, Object?> _profileJson() => <String, Object?>{
  'schema_version': 1,
  'device_id': '示例设备',
  'fov_deg': 2.3,
  'boresight_az_deg': 1.0,
  'boresight_alt_deg': 0.5,
  'roll_zero_deg': 20.0,
  'created_utc': '2026-11-17T00:00:00Z',
  'verified_utc': '2026-11-17T00:00:00Z',
  'source': 'two_star',
};

List<double> _rotateAbout(
  double axisAz,
  double axisAlt,
  double angleDeg,
  double az,
  double alt,
) {
  double azRad(double value) => value * math.pi / 180;
  double altRad(double value) => value * math.pi / 180;
  List<double> unit(double a, double h) {
    final double ca = math.cos(altRad(h));
    return <double>[ca * math.cos(azRad(a)), ca * math.sin(azRad(a)), -math.sin(altRad(h))];
  }

  final List<double> u = unit(axisAz, axisAlt);
  final List<double> v = unit(az, alt);
  List<double> cross(List<double> a, List<double> b) => <double>[
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
  double dot(List<double> a, List<double> b) =>
      a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  final List<double> k = cross(u, v);
  final double theta = angleDeg * math.pi / 180;
  final double c = math.cos(theta);
  final double s = math.sin(theta);
  final List<double> out = <double>[
    for (int i = 0; i < 3; i++) v[i] * c + k[i] * s + u[i] * dot(u, v) * (1 - c),
  ];
  return <double>[
    math.atan2(out[1], out[0]) * 180 / math.pi % 360,
    math.asin((-out[2]).clamp(-1.0, 1.0)) * 180 / math.pi,
  ];
}

void main() {
  test('校准夹具恢复一度偏置并通过残差门', () {
    final CalibrationResult result = calibrateSky(
      _offsetObservations(),
      deviceId: ' 示例设备 ',
      fovDeg: 8,
      nowUtc: DateTime.utc(2026, 11, 17),
    );
    expect(result.ok, isTrue, reason: result.reason);
    expect(result.error, isEmpty);
    expect(result.profile!.deviceId, '示例设备');
    expect(result.profile!.boresightAzDeg, closeTo(1.0, 0.1));
    expect(result.profile!.boresightAltDeg, closeTo(1.0, 0.05));
    expect(result.profile!.rollZeroDeg.abs(), lessThan(2.0));
    expect(result.residualDeg, lessThanOrEqualTo(maxCalibrationResidualDeg));
    expect(result.residualsDeg, hasLength(2));
    expect(result.profile!.createdUtc, '2026-11-17T00:00:00Z');
    expect(result.profile!.verifiedUtc, result.profile!.createdUtc);
  });

  test('Python rotated pair fixture recovers roll zero', () {
    final List<CalibrationObservation> observations = <CalibrationObservation>[];
    for (final List<double> point in <List<double>>[
      <double>[100, 40],
      <double>[120, 40],
    ]) {
      final List<double> read = _rotateAbout(110, 40, -1, point[0], point[1]);
      observations.add(CalibrationObservation(
        knownAzDeg: point[0],
        knownAltDeg: point[1],
        readAzDeg: read[0],
        readAltDeg: read[1],
      ));
    }
    final CalibrationResult result = calibrateSky(
      observations,
      deviceId: '示例设备',
      fovDeg: 10,
      nowUtc: DateTime.utc(2026, 11, 17),
    );
    expect(result.ok, isTrue, reason: result.reason);
    expect(result.profile!.rollZeroDeg, closeTo(1.0, 0.05));
    expect(result.profile!.boresightAzDeg, closeTo(0, 0.1));
    expect(result.profile!.boresightAltDeg, closeTo(0, 0.1));
  });

  test('inconsistent observations are rejected with residuals', () {
    final CalibrationResult result = calibrateSky(
      <CalibrationObservation>[
        const CalibrationObservation(
          knownAzDeg: 100, knownAltDeg: 40, readAzDeg: 100, readAltDeg: 40,
        ),
        const CalibrationObservation(
          knownAzDeg: 130, knownAltDeg: 50, readAzDeg: 130, readAltDeg: 44,
        ),
      ],
      deviceId: '示例设备',
      fovDeg: 8,
      nowUtc: DateTime.utc(2026, 11, 17),
    );
    expect(result.ok, isFalse);
    expect(result.error, 'residual_too_large');
    expect(result.profile, isNull);
    expect(result.residualDeg, greaterThan(maxCalibrationResidualDeg));
    expect(result.residualsDeg, hasLength(2));
  });

  test('close and opposite directions are pathological', () {
    CalibrationResult close = calibrateSky(
      <CalibrationObservation>[
        const CalibrationObservation(
          knownAzDeg: 100, knownAltDeg: 40, readAzDeg: 100, readAltDeg: 40,
        ),
        const CalibrationObservation(
          knownAzDeg: 102.5, knownAltDeg: 40, readAzDeg: 100, readAltDeg: 40,
        ),
      ],
      deviceId: '示例设备',
      fovDeg: 8,
      nowUtc: DateTime.utc(2026, 11, 17),
    );
    expect(close.error, 'pathological');
    expect(close.profile, isNull);

    CalibrationResult opposite = calibrateSky(
      <CalibrationObservation>[
        const CalibrationObservation(
          knownAzDeg: 0, knownAltDeg: 10, readAzDeg: 1, readAltDeg: 11,
        ),
        const CalibrationObservation(
          knownAzDeg: 180, knownAltDeg: -10, readAzDeg: 181, readAltDeg: -11,
        ),
      ],
      deviceId: '示例设备',
      fovDeg: 8,
      nowUtc: DateTime.utc(2026, 11, 17),
    );
    expect(opposite.error, 'pathological');
    expect(opposite.profile, isNull);
  });

  test('invalid controls and observations are rejected', () {
    CalibrationResult result = calibrateSky(
      _offsetObservations(),
      deviceId: '',
      fovDeg: 8,
      nowUtc: DateTime.utc(2026, 11, 17),
    );
    expect(result.error, 'bad_input');
    result = calibrateSky(
      _offsetObservations(),
      deviceId: '示例设备',
      fovDeg: double.nan,
      nowUtc: DateTime.utc(2026, 11, 17),
    );
    expect(result.error, 'bad_input');
    result = calibrateSky(
      _offsetObservations(),
      deviceId: '示例设备',
      fovDeg: 8,
      maxResidualDeg: 0,
      nowUtc: DateTime.utc(2026, 11, 17),
    );
    expect(result.error, 'bad_input');
    result = calibrateSky(
      _offsetObservations().sublist(0, 1),
      deviceId: '示例设备',
      fovDeg: 8,
      nowUtc: DateTime.utc(2026, 11, 17),
    );
    expect(result.error, 'too_few_points');
    result = calibrateSky(
      <CalibrationObservation>[
        const CalibrationObservation(
          knownAzDeg: 100, knownAltDeg: double.nan, readAzDeg: 99, readAltDeg: 39,
        ),
        _offsetObservations()[1],
      ],
      deviceId: '示例设备',
      fovDeg: 8,
      nowUtc: DateTime.utc(2026, 11, 17),
    );
    expect(result.error, 'bad_input');
  });

  test('profile JSON roundtrips unknown fields and normalizes angles', () {
    final SkyCalibration profile = SkyCalibration.fromJson(<String, Object?>{
      ..._profileJson(),
      'boresight_az_deg': 361.0,
      'roll_zero_deg': -20.0,
      'future_note': <String, Object?>{'keep': true},
      'device_id': ' 示例设备 ',
    });
    expect(profile.boresightAzDeg, 1.0);
    expect(profile.rollZeroDeg, 340.0);
    expect(profile.extraFields['future_note'], <String, Object?>{'keep': true});
    final SkyCalibration roundtrip = SkyCalibration.fromJson(
      jsonDecode(jsonEncode(profile.toJson())) as Object?,
    );
    expect(roundtrip.toJson(), profile.toJson());

    final SkyCalibration precedence = SkyCalibration.fromJson(<String, Object?>{
      ..._profileJson(),
      'future_note': 'top-level',
      'extra_fields': <String, Object?>{'future_note': 'nested'},
    });
    expect(precedence.extraFields['future_note'], 'top-level');
  });

  test('malformed profiles are rejected without partial values', () {
    final List<Map<String, Object?>> invalid = <Map<String, Object?>>[
      <String, Object?>{'fov_deg': 2.3},
      {..._profileJson(), 'schema_version': 2},
      {..._profileJson(), 'schema_version': true},
      {..._profileJson(), 'device_id': ' '},
      {..._profileJson(), 'fov_deg': 0},
      {..._profileJson(), 'fov_deg': 181},
      {..._profileJson(), 'boresight_az_deg': 'abc'},
      {..._profileJson(), 'boresight_alt_deg': 91},
      {..._profileJson(), 'created_utc': 'not-a-date'},
      {..._profileJson(), 'verified_utc': ''},
      {..._profileJson(), 'source': 'unknown'},
    ];
    for (final Map<String, Object?> json in invalid) {
      expect(() => SkyCalibration.fromJson(json), throwsFormatException);
    }
    expect(() => SkyCalibration.fromJson(null), throwsFormatException);
  });

  test('apply calibration wraps angles and preserves narrow FOV', () {
    const SkyPose pose = SkyPose(
      azDeg: 359.5,
      altDeg: 40,
      rollDeg: 350,
      fovDeg: 60,
    );
    final CalibrationApplication out = applySkyCalibration(
      pose,
      SkyCalibration.fromJson(_profileJson()),
    );
    expect(out.valid, isTrue);
    expect(out.calibrationApplied, isTrue);
    expect(out.pose!.azDeg, closeTo(0.5, 1e-9));
    expect(out.pose!.altDeg, closeTo(40.5, 1e-9));
    expect(out.pose!.rollDeg, closeTo(10.0, 1e-9));
    expect(out.pose!.fovDeg, 2.3);
  });

  test('apply calibration rejects bad pose or profile and never guesses', () {
    final SkyCalibration cal = SkyCalibration.fromJson(_profileJson());
    CalibrationApplication out = applySkyCalibration(null, cal);
    expect(out.error, 'bad_pose');
    expect(out.pose, isNull);
    out = applySkyCalibration(
      const SkyPose(valid: false, azDeg: 10, altDeg: 20, fovDeg: 60),
      cal,
    );
    expect(out.error, 'bad_pose');
    out = applySkyCalibration(
      const SkyPose(azDeg: double.nan, altDeg: 20, fovDeg: 60),
      cal,
    );
    expect(out.error, 'bad_pose');
    out = applySkyCalibration(
      const SkyPose(azDeg: 10, altDeg: 89.9, fovDeg: 60),
      SkyCalibration.fromJson({..._profileJson(), 'boresight_alt_deg': 5}),
    );
    expect(out.error, 'bad_calibration');
    expect(out.pose, isNull);
    out = applySkyCalibration(
      const SkyPose(azDeg: 10, altDeg: 20, fovDeg: 60),
      SkyCalibration.fromJson({..._profileJson(), 'fov_deg': 0.3}),
    );
    expect(out.error, 'bad_calibration');
    out = applySkyCalibration(
      const SkyPose(azDeg: 10, altDeg: 20, fovDeg: 60),
      null,
    );
    expect(out.error, 'bad_calibration');
    out = applySkyCalibration(
      const SkyPose(azDeg: 10, altDeg: 20, fovDeg: 60),
      const SkyCalibration(
        schemaVersion: 2,
        deviceId: '示例设备',
        fovDeg: 2.3,
        boresightAzDeg: 1,
        boresightAltDeg: 0.5,
        rollZeroDeg: 20,
        createdUtc: '2026-11-17T00:00:00Z',
        verifiedUtc: '2026-11-17T00:00:00Z',
        source: 'two_star',
      ),
    );
    expect(out.error, 'bad_calibration');
    expect(out.pose, isNull);
  });
}
