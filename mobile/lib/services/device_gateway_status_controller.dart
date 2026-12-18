import 'dart:async';
import 'dart:ui';

import 'package:flutter/foundation.dart';

import '../l10n/gen/app_localizations.dart';
import 'device_gateway_client.dart';
import 'settings_service.dart';

enum DeviceGatewayHealth { online, warning, offline, unknown }

/// 应用级桌面状态快照：主界面与设置页共享同一份轮询和真值。
///
/// 控制器只读取 `/status`，不控制射频、不改站址，也不持久化 token。端点或凭据
/// 变化会使在途回执失效；自动失败保留旧快照并标记 stale，手动失败暴露 lastError。
class DeviceGatewayStatusController extends ChangeNotifier {
  DeviceGatewayStatusController({
    required SettingsService settings,
    DeviceGatewayClient Function(String host, int port)? clientBuilder,
    this.pollInterval = const Duration(seconds: 3),
    this.statusTtl = const Duration(seconds: 6),
    this.requestTimeout = const Duration(seconds: 8),
    DateTime Function()? clock,
    Duration Function()? monotonicClock,
  }) : _settings = settings,
       _clientBuilder =
           clientBuilder ??
           ((String host, int port) =>
               DeviceGatewayClient(host: host, port: port)),
       _clock = clock ?? DateTime.now {
    _monotonicClock = monotonicClock ?? (() => _stopwatch.elapsed);
    _configuration = _readConfiguration();
    _authorizationExpired = _settings.deviceGatewayAuthorizationInvalid;
    _localeCode = _settings.uiLocaleCode;
    _settings.addListener(_onSettingsChanged);
    _ensureTimer();
  }

  final SettingsService _settings;
  final DeviceGatewayClient Function(String host, int port) _clientBuilder;
  final Duration pollInterval;
  final Duration statusTtl;
  final Duration requestTimeout;
  final DateTime Function() _clock;
  final Stopwatch _stopwatch = Stopwatch()..start();
  late final Duration Function() _monotonicClock;

  Timer? _timer;
  Timer? _expiryTimer;
  Timer? _requestTimer;
  late ({String host, int port, String token, bool paired}) _configuration;
  late String _localeCode;
  Map<String, dynamic>? _rawStatus;
  Duration? _lastSuccessElapsed;
  bool _stale = false;
  bool _authorizationExpired = false;
  bool _busy = false;
  String? _lastError;
  int _generation = 0;
  int _nextRequestId = 0;
  int? _activeRequestId;
  bool _disposed = false;

  /// 最近一次成功快照；未成功时为 null。地图不可变，避免页面各自改写真值。
  Map<String, dynamic>? get rawStatus => _rawStatus;

  /// 主界面紧凑摘要，只消费 SDR/GNSS/缺项，不输出站址坐标或 token。
  String? get summary {
    final Map<String, dynamic>? raw = _rawStatus;
    if (raw == null) return null;
    return formatDeviceGatewayStatusSummary(
      raw,
      lookupAppLocalizations(Locale(_localeCode)),
      compact: true,
    );
  }

  bool get stale => _stale || _snapshotExpired;
  bool get busy => _busy;
  bool get authorizationExpired => _authorizationExpired;

  bool get _snapshotExpired {
    final Duration? lastSuccess = _lastSuccessElapsed;
    return _rawStatus != null &&
        lastSuccess != null &&
        _monotonicClock() - lastSuccess >= statusTtl;
  }

  bool _freshTimestamp(Object? value) {
    final DateTime? at = DateTime.tryParse('${value ?? ''}');
    if (at == null) return false;
    final Duration age = _clock().toUtc().difference(at.toUtc());
    return age <= statusTtl && age >= -const Duration(seconds: 30);
  }

  bool _freshStatus(Map<String, dynamic> data) {
    if (!_freshTimestamp(data['at_utc'])) return false;
    final Object? sdr = data['sdr'];
    if (sdr is Map<String, dynamic>) {
      if (sdr['connected'] == true &&
          !_freshTimestamp(sdr['last_update_utc'])) {
        return false;
      }
      if (sdr.containsKey('last_update_utc') &&
          sdr['last_update_utc'] != null &&
          !_freshTimestamp(sdr['last_update_utc'])) {
        return false;
      }
    }
    final Object? gnss = data['gnss'];
    if (gnss is Map<String, dynamic>) {
      if (gnss['fix'] == true && !_freshTimestamp(gnss['last_update_utc'])) {
        return false;
      }
      if (gnss.containsKey('last_update_utc') &&
          gnss['last_update_utc'] != null &&
          !_freshTimestamp(gnss['last_update_utc'])) {
        return false;
      }
    }
    return true;
  }

