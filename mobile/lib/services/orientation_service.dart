import 'dart:async';
import 'dart:math' as math;

import 'package:flutter_compass/flutter_compass.dart';
import 'package:sensors_plus/sensors_plus.dart';

/// 磁力计校准可信度。传感器上报 accuracy 不等于完成磁校准，默认保持
/// [uncalibrated]；只有原生校准流程明确回执才能标为 [calibrated]。
enum MagnetometerCalibration { uncalibrated, calibrated }

/// 设备姿态（度）。所有字段在对应传感器不可用时为 null，且通过
/// [hasCompass] / [hasImu] 诚实标注，绝不伪造。
class DeviceOrientation {
  const DeviceOrientation({
    required this.heading,
    required this.pitch,
    required this.roll,
    required this.hasCompass,
    required this.hasImu,
    this.calibration = MagnetometerCalibration.uncalibrated,
    this.timestamp,
    this.accel,
    this.gyro,
    this.mag,
    this.quaternion,
    this.accelerometerCalibrated = false,
    this.gyroscopeCalibrated = false,
    this.magnetometerCalibrated = false,
  });

  /// 航向角（度，北=0，顺时针）；无罗盘为 null。
  final double? heading;

  /// 俯仰角（度，手机抬头为正）；无 IMU 为 null。
  final double? pitch;

  /// 横滚角（度）；无 IMU 为 null。
  final double? roll;

  final bool hasCompass;
  final bool hasImu;

  /// 航向是否来自已确认校准的磁力计；未校准时只能作参考。
  final MagnetometerCalibration calibration;

  /// 传感器采样时刻（Unix 秒）；缺失表示服务尚未收到样本。
  final DateTime? timestamp;

  /// 设备坐标系原始读数（m/s²、rad/s、µT）；没有对应传感器时为 null。
  final SensorVec? accel;
  final SensorVec? gyro;
  final SensorVec? mag;

  /// ENU 世界系姿态四元数 [w,x,y,z]；缺少航向或重力时保持 null，不补造姿态。
  final List<double>? quaternion;

  /// 校准标记只认明确回执；accuracy/传感器存在不代表已校准。
  final bool accelerometerCalibrated;
  final bool gyroscopeCalibrated;
  final bool magnetometerCalibrated;

  /// 磁力计是否收到明确校准回执（保留旧 API）。
  bool get magnetometerTrustworthy => magnetometerCalibrated;

  /// 航向是否来自已确认校准的磁力计；未校准时只能作参考。
  bool get headingTrustworthy =>
      heading != null && calibration == MagnetometerCalibration.calibrated;

  /// 全空态：无任何传感器。
  static const DeviceOrientation unavailable = DeviceOrientation(
    heading: null,
    pitch: null,
    roll: null,
    hasCompass: false,
    hasImu: false,
  );

  @override
  String toString() =>
      'DeviceOrientation(head=$heading pitch=$pitch roll=$roll imu=$hasImu)';
}

/// 三维向量（传感器原始轴）。
class SensorVec {
  const SensorVec(this.x, this.y, this.z);
  final double x, y, z;
}

