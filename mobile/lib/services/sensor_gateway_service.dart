import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';

import 'device_gateway_client.dart';
import 'orientation_service.dart';
import 'settings_service.dart';

enum SensorGatewayStatus { unpaired, pairing, paired, uploading, retrying }

/// 配对与持续上报入口。仅转发 OrientationService 的真实样本；未配对不联网。
class SensorGatewayService extends ChangeNotifier {
  SensorGatewayService({
    required SettingsService settings,
    required this.orientation,
    DeviceGatewayClient Function(String baseUrl)? clientFactory,
    Duration Function()? retryDelay,
    this.deviceName = 'Android 手机',
  }) : _settings = settings,
       _clientFactory =
           clientFactory ??
           ((String baseUrl) => DeviceGatewayClient(baseUrl: baseUrl)) {
    _retryDelay = retryDelay ?? _defaultRetryDelay;
  }

  final SettingsService _settings;
  final OrientationService orientation;
  final DeviceGatewayClient Function(String baseUrl) _clientFactory;
  late final Duration Function() _retryDelay;
  final String deviceName;

  StreamSubscription<DeviceOrientation>? _orientationSub;
  Timer? _retryTimer;
  bool _started = false;
  bool _disposed = false;
  bool _uploading = false;
  int _generation = 0;
  int _attempt = 0;
  String _lastConnectionKey = '';
  DeviceGatewayClient? _client;

  SensorGatewayStatus _status = SensorGatewayStatus.unpaired;
  String? _error;
  SensorGatewayStatus get status => _status;
  String? get error => _error;
  bool get isPaired =>
      _settings.deviceGatewayToken.isNotEmpty &&
      _settings.deviceGatewayDeviceId.isNotEmpty;

  Duration _defaultRetryDelay() {
    final attempt = math.min(_attempt, 5);
    return Duration(seconds: 1 << attempt);
  }

  /// 应用外壳启动时调用；重复调用无副作用。
  void start() {
    if (_started || _disposed) return;
    _started = true;
    _settings.addListener(_onSettingsChanged);
    _orientationSub = orientation.stream.listen(
      _onSample,
      onError: (Object _) => _fail('姿态传感器不可用'),
    );
    _syncConnection();
  }

  void _onSettingsChanged() {
    if (_disposed) return;
    _syncConnection();
    notifyListeners();
  }

  void _syncConnection() {
    final valid = _settings.deviceGatewayBaseUrl.trim().isNotEmpty;
    if (!isPaired || !valid) {
      _generation++;
      _retryTimer?.cancel();
      _retryTimer = null;
      _client = null;
      _attempt = 0;
      _lastConnectionKey = '';
      _setState(SensorGatewayStatus.unpaired, error: null);
      return;
    }
    final key =
        '${_settings.deviceGatewayBaseUrl}\u0000'
        '${_settings.deviceGatewayDeviceId}\u0000'
        '${_settings.deviceGatewayRole}';
    if (key == _lastConnectionKey) return;
    _lastConnectionKey = key;
    _generation++;
    _retryTimer?.cancel();
    _retryTimer = null;
    _client = null;
    _attempt = 0;
    try {
      _client = _clientFactory(_settings.deviceGatewayBaseUrl);
      _setState(SensorGatewayStatus.paired, error: null);
    } on DeviceGatewayException catch (e) {
      _setState(SensorGatewayStatus.retrying, error: e.message);
    }
  }

  Future<void> pair(String code) async {
    if (_disposed) return;
    final base = _settings.deviceGatewayBaseUrl.trim();
    final role = _settings.deviceGatewayRole;
    if (code.trim().isEmpty) {
      _setState(SensorGatewayStatus.retrying, error: '请输入配对码');
      return;
    }
    if (base.isEmpty) {
      _setState(SensorGatewayStatus.retrying, error: '请先填写电脑网关地址');
      return;
    }
    final generation = ++_generation;
    _retryTimer?.cancel();
    _retryTimer = null;
    _setState(SensorGatewayStatus.pairing, error: null);
    try {
      final client = _clientFactory(base);
      final result = await client.pair(
        code: code.trim(),
        deviceName: deviceName,
        role: role,
      );
      if (_disposed || generation != _generation) return;
      // 配对成功后原子更新三项；token 由 SettingsService 写入安全存储。
      _settings.setDeviceGatewayCredentials(
        token: result.token,
        deviceId: result.deviceId,
      );
      _attempt = 0;
      _setState(SensorGatewayStatus.paired, error: null);
    } on DeviceGatewayException catch (e) {
      if (_disposed || generation != _generation) return;
      if (e.requiresRepair) _settings.clearDeviceGatewayCredentials();
      _setState(SensorGatewayStatus.retrying, error: e.message);
    }
  }

