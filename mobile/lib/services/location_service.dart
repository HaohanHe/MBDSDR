import 'dart:async';

import 'package:geolocator/geolocator.dart';

import 'package:mbdsdr_mobile/models/satellite.dart';

/// 定位服务状态。
enum LocationStatus {
  /// 正在取第一次定位（尚不知道服务/权限状态，不得说成「未开启」）。
  locating,

  /// 系统定位服务关闭。
  disabled,

  /// 权限被拒绝（可再次请求）。
  denied,

  /// 权限被永久拒绝（只能引导用户去系统设置）。
  deniedForever,

  /// 服务与权限都正常，但这一次拿不到位置（超时/无可用 fix）。
  unavailable,

  /// 可用。
  available,
}

/// 定位服务抽象：便于 SkyController 注入 fake 做 widget 测试。
///
/// 实现必须诚实——无权限/服务关闭时不伪造坐标。
abstract class LocationService {
  /// 当前状态。
  LocationStatus get status;

  /// 最近一次定位到的测站；不可用为 null。
  Station? get station;

  /// 位置流（持续更新）；实际实现发布带 `Position.timestamp` 的
  /// [StationObservation]，消费端不得用事件到达时间替代观测时间。
  Stream<Station> get stationStream;

  /// 定位服务停止、权限失效或流错误时立即通知共享站址仲裁器撤销系统来源。
  Stream<void> get stationUnavailableStream => const Stream<void>.empty();

  /// 检查服务、请求权限并取一次当前位置。返回更新后的状态。
  Future<LocationStatus> resolve();

  /// 打开系统定位设置页（用户永久拒绝后引导用）。
  Future<void> openSettings();

  /// 释放订阅。
  void dispose();
}

/// 基于 geolocator 的真实定位实现。
class GeolocatorLocationService implements LocationService {
  GeolocatorLocationService({
    this.desiredAccuracy = LocationAccuracy.medium,
  });

  final LocationAccuracy desiredAccuracy;
  StreamSubscription<Position>? _sub;
  final _controller = StreamController<Station>.broadcast();
  final _unavailableController = StreamController<void>.broadcast();

  LocationStatus _status = LocationStatus.locating;
  Station? _station;

  /// 单次取点超时。室内/模拟器可能长时间没有 fix；超时后回退到上次已知
  /// 位置，两者都没有就如实报「暂时拿不到位置」，不把超时说成没权限。
  static const Duration _fixTimeout = Duration(seconds: 20);

  @override
  LocationStatus get status => _status;

  @override
  Station? get station => _station;

  @override
  Stream<Station> get stationStream => _controller.stream;

  @override
  Stream<void> get stationUnavailableStream => _unavailableController.stream;

  @override
  Future<LocationStatus> resolve() async {
    final serviceEnabled = await Geolocator.isLocationServiceEnabled();
    if (!serviceEnabled) {
      _publishUnavailable(LocationStatus.disabled);
      return _status;
    }

    var perm = await Geolocator.checkPermission();
    if (perm == LocationPermission.denied) {
      perm = await Geolocator.requestPermission();
    }
    if (perm == LocationPermission.denied) {
      _publishUnavailable(LocationStatus.denied);
      return _status;
    }
    if (perm == LocationPermission.deniedForever) {
      _publishUnavailable(LocationStatus.deniedForever);
      return _status;
    }

    try {
      Position? pos;
      try {
        pos = await Geolocator.getCurrentPosition(
          locationSettings: LocationSettings(
            accuracy: desiredAccuracy,
            timeLimit: _fixTimeout,
          ),
        );
      } on TimeoutException {
        // 超时不算没权限：先试上次已知位置，再决定状态。
        pos = await Geolocator.getLastKnownPosition();
      }
      if (pos == null) {
        _publishUnavailable(LocationStatus.unavailable);
        return _status;
      }
      _publishPosition(pos);
      _status = LocationStatus.available;
      _sub ??= Geolocator.getPositionStream(
        locationSettings: LocationSettings(accuracy: desiredAccuracy),
      ).listen(
        _publishPosition,
        onError: (Object _) => _publishUnavailable(LocationStatus.unavailable),
      );
    } catch (_) {
      _publishUnavailable(LocationStatus.unavailable);
    }
    return _status;
  }

  void _publishPosition(Position position) {
    final StationObservation observation = _toStation(position);
    _station = observation;
    _status = LocationStatus.available;
    _controller.add(observation);
  }

  void _publishUnavailable(LocationStatus status) {
    _station = null;
    _status = status;
    _unavailableController.add(null);
  }

  static StationObservation _toStation(Position p) => StationObservation(
        lat: p.latitude,
        lon: p.longitude,
        alt: (p.altitude / 1000.0).clamp(0.0, 10.0),
        observedAt: p.timestamp,
      );

  @override
  Future<void> openSettings() => Geolocator.openAppSettings();

  @override
  void dispose() {
    _sub?.cancel();
    unawaited(_controller.close());
    unawaited(_unavailableController.close());
  }
}
