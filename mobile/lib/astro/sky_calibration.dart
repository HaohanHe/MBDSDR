import 'dart:math' as math;

const int skyCalibrationSchemaVersion = 1;
const double maxCalibrationResidualDeg = 0.5;
const double minCalibrationPairSeparationDeg = 5.0;

class CalibrationObservation {
  const CalibrationObservation({
    required this.knownAzDeg,
    required this.knownAltDeg,
    required this.readAzDeg,
    required this.readAltDeg,
  });

  final double knownAzDeg;
  final double knownAltDeg;
  final double readAzDeg;
  final double readAltDeg;
}

class SkyCalibration {
  const SkyCalibration({
    required this.deviceId,
    required this.fovDeg,
    required this.boresightAzDeg,
    required this.boresightAltDeg,
    required this.rollZeroDeg,
    required this.createdUtc,
    required this.verifiedUtc,
    required this.source,
    this.schemaVersion = skyCalibrationSchemaVersion,
    this.extraFields = const <String, Object?>{},
  });

  factory SkyCalibration.fromJson(Object? value) {
    if (value is! Map) throw const FormatException('校准档案必须是对象');
    final Object? version = value['schema_version'];
    if (version is! int || version != skyCalibrationSchemaVersion) {
      throw FormatException('不支持的校准档案版本 $version');
    }
    final Object? deviceId = value['device_id'];
    if (deviceId is! String || deviceId.trim().isEmpty) {
      throw const FormatException('device_id 必须是非空字符串');
    }
    final double fov = _requiredDouble(value, 'fov_deg');
    if (fov <= 0 || fov > 180) {
      throw const FormatException('fov_deg 必须在 (0, 180] 度内');
    }
    final double az = _requiredDouble(value, 'boresight_az_deg');
    final double alt = _requiredDouble(value, 'boresight_alt_deg');
    final double roll = _requiredDouble(value, 'roll_zero_deg');
    if (alt < -90 || alt > 90) {
      throw const FormatException('boresight_alt_deg 越界');
    }
    final String created = _requiredTimestamp(value['created_utc'], 'created_utc');
    final String verified =
        _requiredTimestamp(value['verified_utc'], 'verified_utc');
    final Object? source = value['source'];
    if (source != 'two_star' && source != 'landmark') {
      throw const FormatException('source 非法');
    }
    const Set<String> known = <String>{
      'schema_version',
      'device_id',
      'fov_deg',
      'boresight_az_deg',
      'boresight_alt_deg',
      'roll_zero_deg',
      'created_utc',
      'verified_utc',
      'source',
    };
    final Map<String, Object?> extra = <String, Object?>{};
    final Object? nested = value['extra_fields'];
    if (nested is Map) {
      for (final MapEntry<Object?, Object?> entry in nested.entries) {
        final String key = entry.key.toString();
        if (!known.contains(key) && key != 'extra_fields') extra[key] = entry.value;
      }
    }
    for (final MapEntry<Object?, Object?> entry in value.entries) {
      final String key = entry.key.toString();
      if (!known.contains(key) && key != 'extra_fields') extra[key] = entry.value;
    }
    return SkyCalibration(
      deviceId: deviceId.trim(),
      fovDeg: fov,
      boresightAzDeg: _wrap360(az),
      boresightAltDeg: alt,
      rollZeroDeg: _wrap360(roll),
      createdUtc: created,
      verifiedUtc: verified,
      source: source as String,
      extraFields: extra,
    );
  }

  final int schemaVersion;
  final String deviceId;
  final double fovDeg;
  final double boresightAzDeg;
  final double boresightAltDeg;
  final double rollZeroDeg;
  final String createdUtc;
  final String verifiedUtc;
  final String source;
  final Map<String, Object?> extraFields;

  Map<String, Object?> toJson() => <String, Object?>{
    'schema_version': schemaVersion,
    'device_id': deviceId,
    'fov_deg': fovDeg,
    'boresight_az_deg': boresightAzDeg,
    'boresight_alt_deg': boresightAltDeg,
    'roll_zero_deg': rollZeroDeg,
    'created_utc': createdUtc,
    'verified_utc': verifiedUtc,
    'source': source,
    for (final MapEntry<String, Object?> entry in extraFields.entries)
      if (!const <String>{
        'schema_version',
        'device_id',
        'fov_deg',
        'boresight_az_deg',
        'boresight_alt_deg',
        'roll_zero_deg',
        'created_utc',
        'verified_utc',
        'source',
        'extra_fields',
      }.contains(entry.key))
        entry.key: entry.value,
  };
}

