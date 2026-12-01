import 'dart:async';

import 'package:flutter/foundation.dart';

import '../gnss/gnss_fix.dart';
import '../gnss/usb_gnss_controller.dart';
import '../models/satellite.dart';
import '../services/device_gateway_status_controller.dart';

/// 有效本站坐标的来源。优先级由 [StationController.sourcePriority] 明确排序。
enum StationSource { manual, usbGnss, systemLocation, desktopGateway }

/// 一次来源观测形成的不可变有效站址快照。
///
/// [observedAt] 是来源给出的 UTC 观测时刻；[monotonicDeadline] 是本机接受的
/// 同一观测的单调到期点，不随来源切换、页面重建或系统钟调整而续期。
@immutable
class StationSnapshot {
  const StationSnapshot({
    required this.station,
    required this.source,
    required this.observedAt,
    this.monotonicDeadline,
  });

  final Station station;
  final StationSource source;
  final DateTime observedAt;

  /// 本机单调时钟上的到期点；null 表示手填配置在用户变更前持续有效。
  final Duration? monotonicDeadline;

  double get lat => station.lat;
  double get lon => station.lon;
  double get alt => station.alt;

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is StationSnapshot &&
          other.station == station &&
          other.source == source &&
          other.observedAt == observedAt &&
          other.monotonicDeadline == monotonicDeadline;

  @override
  int get hashCode => Object.hash(
    station,
    source,
    observedAt,
    monotonicDeadline,
  );
}

/// 应用级有效测站仲裁器，供天空、指天与 AI 过境预测共同消费。
///
/// 优先级：手填 > 新鲜 USB GNSS > 新鲜系统定位 > 新鲜桌面网关。
/// 手填配置无 TTL；USB 10 秒、系统定位 30 秒、桌面网关 6 秒。每个来源独立
/// 保存自己的观测时间与本地单调期限，回退到较低优先级不会让旧 fix 续命。
class StationController extends ChangeNotifier {
  StationController({
    required UsbGnssController? usbGnss,
    required Station? Function() manualStationProvider,
    ChangeNotifier? manualStationNotifier,
    DeviceGatewayStatusController? desktopGateway,
    DateTime Function()? clock,
    Duration Function()? monotonicClock,
    Timer Function(Duration, void Function())? timerFactory,
    this.usbGnssTtl = StationController.usbGnssDefaultTtl,
    this.systemLocationTtl = StationController.systemLocationDefaultTtl,
    this.desktopGatewayTtl = StationController.desktopGatewayDefaultTtl,
  }) : _usbGnss = usbGnss,
       _manualStationProvider = manualStationProvider,
       _manualStationNotifier = manualStationNotifier,
       _desktopGateway = desktopGateway,
       _clock = clock ?? DateTime.now,
       _timerFactory =
           timerFactory ?? ((duration, callback) => Timer(duration, callback)) {
    _monotonicClock = monotonicClock ?? (() => _stopwatch.elapsed);
    _usbGnss?.addListener(_onUsbChanged);
    _manualStationNotifier?.addListener(_recompute);
    _desktopGateway?.addListener(_onDesktopChanged);
    _desktopStatus = desktopGateway?.rawStatus;
    _updateManualSnapshot();
    _updateUsbSnapshot();
    _updateDesktopSnapshot();
    _evaluateAndSchedule();
    _snapshotStream.add(_effective);
  }

  static const List<StationSource> sourcePriority = <StationSource>[
    StationSource.manual,
    StationSource.usbGnss,
    StationSource.systemLocation,
    StationSource.desktopGateway,
  ];

  static const Duration usbGnssDefaultTtl = Duration(seconds: 10);
  static const Duration systemLocationDefaultTtl = Duration(seconds: 30);
  static const Duration desktopGatewayDefaultTtl = Duration(seconds: 6);
  static const Duration _maxFutureSkew = Duration(seconds: 30);

  final UsbGnssController? _usbGnss;
  final Station? Function() _manualStationProvider;
  final ChangeNotifier? _manualStationNotifier;
  final DeviceGatewayStatusController? _desktopGateway;
  final DateTime Function() _clock;
  final Timer Function(Duration, void Function()) _timerFactory;
  final Duration usbGnssTtl;
  final Duration systemLocationTtl;
  final Duration desktopGatewayTtl;
  final Stopwatch _stopwatch = Stopwatch()..start();
  late final Duration Function() _monotonicClock;