/// 由加速度计（重力）+ 磁力计向量解算姿态的纯函数（可离线单测）。
///
/// 约定（设备系，Android/Flutter 惯用）：
///   * 设备平放屏朝上：重力 ≈ (0, 0, +9.8)。
///   * pitch 抬头为正，roll 右倾为正，heading 自北顺时针。
/// 返回的 heading/pitch/roll 单位为度；mag 为 null 时仅返回 pitch/roll。
({double? heading, double pitch, double roll}) attitudeFromVectors({
  required SensorVec accel,
  required SensorVec? mag,
}) {
  final ax = accel.x;
  final ay = accel.y;
  final az = accel.z;
  final norm = math.sqrt(ax * ax + ay * ay + az * az);
  if (norm < 1e-3) {
    return (heading: mag == null ? null : 0.0, pitch: 0.0, roll: 0.0);
  }
  // 由重力向量求 pitch/roll。
  final pitch = math.atan2(-ax, math.sqrt(ay * ay + az * az)) * 180.0 / math.pi;
  final roll = math.atan2(ay, az) * 180.0 / math.pi;

  double? heading;
  if (mag != null) {
    // 倾斜补偿后的磁航向（Mahony 简化一阶）。
    final p = pitch * math.pi / 180.0;
    final r = roll * math.pi / 180.0;
    final cosP = math.cos(p);
    final sinP = math.sin(p);
    final cosR = math.cos(r);
    final sinR = math.sin(r);
    final bx = mag.x * cosP + mag.z * sinP;
    final by = mag.x * sinR * sinP + mag.y * cosR - mag.z * sinR * cosP;
    var hd = math.atan2(by, bx) * 180.0 / math.pi;
    hd = (hd + 360.0) % 360.0;
    heading = hd;
  }
  return (heading: heading, pitch: pitch, roll: roll);
}

/// 由真实 heading(az)/pitch/roll 解算 ENU 四元数 [w,x,y,z]。
/// 任何输入缺失即返回 null，不以零姿态冒充。
List<double>? quaternionFromAttitude({
  required double? heading,
  required double? pitch,
  required double? roll,
}) {
  if (heading == null || pitch == null || roll == null) return null;
  final yaw = heading * math.pi / 180;
  final p = -pitch * math.pi / 180;
  final r = -roll * math.pi / 180;
  final cy = math.cos(yaw / 2), sy = math.sin(yaw / 2);
  final cp = math.cos(p / 2), sp = math.sin(p / 2);
  final cr = math.cos(r / 2), sr = math.sin(r / 2);
  // qz(yaw) * qy(p) * qx(r)
  return <double>[
    cy * cp * cr + sy * sp * sr,
    cy * cp * sr - sy * sp * cr,
    cy * sp * cr + sy * cp * sr,
    sy * cp * cr - cy * sp * sr,
  ];
}

/// 姿态服务抽象：便于注入 fake 做 widget 测试。
abstract class OrientationService {
  Stream<DeviceOrientation> get stream;
  void dispose();
}

/// 基于 flutter_compass + sensors_plus 的真实实现。
class ImuOrientationService implements OrientationService {
  ImuOrientationService({
    Stream<MagnetometerCalibration>? calibrationStream,
    Stream<AccelerometerEvent>? accelerometerStream,
    Stream<GyroscopeEvent>? gyroscopeStream,
    Stream<MagnetometerEvent>? magnetometerStream,
    Stream<CompassEvent>? compassStream,
    DateTime Function()? clock,
    this.emitInterval = const Duration(milliseconds: 200),
  }) : _accelSource = accelerometerStream,
       _gyroSource = gyroscopeStream,
       _magSource = magnetometerStream,
       _compassSource = compassStream,
       _clock = clock ?? DateTime.now {
    _calibrationSub = calibrationStream?.listen((status) {
      _calibration = status;
      _magCalibrated = status == MagnetometerCalibration.calibrated;
      _requestEmit();
    });
    _start();
  }

  final _controller = StreamController<DeviceOrientation>.broadcast();
  StreamSubscription<MagnetometerCalibration>? _calibrationSub;
  StreamSubscription<CompassEvent>? _compassSub;
  StreamSubscription<AccelerometerEvent>? _accelSub;
  StreamSubscription<GyroscopeEvent>? _gyroSub;
  StreamSubscription<MagnetometerEvent>? _magSub;
  final Stream<AccelerometerEvent>? _accelSource;
  final Stream<GyroscopeEvent>? _gyroSource;
  final Stream<MagnetometerEvent>? _magSource;
  final Stream<CompassEvent>? _compassSource;
  final DateTime Function() _clock;
  final Duration emitInterval;
  Timer? _emitTimer;
  bool _dirty = false;
  bool _disposed = false;