class CalibrationResult {
  const CalibrationResult({
    required this.ok,
    required this.error,
    required this.reason,
    this.profile,
    this.residualDeg,
    this.residualsDeg = const <double>[],
  });

  final bool ok;
  final String error;
  final String reason;
  final SkyCalibration? profile;
  final double? residualDeg;
  final List<double> residualsDeg;
}

CalibrationResult calibrateSky(
  List<CalibrationObservation> observations, {
  required String deviceId,
  required double fovDeg,
  String source = 'two_star',
  double maxResidualDeg = maxCalibrationResidualDeg,
  DateTime? nowUtc,
}) {
  CalibrationResult fail(String error, String reason,
          {double? residual, List<double> residuals = const <double>[]}) =>
      CalibrationResult(
        ok: false,
        error: error,
        reason: reason,
        residualDeg: residual,
        residualsDeg: residuals,
      );

  if (deviceId.trim().isEmpty) return fail('bad_input', 'device_id 必须是非空字符串');
  if (!fovDeg.isFinite || fovDeg <= 0 || fovDeg > 180) {
    return fail('bad_input', 'fov_deg 必须在 (0, 180] 度内');
  }
  if (source != 'two_star' && source != 'landmark') {
    return fail('bad_input', 'source 非法');
  }
  if (!maxResidualDeg.isFinite || maxResidualDeg <= 0) {
    return fail('bad_input', 'max_residual_deg 必须为正数');
  }
  if (observations.length < 2) return fail('too_few_points', '校准至少需要 2 个方向');

  final List<_V3> known = <_V3>[];
  final List<_V3> read = <_V3>[];
  for (int i = 0; i < observations.length; i++) {
    final CalibrationObservation o = observations[i];
    final List<double> values = <double>[
      o.knownAzDeg, o.knownAltDeg, o.readAzDeg, o.readAltDeg,
    ];
    if (values.any((double v) => !v.isFinite) ||
        o.knownAltDeg < -90 || o.knownAltDeg > 90 ||
        o.readAltDeg < -90 || o.readAltDeg > 90) {
      return fail('bad_input', '第 ${i + 1} 个校准点包含非有限值或俯仰越界');
    }
    known.add(_vecFromAzAlt(o.knownAzDeg, o.knownAltDeg));
    read.add(_vecFromAzAlt(o.readAzDeg, o.readAltDeg));
  }

  double maxSeparation = 0;
  for (int i = 0; i < known.length; i++) {
    for (int j = i + 1; j < known.length; j++) {
      maxSeparation = math.max(maxSeparation, _angle(known[i], known[j]));
    }
  }
  if (maxSeparation < minCalibrationPairSeparationDeg) {
    return fail('pathological', '病态输入：校准方向最大夹角 ${maxSeparation.toStringAsFixed(2)}° < $minCalibrationPairSeparationDeg°，横滚不可辨识');
  }

  final _V3 rotation = _fitRotation(known, read);
  if (!rotation.isFinite) {
    return fail('pathological', '病态输入：校准几何退化，无法解出唯一的偏置与横滚零位');
  }
  _V3 sum = const _V3(0, 0, 0);
  for (final _V3 v in known) {
    sum += v;
  }
  final _V3? boresight = sum.unit;
  if (boresight == null) {
    return fail('pathological', '病态输入：校准方向相互抵消，无法定义视轴');
  }
  final double az0 = math.atan2(boresight.y, boresight.x) * 180 / math.pi % 360;
  final double alt0 = math.asin((-boresight.z).clamp(-1.0, 1.0)) * 180 / math.pi;
  final double cosAlt = math.cos(alt0 * math.pi / 180);
  if (cosAlt.abs() < 1e-6) {
    return fail('pathological', '病态输入：校准方向接近天顶，方位偏置不可辨识');
  }
  final double azRad = az0 * math.pi / 180;
  final double altRad = alt0 * math.pi / 180;
  final _V3 east = _V3(-math.sin(azRad), math.cos(azRad), 0);
  final _V3 up = _V3(
    -math.sin(altRad) * math.cos(azRad),
    -math.sin(altRad) * math.sin(azRad),
    -math.cos(altRad),
  );
  final _V3 du = rotation.cross(boresight);
  final List<double> residuals = <double>[
    for (int i = 0; i < read.length; i++)
      _angle(rotation.rotate(read[i]), known[i]),
  ];
  final double worst = residuals.reduce(math.max);
  if (worst > maxResidualDeg) {
    return fail(
      'residual_too_large',
      '校准残差过大：最大 ${worst.toStringAsFixed(3)}° > 阈值 $maxResidualDeg°，拒绝写入',
      residual: worst,
      residuals: residuals,
    );
  }

  final DateTime now = (nowUtc ?? DateTime.now().toUtc()).toUtc();
  final String timestamp = '${now.year.toString().padLeft(4, '0')}-'
      '${now.month.toString().padLeft(2, '0')}-'
      '${now.day.toString().padLeft(2, '0')}T'
      '${now.hour.toString().padLeft(2, '0')}:'
      '${now.minute.toString().padLeft(2, '0')}:'
      '${now.second.toString().padLeft(2, '0')}Z';
  final SkyCalibration profile = SkyCalibration(
    deviceId: deviceId.trim(),
    fovDeg: fovDeg,
    // 解算结果保留有符号 (−180,180]，落盘/读档时再统一归一到 [0,360)。
    boresightAzDeg: _wrap180(du.dot(east) / cosAlt * 180 / math.pi),
    boresightAltDeg: du.dot(up) * 180 / math.pi,
    rollZeroDeg: _wrap180(rotation.dot(boresight) * 180 / math.pi),
    createdUtc: timestamp,
    verifiedUtc: timestamp,
    source: source,
  );
  if (profile.boresightAltDeg < -90 || profile.boresightAltDeg > 90) {
    return fail('invalid', '校准结果未通过 schema 校验：俯仰偏置越界');
  }
  return CalibrationResult(
    ok: true,
    error: '',
    reason: '',
    profile: profile,
    residualDeg: worst,
    residualsDeg: residuals,
  );
}