  final StreamController<StationSnapshot?> _snapshotStream =
      StreamController<StationSnapshot?>.broadcast(sync: true);
  late final Stream<Station?> stationStream = _snapshotStream.stream.map(
    (StationSnapshot? snapshot) => snapshot?.station,
  );

  Timer? _expiryTimer;
  Station? _manualValue;
  bool _manualInitialized = false;
  StationSnapshot? _manualSnapshot;
  StationSnapshot? _usbSnapshot;
  String? _usbUtcTime;
  StationSnapshot? _systemSnapshot;
  Map<String, dynamic>? _desktopStatus;
  bool _desktopStale = false;
  bool _desktopAuthorizationExpired = false;
  StationSnapshot? _desktopSnapshot;
  StationSnapshot? _effective;

  /// 当前唯一有效快照；没有有效来源时为 null。
  StationSnapshot? get snapshot => _effective;

  /// 兼容既有几何消费者；必须与 [snapshot] 同源，不能直接读取未仲裁设置。
  Station? get station => _effective?.station;
  StationSource? get source => _effective?.source;
  bool get isAvailable => _effective != null;

  /// 带来源和观测时间的有效站址变化流。
  Stream<StationSnapshot?> get snapshotStream => _snapshotStream.stream;

  /// 系统定位入口；时间取自 [StationObservation] 或显式参数，缺失即拒绝。
  void updateSystemStation(Station? station, {DateTime? observedAt}) {
    final DateTime? at = observedAt ??
        (station is StationObservation ? station.observedAt : null);
    _systemSnapshot = _makeSnapshot(
      station,
      StationSource.systemLocation,
      at,
      systemLocationTtl,
    );
    _evaluateAndSchedule();
  }

  /// 定位服务停止、权限失效或显式断开时立即撤销系统来源。
  void clearSystemStation() => updateSystemStation(null);

  /// 网关状态入口；生产由 [DeviceGatewayStatusController] 通知驱动。
  /// 只接受带真实 `observed_at_utc` 的站址，拒绝用 `at_utc` 快照时间顶替。
  void updateDesktopGatewayStatus(
    Map<String, dynamic>? status, {
    bool stale = false,
    bool authorizationExpired = false,
  }) {
    _desktopStatus = status;
    _desktopStale = stale;
    _desktopAuthorizationExpired = authorizationExpired;
    _updateDesktopSnapshot();
    _evaluateAndSchedule();
  }

  void clearDesktopGateway() => updateDesktopGatewayStatus(null);

  /// 重新读取手填、USB 与网关来源；不刷新任何仍在有效期内的旧观测。
  void refresh() {
    _updateManualSnapshot();
    _updateUsbSnapshot();
    _updateDesktopSnapshot();
    _evaluateAndSchedule();
  }

  void _onUsbChanged() {
    _updateUsbSnapshot();
    _evaluateAndSchedule();
  }

  void _onDesktopChanged() {
    final gateway = _desktopGateway!;
    updateDesktopGatewayStatus(
      gateway.rawStatus,
      stale: gateway.stale,
      authorizationExpired: gateway.authorizationExpired,
    );
  }

  void _recompute() {
    _updateManualSnapshot();
    _evaluateAndSchedule();
  }

  void _updateManualSnapshot() {
    final Station? value = _manualStationProvider();
    if (_manualInitialized && value == _manualValue) return;
    _manualInitialized = true;
    _manualValue = value;
    _manualSnapshot = value == null || !_validStation(value.lat, value.lon, value.alt)
        ? null
        : StationSnapshot(
            station: value,
            source: StationSource.manual,
            observedAt: _clock().toUtc(),
          );
  }

  void _updateUsbSnapshot() {
    final fix = _usbGnss?.fix;
    if (fix?.hasFix != true) {
      _usbSnapshot = null;
      _usbUtcTime = null;
      return;
    }
    final current = fix!;
    final Station station = Station(
      lat: current.latitude!,
      lon: current.longitude!,
      alt: (current.altitudeM ?? 0) / 1000,
    );
    final String? utcTime = current.utcTime;
    final previous = _usbSnapshot;
    if (previous != null &&
        utcTime == _usbUtcTime &&
        previous.station == station) {
      if (!_isValid(previous)) _usbSnapshot = null;
      return;
    }
    _usbUtcTime = utcTime;
    _usbSnapshot = _makeSnapshot(
      station,
      StationSource.usbGnss,
      parseNmeaUtc(utcTime, _clock().toUtc()),
      usbGnssTtl,
    );
  }