  Future<void> _onSample(DeviceOrientation sample) async {
    if (_disposed ||
        !isPaired ||
        _uploading ||
        _client == null ||
        _status == SensorGatewayStatus.pairing ||
        _status == SensorGatewayStatus.retrying) {
      return;
    }
    final timestamp = sample.timestamp;
    if (timestamp == null) return;
    final imu = imuEnvelope(sample, _settings.deviceGatewayDeviceId);
    _uploading = true;
    final client = _client!;
    final token = _settings.deviceGatewayToken;
    final generation = _generation;
    try {
      await client.sendImu(imu, token: token);
      if (_disposed || generation != _generation) return;
      _attempt = 0;
      _setState(SensorGatewayStatus.uploading, error: null);
      final quaternion = sample.quaternion;
      // 没有真实航向/重力解算结果时只发 IMU，不伪造位姿。
      if (quaternion != null && sample.pitch != null && sample.roll != null) {
        await client.sendPose(
          poseEnvelope(sample, _settings.deviceGatewayDeviceId),
          token: token,
        );
        if (_disposed || generation != _generation) return;
      }
    } on DeviceGatewayException catch (e) {
      if (_disposed || generation != _generation) return;
      if (e.requiresRepair) {
        _settings.clearDeviceGatewayCredentials();
        _syncConnection();
        return;
      }
      _scheduleRetry(e);
    } finally {
      _uploading = false;
    }
  }

  void _scheduleRetry(DeviceGatewayException e) {
    _attempt++;
    _setState(SensorGatewayStatus.retrying, error: e.message);
    _retryTimer?.cancel();
    final delay = _retryDelay();
    final generation = _generation;
    _retryTimer = Timer(delay, () {
      if (_disposed || generation != _generation) return;
      _retryTimer = null;
      if (!isPaired) return;
      try {
        _client = _clientFactory(_settings.deviceGatewayBaseUrl);
        _setState(SensorGatewayStatus.paired, error: null);
        // 不补发旧样本；等下一次真实 OrientationService 事件。
      } on DeviceGatewayException catch (error) {
        _scheduleRetry(error);
      }
    });
  }

  void _fail(String message) {
    _setState(SensorGatewayStatus.retrying, error: message);
    _scheduleRetry(
      DeviceGatewayException(GatewayErrorKind.disconnected, message),
    );
  }

  void _setState(SensorGatewayStatus status, {required String? error}) {
    if (_status == status && _error == error) return;
    _status = status;
    _error = error;
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    if (_disposed) return;
    _disposed = true;
    _generation++;
    _orientationSub?.cancel();
    _retryTimer?.cancel();
    _settings.removeListener(_onSettingsChanged);
    super.dispose();
  }
}

Map<String, Object?> imuEnvelope(DeviceOrientation sample, String deviceId) =>
    <String, Object?>{
      'schema': 'mbdsdr.sensor-imu/1',
      'device_id': deviceId,
      'timestamp': sample.timestamp!.millisecondsSinceEpoch / 1000.0,
      'accel': _vector(sample.accel),
      'gyro': _vector(sample.gyro),
      'mag': _vector(sample.mag),
      'axis_frame': 'android_device',
      'calibration': <String, bool>{
        'accelerometer': sample.accelerometerCalibrated,
        'gyroscope': sample.gyroscopeCalibrated,
        'magnetometer': sample.magnetometerCalibrated,
      },
    };

Map<String, Object?> poseEnvelope(DeviceOrientation sample, String deviceId) =>
    <String, Object?>{
      'schema': 'mbdsdr.sensor-pose/1',
      'device_id': deviceId,
      'timestamp': sample.timestamp!.millisecondsSinceEpoch / 1000.0,
      'quaternion': sample.quaternion,
      'axis_frame': 'android_device',
      'world_frame': 'enu',
      'position_enu': null,
      'magnetic_declination_deg': null,
      'calibration': <String, bool>{
        'accelerometer': sample.accelerometerCalibrated,
        'gyroscope': sample.gyroscopeCalibrated,
        'magnetometer': sample.magnetometerCalibrated,
      },
    };

List<double>? _vector(SensorVec? v) =>
    v == null ? null : <double>[v.x, v.y, v.z];