class SkyPose {
  const SkyPose({
    this.valid = true,
    required this.azDeg,
    required this.altDeg,
    this.rollDeg = 0,
    required this.fovDeg,
  });

  final bool valid;
  final double azDeg;
  final double altDeg;
  final double rollDeg;
  final double fovDeg;
}

class CalibrationApplication {
  const CalibrationApplication({
    required this.valid,
    required this.calibrationApplied,
    required this.error,
    required this.reason,
    this.pose,
  });

  final bool valid;
  final bool calibrationApplied;
  final String error;
  final String reason;
  final SkyPose? pose;
}

CalibrationApplication applySkyCalibration(SkyPose? pose, SkyCalibration? calibration) {
  CalibrationApplication invalid(String error, String reason) =>
      CalibrationApplication(
        valid: false,
        calibrationApplied: false,
        error: error,
        reason: reason,
      );
  if (pose == null || !pose.valid) {
    return invalid('bad_pose', pose == null ? '位姿缺失' : '位姿不可用');
  }
  if (!pose.azDeg.isFinite || !pose.altDeg.isFinite || !pose.rollDeg.isFinite) {
    return invalid('bad_pose', '位姿字段非法（az/alt/roll 非有限）');
  }
  if (pose.altDeg < -90 || pose.altDeg > 90) {
    return invalid('bad_pose', '位姿俯仰越界');
  }
  if (calibration == null) return invalid('bad_calibration', '校准档案缺失');
  if (calibration.schemaVersion != skyCalibrationSchemaVersion) {
    return invalid('bad_calibration', '不支持的校准档案版本 ${calibration.schemaVersion}');
  }
  if (calibration.fovDeg < 0.5 || calibration.fovDeg > 180 ||
      !calibration.fovDeg.isFinite ||
      calibration.boresightAltDeg < -90 || calibration.boresightAltDeg > 90 ||
      !calibration.boresightAzDeg.isFinite ||
      !calibration.boresightAltDeg.isFinite ||
      !calibration.rollZeroDeg.isFinite) {
    return invalid('bad_calibration', '校准档案偏置/视场非法或视场小于 0.5°');
  }
  final double alt = pose.altDeg + calibration.boresightAltDeg;
  if (alt < -90 || alt > 90) {
    return invalid('bad_calibration', '校准后俯仰越界');
  }
  return CalibrationApplication(
    valid: true,
    calibrationApplied: true,
    error: '',
    reason: '',
    pose: SkyPose(
      azDeg: (pose.azDeg + calibration.boresightAzDeg) % 360,
      altDeg: alt,
      rollDeg: (pose.rollDeg + calibration.rollZeroDeg) % 360,
      fovDeg: calibration.fovDeg,
    ),
  );
}

/// 角度归一到 [0, 360)：校准偏置在档案/JSON 里统一用这个口径。
double _wrap360(double deg) {
  final double out = deg % 360;
  return out < 0 ? out + 360 : out;
}