  void _updateDesktopSnapshot() {
    final gateway = _desktopGateway;
    final Map<String, dynamic>? raw = _desktopStatus;
    if (raw == null ||
        _desktopStale ||
        _desktopAuthorizationExpired ||
        (gateway != null && (gateway.stale || gateway.authorizationExpired))) {
      _desktopSnapshot = null;
      return;
    }
    final Object? station = raw['station'];
    if (station is! Map) {
      _desktopSnapshot = null;
      return;
    }
    final Object? lat = station['lat_deg'];
    final Object? lon = station['lon_deg'];
    final Object? alt = station['alt_m'];
    final Station? coordinates = _validStation(lat, lon, alt)
        ? Station(
            lat: (lat! as num).toDouble(),
            lon: (lon! as num).toDouble(),
            // 桌面 `alt_m` 是米；Station.alt 是 km，和 USB GNSS 同样 /1000。
            alt: alt == null ? 0.0 : (alt as num).toDouble() / 1000.0,
          )
        : null;
    final DateTime? observedAt = DateTime.tryParse(
      '${station['observed_at_utc'] ?? ''}',
    )?.toUtc();
    final previous = _desktopSnapshot;
    if (previous != null &&
        previous.station == coordinates &&
        previous.observedAt == observedAt) {
      if (!_isValid(previous)) _desktopSnapshot = null;
      return;
    }
    _desktopSnapshot = _makeSnapshot(
      coordinates,
      StationSource.desktopGateway,
      observedAt,
      desktopGatewayTtl,
    );
  }

  StationSnapshot? _makeSnapshot(
    Station? station,
    StationSource source,
    DateTime? observedAt,
    Duration ttl,
  ) {
    if (station == null ||
        observedAt == null ||
        !_validStation(station.lat, station.lon, station.alt)) {
      return null;
    }
    final DateTime now = _clock().toUtc();
    final DateTime at = observedAt.toUtc();
    final Duration age = now.difference(at);
    if (age < -_maxFutureSkew || age >= ttl) return null;
    final Duration remaining = age > Duration.zero ? ttl - age : ttl;
    return StationSnapshot(
      station: station,
      source: source,
      observedAt: at,
      monotonicDeadline: _monotonicClock() + remaining,
    );
  }

  static bool _validStation(Object? lat, Object? lon, Object? alt) {
    if (lat is! num || lon is! num || alt != null && alt is! num) {
      return false;
    }
    final double latitude = lat.toDouble();
    final double longitude = lon.toDouble();
    final double altitude = alt == null ? 0.0 : (alt as num).toDouble();
    return latitude.isFinite &&
        longitude.isFinite &&
        altitude.isFinite &&
        latitude >= -90 &&
        latitude <= 90 &&
        longitude >= -180 &&
        longitude <= 180;
  }

  bool _isValid(StationSnapshot snapshot) {
    final Duration? deadline = snapshot.monotonicDeadline;
    return deadline == null || _monotonicClock() < deadline;
  }

  void _evaluateAndSchedule() {
    StationSnapshot? next;
    for (final StationSource source in sourcePriority) {
      final StationSnapshot? candidate = switch (source) {
        StationSource.manual => _manualSnapshot,
        StationSource.usbGnss => _usbSnapshot,
        StationSource.systemLocation => _systemSnapshot,
        StationSource.desktopGateway => _desktopSnapshot,
      };
      if (candidate != null && _isValid(candidate)) {
        next = candidate;
        break;
      }
    }
    if (_effective != next) {
      _effective = next;
      _snapshotStream.add(next);
      notifyListeners();
    }
    _scheduleExpiry();
  }

  void _scheduleExpiry() {
    _expiryTimer?.cancel();
    Duration? nearest;
    for (final StationSnapshot? candidate in <StationSnapshot?>[
      _manualSnapshot,
      _usbSnapshot,
      _systemSnapshot,
      _desktopSnapshot,
    ]) {
      final Duration? deadline = candidate?.monotonicDeadline;
      if (deadline == null) continue;
      final Duration remaining = deadline - _monotonicClock();
      if (remaining <= Duration.zero && !_isValid(candidate!)) continue;
      if (nearest == null || remaining < nearest) nearest = remaining;
    }
    if (nearest == null) {
      _expiryTimer = null;
      return;
    }
    _expiryTimer = _timerFactory(nearest, _evaluateAndSchedule);
  }

  @override
  void dispose() {
    _expiryTimer?.cancel();
    _usbGnss?.removeListener(_onUsbChanged);
    _manualStationNotifier?.removeListener(_recompute);
    _desktopGateway?.removeListener(_onDesktopChanged);
    unawaited(_snapshotStream.close());
    super.dispose();
  }
}