  void _scheduleExpiry() {
    _expiryTimer?.cancel();
    _expiryTimer = Timer(statusTtl, () {
      if (_disposed || _rawStatus == null) return;
      if (!_snapshotExpired) {
        _scheduleExpiry();
        return;
      }
      _stale = true;
      notifyListeners();
    });
  }

  DeviceGatewayHealth get health {
    if (authorizationExpired) return DeviceGatewayHealth.unknown;
    if (stale) return DeviceGatewayHealth.warning;
    final Map<String, dynamic>? raw = _rawStatus;
    if (raw == null) return DeviceGatewayHealth.unknown;
    final Object? sdr = raw['sdr'];
    final Object? gnss = raw['gnss'];
    if (sdr is! Map || gnss is! Map) return DeviceGatewayHealth.unknown;
    final Object? sdrConnected = sdr['connected'];
    final Object? gnssConnected = gnss['connected'];
    if (sdrConnected == false || gnssConnected == false) {
      return DeviceGatewayHealth.offline;
    }
    if (sdrConnected != true || gnssConnected != true) {
      return DeviceGatewayHealth.unknown;
    }
    if (sdr['stalled'] == true || gnss['fix'] == false) {
      return DeviceGatewayHealth.warning;
    }
    if (sdr['stalled'] == false && gnss['fix'] == true) {
      return DeviceGatewayHealth.online;
    }
    return DeviceGatewayHealth.unknown;
  }

  /// 最近一次手动刷新失败原因；自动刷新不会设置它。鉴权失效始终可见。
  String? get lastError => authorizationExpired
      ? lookupAppLocalizations(
          Locale(_localeCode),
        ).settingsGatewayAuthorizationExpired
      : _lastError;

  bool get _canRequest =>
      !authorizationExpired &&
      _configuration.paired &&
      _configuration.host.isNotEmpty &&
      _configuration.token.isNotEmpty;

  ({String host, int port, String token, bool paired}) _readConfiguration() => (
    host: _settings.controlHubHost.trim(),
    port: _settings.deviceGatewayPort,
    token: _settings.deviceGatewayToken,
    paired: _settings.deviceGatewayPaired,
  );

  void _onSettingsChanged() {
    if (_disposed) return;
    final ({String host, int port, String token, bool paired}) next =
        _readConfiguration();
    final bool nextAuthorizationExpired =
        _settings.deviceGatewayAuthorizationInvalid;
    final bool authorizationChanged =
        nextAuthorizationExpired != _authorizationExpired;
    _authorizationExpired = nextAuthorizationExpired;
    final bool localeChanged = _localeCode != _settings.uiLocaleCode;
    _localeCode = _settings.uiLocaleCode;
    if (next == _configuration && !authorizationChanged) {
      // summary 按当前 locale 计算，语言切换需要通知两个消费者重排摘要。
      if (localeChanged) notifyListeners();
      return;
    }

    _configuration = next;
    _generation += 1;
    _activeRequestId = null;
    _busy = false;
    _requestTimer?.cancel();
    _lastError = null;
    if (!_canRequest) {
      _stopTimer();
      _expiryTimer?.cancel();
      _rawStatus = null;
      _lastSuccessElapsed = null;
      _stale = false;
    } else {
      // 旧摘要仍可展示，但不能再冒充新端点/新凭据的实时状态。
      _expiryTimer?.cancel();
      _stale = true;
      _ensureTimer();
    }
    notifyListeners();
  }

  void _ensureTimer() {
    if (_disposed || _timer != null || !_canRequest) return;
    _timer = Timer.periodic(pollInterval, (_) {
      unawaited(refresh(automatic: true));
    });
  }

  void _stopTimer() {
    _timer?.cancel();
    _timer = null;
  }