/// 有符号角度归一到 (−180, 180]：解算链路用它表达左右/正负偏置。
double _wrap180(double deg) {
  final double out = (deg + 180) % 360 - 180;
  return out == -180 ? 180 : out;
}

double _requiredDouble(Map<Object?, Object?> json, String key) {
  final Object? raw = json[key];
  if (raw is num && raw is! bool) {
    final double value = raw.toDouble();
    if (value.isFinite) return value;
  }
  if (raw is String) {
    final double? value = double.tryParse(raw);
    if (value != null && value.isFinite) return value;
  }
  throw FormatException('$key 必须是有限数值');
}

String _requiredTimestamp(Object? value, String key) {
  if (value is String && value.trim().isNotEmpty) {
    final String text = value.trim();
    if (DateTime.tryParse(text) != null) return text;
  }
  throw FormatException('$key 不是 ISO-8601 时间');
}

class _V3 {
  const _V3(this.x, this.y, this.z);

  final double x;
  final double y;
  final double z;

  double get norm => math.sqrt(x * x + y * y + z * z);

  bool get isFinite => x.isFinite && y.isFinite && z.isFinite;

  _V3? get unit {
    final double n = norm;
    if (n <= 0 || !n.isFinite) return null;
    return _V3(x / n, y / n, z / n);
  }

  _V3 operator +(_V3 other) => _V3(x + other.x, y + other.y, z + other.z);
  _V3 operator -(_V3 other) => _V3(x - other.x, y - other.y, z - other.z);

  double dot(_V3 other) => x * other.x + y * other.y + z * other.z;

  _V3 cross(_V3 other) => _V3(
    y * other.z - z * other.y,
    z * other.x - x * other.z,
    x * other.y - y * other.x,
  );

  _V3 rotate(_V3 v) {
    final double theta = norm;
    if (theta <= 1e-15) return v;
    final _V3 k = _V3(x / theta, y / theta, z / theta);
    final _V3 kxv = k.cross(v);
    final double kdv = k.dot(v);
    final double c = math.cos(theta);
    final double s = math.sin(theta);
    return _V3(
      v.x * c + kxv.x * s + k.x * kdv * (1 - c),
      v.y * c + kxv.y * s + k.y * kdv * (1 - c),
      v.z * c + kxv.z * s + k.z * kdv * (1 - c),
    );
  }
}

_V3 _vecFromAzAlt(double azDeg, double altDeg) {
  final double az = azDeg * math.pi / 180;
  final double alt = altDeg * math.pi / 180;
  final double ca = math.cos(alt);
  return _V3(ca * math.cos(az), ca * math.sin(az), -math.sin(alt));
}

double _angle(_V3 a, _V3 b) =>
    math.atan2(a.cross(b).norm, a.dot(b)) * 180 / math.pi;

_V3 _fitRotation(List<_V3> known, List<_V3> read) {
  final List<List<double>> n = List<List<double>>.generate(3, (_) => List<double>.filled(3, 0));
  final List<double> g = List<double>.filled(3, 0);
  for (int i = 0; i < read.length; i++) {
    final _V3 e = read[i];
    final _V3 b = known[i] - e;
    final List<List<double>> a = <List<double>>[
      <double>[0, e.z, -e.y],
      <double>[-e.z, 0, e.x],
      <double>[e.y, -e.x, 0],
    ];
    for (int row = 0; row < 3; row++) {
      for (int col = 0; col < 3; col++) {
        n[row][col] += a[0][row] * a[0][col] + a[1][row] * a[1][col] + a[2][row] * a[2][col];
      }
      g[row] += a[0][row] * b.x + a[1][row] * b.y + a[2][row] * b.z;
    }
  }
  return _solve3(n, g) ?? const _V3(double.nan, double.nan, double.nan);
}

_V3? _solve3(List<List<double>> a, List<double> rhs) {
  final double det = _det(a);
  final double scale = math.max(1e-12, (a[0][0].abs() + a[1][1].abs() + a[2][2].abs()) / 3);
  if (!det.isFinite || det.abs() <= 1e-9 * scale * scale * scale) return null;
  List<List<double>> column(int index) => List<List<double>>.generate(
    3,
    (int row) => List<double>.generate(3, (int col) => col == index ? rhs[row] : a[row][col]),
  );
  return _V3(_det(column(0)) / det, _det(column(1)) / det, _det(column(2)) / det);
}

double _det(List<List<double>> a) =>
    a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1]) -
    a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0]) +
    a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]);