  double? _heading;
  SensorVec? _accel;
  SensorVec? _gyro;
  SensorVec? _mag;
  DateTime? _timestamp;
  var _hasCompass = false;
  var _hasImu = false;
  var _calibration = MagnetometerCalibration.uncalibrated;
  var _accelCalibrated = false;
  var _gyroCalibrated = false;
  var _magCalibrated = false;

  @override
  Stream<DeviceOrientation> get stream => _controller.stream;

  /// 原生校准流程的明确回执入口；默认绝不自行升级为 calibrated。
  void setCalibration({
    bool accelerometer = false,
    bool gyroscope = false,
    bool magnetometer = false,
  }) {
    _accelCalibrated = accelerometer;
    _gyroCalibrated = gyroscope;
    _magCalibrated = magnetometer;
    _calibration = magnetometer
        ? MagnetometerCalibration.calibrated
        : MagnetometerCalibration.uncalibrated;
    _requestEmit();
  }

  void _sample(DateTime timestamp) {
    _timestamp = timestamp;
    _dirty = true;
    _requestEmit();
  }

  /// 所有传感器共享 5Hz 发射节流；只上报最后一份真实样本，不插值。
  void _requestEmit() {
    if (_disposed || !_dirty || _emitTimer != null) return;
    _emitTimer = Timer(emitInterval, () {
      _emitTimer = null;
      _emit();
    });
  }

  void _emit() {
    if (_disposed) return;
    _dirty = false;
    double? pitch;
    double? roll;
    if (_hasImu && _accel != null) {
      final a = attitudeFromVectors(accel: _accel!, mag: _mag);
      pitch = a.pitch;
      roll = a.roll;
      // 优先用磁力计+加速度解算航向；否则退化为罗盘。
      if (a.heading != null && _mag != null) {
        _heading = a.heading;
      }
    }
    final heading = _hasCompass ? _heading : (_mag != null ? _heading : null);
    _controller.add(
      DeviceOrientation(
        heading: heading,
        pitch: pitch,
        roll: roll,
        hasCompass: _hasCompass,
        hasImu: _hasImu,
        calibration: _calibration,
        timestamp: _timestamp,
        accel: _accel,
        gyro: _gyro,
        mag: _mag,
        quaternion: quaternionFromAttitude(
          heading: heading,
          pitch: pitch,
          roll: roll,
        ),
        accelerometerCalibrated: _accelCalibrated,
        gyroscopeCalibrated: _gyroCalibrated,
        magnetometerCalibrated: _magCalibrated,
      ),
    );
  }

  void _start() {
    try {
      _compassSub = (_compassSource ?? FlutterCompass.events)?.listen((e) {
        if (e.heading != null) {
          _hasCompass = true;
          _heading = (e.heading! + 360.0) % 360.0;
          _sample(_clock());
        }
      });
    } catch (_) {
      // 罗盘不可用：hasCompass 保持 false。
    }

    try {
      _accelSub = (_accelSource ?? accelerometerEventStream()).listen((e) {
        _hasImu = true;
        _accel = SensorVec(e.x, e.y, e.z);
        _sample(_clock());
      });
      _gyroSub = (_gyroSource ?? gyroscopeEventStream()).listen((e) {
        _hasImu = true;
        _gyro = SensorVec(e.x, e.y, e.z);
        _sample(_clock());
      });
      _magSub = (_magSource ?? magnetometerEventStream()).listen((e) {
        _mag = SensorVec(e.x, e.y, e.z);
        _sample(_clock());
      });
    } catch (_) {
      // IMU 不可用。
    }
  }

  @override
  void dispose() {
    if (_disposed) return;
    _disposed = true;
    _emitTimer?.cancel();
    _compassSub?.cancel();
    _accelSub?.cancel();
    _gyroSub?.cancel();
    _magSub?.cancel();
    _calibrationSub?.cancel();
    _controller.close();
  }
}