  /// 读取一份权威快照。多个页面同时调用也由 busy 闸门保证不并发请求。
  Future<void> refresh({bool automatic = false}) async {
    if (_disposed || _busy) return;
    final AppLocalizations l10n = lookupAppLocalizations(Locale(_localeCode));
    if (authorizationExpired) {
      if (!automatic) {
        _lastError = null;
        notifyListeners();
      }
      return;
    }
    if (!_canRequest) {
      if (automatic) return;
      _lastError = _configuration.host.isEmpty
          ? l10n.settingsGatewayHostMissing
          : l10n.settingsGatewayNotPaired;
      notifyListeners();
      return;
    }

    final String host = _configuration.host;
    final int port = _configuration.port;
    final String token = _configuration.token;
    final int generation = _generation;
    final int requestId = ++_nextRequestId;
    _activeRequestId = requestId;
    _busy = true;
    _lastError = null;
    notifyListeners();
    _requestTimer?.cancel();
    _requestTimer = Timer(requestTimeout, () {
      if (_disposed ||
          generation != _generation ||
          requestId != _activeRequestId) {
        return;
      }
      _activeRequestId = null;
      _busy = false;
      _stale = true;
      _lastError = automatic ? null : '桌面状态请求超时';
      notifyListeners();
    });

    try {
      final Map<String, dynamic> data = await _clientBuilder(
        host,
        port,
      ).status(token);
      if (_disposed ||
          generation != _generation ||
          requestId != _activeRequestId) {
        return;
      }
      if (!_freshStatus(data)) {
        final Object? sdr = data['sdr'];
        final Object? gnss = data['gnss'];
        throw DeviceGatewayException(
          '状态快照源时间不新鲜或硬件数据时间缺失'
          '（源 ${data['at_utc']} / 本机 ${_clock().toUtc().toIso8601String()}'
          ' / SDR ${sdr is Map ? sdr['last_update_utc'] : '—'}'
          ' / GNSS ${gnss is Map ? gnss['last_update_utc'] : '—'}）',
        );
      }
      _rawStatus = Map<String, dynamic>.unmodifiable(data);
      _lastSuccessElapsed = _monotonicClock();
      _stale = false;
      _lastError = null;
      _scheduleExpiry();
    } catch (error) {
      if (_disposed ||
          generation != _generation ||
          requestId != _activeRequestId) {
        return;
      }
      if (error is DeviceGatewayException && error.status == 401) {
        _settings.invalidateDeviceGatewayAuthorization();
        return;
      }
      _expiryTimer?.cancel();
      _stale = true;
      _lastError = automatic
          ? null
          : error is DeviceGatewayException
          ? error.message
          : error.toString();
    } finally {
      if (!_disposed && requestId == _activeRequestId) {
        _requestTimer?.cancel();
        _activeRequestId = null;
        _busy = false;
        notifyListeners();
      }
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _stopTimer();
    _expiryTimer?.cancel();
    _requestTimer?.cancel();
    _settings.removeListener(_onSettingsChanged);
    _generation += 1;
    _activeRequestId = null;
    super.dispose();
  }
}

/// 桌面状态唯一格式化入口：完整设置页摘要与主界面紧凑摘要共用字段语义。
///
/// 完整格式保留站址并标注来源三态（gnss/manual/none）；紧凑格式只消费
/// SDR/GNSS/缺项。GNSS 状态块里的经纬度永不参与格式化。
String formatDeviceGatewayStatusSummary(
  Map<String, dynamic> data,
  AppLocalizations l10n, {
  bool compact = false,
}) {
  final String sdr = _sdrStatusText(data['sdr'], l10n, compact: compact);
  final String gnss = _gnssStatusText(data['gnss'], l10n, compact: compact);
  final Object? missingRaw = data['missing'];
  final List<String> missing = missingRaw is List
      ? missingRaw.map((Object? e) => e.toString()).toList()
      : const <String>[];
  final String missingText = missing.isEmpty ? '—' : missing.join(', ');
  if (compact) {
    final String base = 'SDR $sdr · GNSS $gnss';
    return missing.isEmpty
        ? base
        : '$base${l10n.settingsGatewayStatusCompactMissing(missingText)}';
  }

  String stationText = '—';
  final Object? station = data['station'];
  if (station is Map &&
      station['lat_deg'] is num &&
      station['lon_deg'] is num) {
    stationText =
        '${(station['lat_deg'] as num).toStringAsFixed(2)}, '
        '${(station['lon_deg'] as num).toStringAsFixed(2)}';
    // 与头显同一严格三态：只有网关明确说 gnss 才写「GNSS 定位」，
    // 手填/缺字段一律按来源未知，绝不把坐标读成定位结果。
    // `source_kind=gnss` 只说明坐标曾经来自 GNSS；此刻有没有定位看 gnss.fix，
    // 已知丢 fix 时必须降级——坐标是上一次解留下的。
    final Object? gnssBlock = data['gnss'];
    final Object? gnssFix = gnssBlock is Map ? gnssBlock['fix'] : null;
    final String source = switch (station['source_kind']) {
      'gnss' when gnssFix == false => l10n.settingsGatewayStationSourceGnssNoFix,
      'gnss' => l10n.settingsGatewayStationSourceGnss,
      'manual' => l10n.settingsGatewayStationSourceManual,
      _ => l10n.settingsGatewayStationSourceUnknown,
    };
    stationText = '$stationText · $source';
  }
  return l10n.settingsGatewayStatusSummary(stationText, sdr, gnss, missingText);
}

String _sdrStatusText(
  Object? raw,
  AppLocalizations l10n, {
  required bool compact,
}) {
  if (raw is! Map) return '—';
  final List<String> parts = <String>[];
  final Object? connected = raw['connected'];
  if (connected == true) {
    if (raw['stalled'] == true) {
      parts.add(l10n.settingsGatewaySdrStalled);
    } else if (raw['stalled'] == false) {
      parts.add(l10n.settingsGatewayOnline);
    } else {
      parts.add('—');
    }
  } else if (connected == false) {
    parts.add(l10n.settingsGatewayOffline);
  } else {
    parts.add('—');
  }
  if (compact) return parts.join(' · ');

  parts.add(l10n.settingsGatewaySdrDevice(_statusText(raw['device'])));
  // 读停顿要能核对「停了多久」：只给更新时刻，手机上还得自己做减法。
  // 负数=权威端时钟回拨：不猜秒数，但**也不许藏**——桌面/头显两端都会写明
  // 「时钟回拨」，手机端静默吞掉是跨端信息不一致（异常要可见）。
  final Object? dataAge = raw['data_age_s'];
  if (dataAge is num && dataAge.isFinite) {
    parts.add(
      dataAge < 0
          ? l10n.settingsGatewayAgeNegative
          : _statusAge(
              dataAge,
              l10n.settingsGatewaySdrDataAge,
              l10n.settingsGatewaySdrDataAgeMinutes,
            ),
    );
  }
  final Object? endpoint = raw['rtl_tcp'];
  if (endpoint is Map &&
      endpoint['host'] is String &&
      endpoint['port'] is num) {
    parts.add('rtl_tcp ${endpoint['host']}:${endpoint['port']}');
  } else if (raw.containsKey('rtl_tcp')) {
    parts.add('rtl_tcp —');
  }

  final Object? reconnect = raw['reconnect'];
  if (reconnect is Map && reconnect['enabled'] == true) {
    final Object? stopped = reconnect['stopped_reason'];
    if (stopped is String && stopped.trim().isNotEmpty) {
      // 重连已经停了：还写「第 N/M 次」会让人以为它还在试，必须说停与停的原因。
      parts.add(l10n.settingsGatewaySdrReconnectStopped(stopped.trim()));
    } else {
      final Object? maxAttempts = reconnect['max_attempts'];
      final String reconnectText = maxAttempts is num && maxAttempts == 0
          ? l10n.settingsGatewaySdrReconnectUnlimited(
              _statusNumber(reconnect['attempts']),
            )
          : l10n.settingsGatewaySdrReconnect(
              _statusNumber(reconnect['attempts']),
              _statusNumber(maxAttempts),
            );
      parts.add(reconnectText);
      if (connected == false) {
        parts.add(
          l10n.settingsGatewaySdrRetry(
            _statusNumber(reconnect['next_retry_in_s'], digits: 1),
          ),
        );
      }
    }
    // 最近一次重连失败的原因：只报「第 N 次」等于让用户猜为什么一直连不上
    // （桌面一句话版与头显摘要同口径：截断到 80 字符、保留开头）。
    final Object? lastError = reconnect['last_error'];
    if (lastError is String && lastError.trim().isNotEmpty) {
      parts.add(l10n.settingsGatewaySdrLastError(_clipReason(lastError.trim())));
    }
  }
  parts.add(l10n.settingsGatewayUpdated(_statusUtc(raw['last_update_utc'])));

  final Object? active = raw['lease_active'];
  String leaseText;
  if (active == true) {
    final Object? lease = raw['lease'];
    final String holder = lease is Map
        ? ('${lease['name'] ?? ''}'.trim().isNotEmpty
              ? '${lease['name']}'.trim()
              : '${lease['role'] ?? ''}'.trim())
        : '';
    leaseText = l10n.settingsGatewayLeaseHeld(holder.isEmpty ? '—' : holder);
  } else if (active == false) {
    leaseText = l10n.settingsGatewayLeaseFree;
  } else {
    leaseText = '—';
  }
  parts.add(leaseText);

  final String reason = _statusReason(raw);
  if (reason.isNotEmpty) parts.add(l10n.settingsGatewayReason(reason));
  return parts.join(' · ');
}

String _gnssStatusText(
  Object? raw,
  AppLocalizations l10n, {
  required bool compact,
}) {
  if (raw is! Map) return '—';
  final List<String> parts = <String>[];
  final Object? connected = raw['connected'];
  if (connected == true) {
    final Object? fix = raw['fix'];
    if (fix == true) {
      parts.add(l10n.settingsGatewayGnssFix);
    } else if (fix == false) {
      parts.add(l10n.settingsGatewayGnssWaitingFix);
    } else {
      parts.add(l10n.settingsGatewayGnssFixUnknown);
    }
  } else if (connected == false) {
    parts.add(l10n.settingsGatewayOffline);
  } else {
    parts.add('—');
  }
  // 「未连接」有两种真相：真的没连（插线/换口）与口开着却收不到数据（查波特率）。
  // 权威端把后者放在 port_error；桌面状态面板与桌面一句话版都已据此细分，手机
  // 不许再混成一句「离线」——否则用户会去拔一根其实插着的线。
  final Object? portErrorRaw = raw['port_error'];
  final String portError =
      portErrorRaw is String ? portErrorRaw.trim() : '';
  final bool portOpenNoData = portError.isNotEmpty && connected != true;
  if (portOpenNoData) {
    parts.add(l10n.settingsGatewayGnssPortOpenNoData);
  }
  if (compact) return parts.join(' · ');

  parts.add(l10n.settingsGatewayGnssPort(_statusText(raw['port'])));
  parts.add(
    l10n.settingsGatewayGnssSatellites(_statusSatellites(raw['satellites'])),
  );
  parts.add(l10n.settingsGatewayGnssHdop(_statusHdop(raw['hdop'])));
  // 天线开路/短路是「连着却等不到定位」的常见真因；unknown 不占位。
  final String? antennaText = switch (raw['antenna']) {
    'open' => l10n.settingsGatewayGnssAntennaOpen,
    'short' => l10n.settingsGatewayGnssAntennaShort,
    'ok' => l10n.settingsGatewayGnssAntennaOk,
    _ => null,
  };
  if (antennaText != null) parts.add(antennaText);
  // 时基：GNSS 授时还是本机时钟——决定站址/过境/多普勒的时间轴可信度。
  // 字段缺失不写；认不出的值写「—」，不猜成「已授时」。
  final String? timeSourceText = switch (raw['time_source']) {
    'pps' => l10n.settingsGatewayTimeSourcePps,
    'nmea' => l10n.settingsGatewayTimeSourceNmea,
    // 旧口径别名（gnss_timestamps 文档里 gnss=nmea、system=none）。
    'gnss' => l10n.settingsGatewayTimeSourceNmea,
    'ntp' => l10n.settingsGatewayTimeSourceNtp,
    'none' || 'system' => l10n.settingsGatewayTimeSourceNone,
    'unknown' => l10n.settingsGatewayTimeSourceUnknown,
    _ => null,
  };
  if (timeSourceText != null) parts.add(timeSourceText);
  // 「已定位」要带年龄：串口还连着但不再出 NMEA 时，旧解会一直被读成已定位。
  // 负数=权威端时钟回拨：与桌面/头显同口径，写明「时钟回拨」而不是藏起来。
  final Object? fixAge = raw['fix_age_s'];
  if (fixAge is num && fixAge.isFinite) {
    parts.add(
      fixAge < 0
          ? l10n.settingsGatewayAgeNegative
          : _statusAge(
              fixAge,
              l10n.settingsGatewayGnssFixAge,
              l10n.settingsGatewayGnssFixAgeMinutes,
            ),
    );
  }
  parts.add(l10n.settingsGatewayUpdated(_statusUtc(raw['last_update_utc'])));
  final String reason = _statusReason(raw);
  if (reason.isNotEmpty) parts.add(l10n.settingsGatewayReason(reason));
  // 原因原文照登（不翻译也不截断）：它点名了端口与等待窗口，是唯一能照做的线索。
  if (portOpenNoData) parts.add(portError);
  return parts.join(' · ');
}

String _statusText(Object? raw) =>
    raw is String && raw.trim().isNotEmpty ? raw.trim() : '—';

/// 原因原文截断：保留开头（用户能认出是权限拒绝还是打开超时），
/// 与桌面一句话版/头显摘要同一 80 字符口径。
String _clipReason(String text) =>
    text.length > 80 ? '${text.substring(0, 79)}…' : text;

String _statusNumber(Object? raw, {int digits = 0}) {
  if (raw is! num || !raw.isFinite) return '—';
  return digits == 0 ? raw.toInt().toString() : raw.toStringAsFixed(digits);
}

/// 卫星数是计数：小数（上游塞错字段）/负数/非有限一律「—」。
/// 不 `toInt()` 截断——3.7 截成 3 会捏造一个不存在的读数。
String _statusSatellites(Object? raw) {
  if (raw is! num ||
      !raw.isFinite ||
      raw < 0 ||
      raw != raw.roundToDouble()) {
    return '—';
  }
  return raw.toInt().toString();
}

/// HDOP 定义域 (0, +∞)：0/负数/NaN/Inf 是坏读数，写「—」而不是照抄。
String _statusHdop(Object? raw) {
  if (raw is! num || !raw.isFinite || raw <= 0) return '—';
  return raw.toStringAsFixed(2);
}

/// 秒数：保留能看见的精度但去掉无意义的尾零（6.00 → 6、0.25 → 0.25），
/// 与头显 `decimalText` 同一读感；不把 6 秒写成 6.0 秒。
String _statusSeconds(num value) {
  final String text = value.toStringAsFixed(2);
  if (!text.contains('.')) return text;
  return text.replaceFirst(RegExp(r'\.?0+$'), '');
}

/// 年龄文案：<60 s 写秒（保留真实精度），≥60 s 换分钟（向下取整，119 s 仍是
/// 「1 分钟」）。取整口径与桌面 `link_status_text._age_segment`、头显
/// `StationFormat.fixAgeText` 一致——三端看到的是同一个数，不各自四舍五入。
String _statusAge(
  num seconds,
  String Function(String) secondsText,
  String Function(String) minutesText,
) {
  if (seconds >= 60) return minutesText('${seconds ~/ 60}');
  return secondsText(_statusSeconds(seconds));
}

/// 过境 TLE 龄：只转述网关给的 `tle_age_hours`（返回条目里最旧一条 TLE 历元
/// 距今多久）。null = 老网关没给或不是有限数——不编年龄；负数是历元在未来，
/// 属时钟可疑，照实说而不是夹成 0。
String? formatTleAge(Object? raw, AppLocalizations l10n) {
  if (raw is! num || !raw.isFinite) return null;
  final double hours = raw.toDouble();
  if (hours < 0) return l10n.settingsGatewayPassesTleFuture;
  final int minutes = (hours * 60).round();
  if (minutes < 60) {
    return l10n.settingsGatewayPassesTleMinutes('$minutes');
  }
  return l10n.settingsGatewayPassesTleHours(hours.toStringAsFixed(1));
}

/// 过境列表的筛选口径（回执 `hours`/`min_alt_deg`）：两项都没有返回 null。
///
/// 不写口径，读者会把「没列出来」当成「天上没有」——其实可能只是低于
/// 最低仰角或被窗口截掉。缺字段就不写，不替网关编口径。
String? formatPassCriteria(
  Object? hours,
  Object? minAltDeg,
  AppLocalizations l10n,
) {
  final List<String> parts = <String>[];
  if (hours is num && hours.isFinite && hours > 0) {
    parts.add(l10n.settingsGatewayPassesWindow(_statusSeconds(hours)));
  }
  if (minAltDeg is num && minAltDeg.isFinite) {
    parts.add(l10n.settingsGatewayPassesMinAlt(_statusSeconds(minAltDeg)));
  }
  return parts.isEmpty ? null : parts.join(' · ');
}

String _statusReason(Map<Object?, Object?> raw) {  for (final Object? value in <Object?>[
    raw['last_read_reason'],
    raw['reason'],
  ]) {
    if (value is String && value.trim().isNotEmpty) return value.trim();
  }
  return '';
}

String _statusUtc(Object? raw) {
  if (raw is! String || raw.trim().isEmpty) return '—';
  final DateTime? dt = DateTime.tryParse(raw);
  if (dt == null) return raw;
  final DateTime utc = dt.toUtc();
  String two(int v) => v.toString().padLeft(2, '0');
  return '${two(utc.hour)}:${two(utc.minute)}:${two(utc.second)}Z';
}
