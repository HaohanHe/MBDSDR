import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import 'package:mbdsdr_mobile/app/tokens.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/remote_sky.dart';
import 'package:mbdsdr_mobile/services/device_gateway_client.dart';
import 'package:mbdsdr_mobile/services/device_gateway_copy.dart';
import 'package:mbdsdr_mobile/services/device_gateway_status_controller.dart';
import 'package:mbdsdr_mobile/services/pass_alert_notifier.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';
import 'package:mbdsdr_mobile/widgets/desktop_hardware_status_line.dart';
import 'package:mbdsdr_mobile/widgets/empty_state.dart';
import 'package:mbdsdr_mobile/widgets/haptics.dart';

/// P2-06 手机远程天空：只读 GET /sky，不控制射频、不提交位姿、不上传录音。
class RemoteSkyPage extends StatefulWidget {
  const RemoteSkyPage({
    super.key,
    @visibleForTesting this.client,
    @visibleForTesting this.clientBuilder,
    @visibleForTesting this.passAlerts,
    this.onOpenSettings,
  });

  final DeviceGatewayClient? client;
  final DeviceGatewayClient Function(String host, int port)? clientBuilder;

  /// 系统过境提醒；测试注入 fake，生产用本地通知实现。
  final PassAlertNotifier? passAlerts;

  /// 未配对空态的「去设置」：先退出本页，再由外壳切到设置页并滚到多设备网关分区。
  final VoidCallback? onOpenSettings;

  @override
  State<RemoteSkyPage> createState() => _RemoteSkyPageState();
}

class _RemoteSkyPageState extends State<RemoteSkyPage>
    with WidgetsBindingObserver {
  late final SettingsService _settings;
  DeviceGatewayClient? _client;
  Timer? _timer;
  Timer? _conditionsTimer;
  Timer? _passesTimer;
  Timer? _proactiveTimer;
  int _generation = 0;
  bool _loading = false;
  bool _conditionsLoading = false;
  bool _conditionsFailed = false;
  bool _passesLoading = false;
  bool _passesFailed = false;
  bool _proactiveLoading = false;
  bool _proactiveFailed = false;
  bool _configured = false;
  Object? _error;
  RemoteSkySnapshot? _snapshot;

  /// 最近一次成功拿到 `/sky` 的本机时刻（只用于「未联网·上次结果」标注）。
  DateTime? _lastSkyOkLocal;

  /// 最近一次成功拿到 `/passes` 的本机时刻；与天空分开记。
  DateTime? _lastPassesOkLocal;

  /// 最近一次成功拿到 `/panorama` 的本机时刻；与天空/过境分开记。
  DateTime? _lastConditionsOkLocal;
  Map<String, dynamic>? _conditions;
  Map<String, dynamic>? _passes;
  Map<String, dynamic>? _proactive;
  DateTime? _lastProactiveOkLocal;
  String _configurationKey = '';
  PassAlertNotifier? _passAlerts;

  /// 已经为哪一次过境（rise_unix 取整）发过系统提醒；同一过境只提醒一次。
  int? _alertedRiseUnix;

  /// 已经为哪一次过境预约了「窗口起点」系统提醒；应用关闭也由系统闹钟触发。
  int? _scheduledRiseUnix;

  /// 系统提醒不可用时为 true（插件缺失或授权被拒），页面据此如实提示。
  bool _alertUnavailable = false;

  static const int _passAlertId = 4101;
  static const Duration _passAlertWindow = Duration(minutes: 30);

  @override
  void initState() {
    super.initState();
    _passAlerts = widget.passAlerts ?? LocalPassAlertNotifier();
    WidgetsBinding.instance.addObserver(this);
    _timer = Timer.periodic(const Duration(seconds: 3), (_) => _refresh());
    // 天气/观星指数变化慢，且 /panorama 可能现采网络数据：60 秒足够。
    _conditionsTimer = Timer.periodic(
      const Duration(seconds: 60),
      (_) => _refreshConditions(),
    );
    // 过境预报由桌面按本地 TLE 现算；1 分钟刷新足够，且避免高频读盘。
    _passesTimer = Timer.periodic(
      const Duration(seconds: 60),
      (_) => _refreshPasses(),
    );
    // 桌面主动值守（只读建议，过境窗口 15 分钟）：30 秒刷新足够。
    _proactiveTimer = Timer.periodic(
      const Duration(seconds: 30),
      (_) => _refreshProactive(),
    );
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_configured) return;
    _configured = true;
    _settings = context.read<SettingsService>();
    _settings.addListener(_onSettingsChanged);
    _configureClient();
    unawaited(_refresh());
    unawaited(_refreshConditions());
    unawaited(_refreshPasses());
    unawaited(_refreshProactive());
  }

  void _onSettingsChanged() {
    _configureClient();
    unawaited(_refresh());
    unawaited(_refreshConditions());
    unawaited(_refreshPasses());
    unawaited(_refreshProactive());
    unawaited(_syncPassAlert());
  }

  void _configureClient() {
    final String key =
        '${_settings.controlHubHost}|'
        '${_settings.deviceGatewayPort}|'
        '${_settings.deviceGatewayToken}|'
        '${_settings.deviceGatewayPaired}';
    if (key == _configurationKey) return;
    _configurationKey = key;
    _generation++;
    _snapshot = null;
    _conditions = null;
    _conditionsFailed = false;
    _passes = null;
    _passesFailed = false;
    _proactive = null;
    _proactiveFailed = false;
    _proactiveLoading = false;
    _error = null;
    _loading = false;
    _conditionsLoading = false;
    _passesLoading = false;
    _alertedRiseUnix = null;
    _scheduledRiseUnix = null;
    _alertUnavailable = false;
    unawaited(_passAlerts?.cancel(_passAlertId));
    if (widget.client != null) {
      _client = widget.client;
    } else {
      final builder =
          widget.clientBuilder ??
          (String host, int port) =>
              DeviceGatewayClient(host: host, port: port);
      _client = builder(_settings.controlHubHost, _settings.deviceGatewayPort);
    }
  }

  bool get _canRequest =>
      _settings.deviceGatewayPaired &&
      _settings.controlHubHost.trim().isNotEmpty &&
      _settings.deviceGatewayToken.isNotEmpty &&
      !_settings.deviceGatewayAuthorizationInvalid;

  Future<void> _refresh() async {
    if (!mounted || !_configured || !_canRequest || _loading) return;
    final int generation = _generation;
    final DeviceGatewayClient? client = _client;
    final String token = _settings.deviceGatewayToken;
    if (client == null) return;
    setState(() => _loading = true);
    try {
      final Map<String, dynamic> raw = await client.sky(token);
      final RemoteSkySnapshot parsed = RemoteSkySnapshot.parse(raw);
      if (!mounted || generation != _generation) return;
      setState(() {
        _snapshot = parsed;
        _error = null;
        _lastSkyOkLocal = DateTime.now();
      });
    } catch (error) {
      if (!mounted || generation != _generation) return;
      debugPrint('RemoteSkyPage: refresh failed: $error');
      setState(() => _error = error);
    } finally {
      if (mounted && generation == _generation) {
        setState(() => _loading = false);
      }
    }
  }

  /// 只读观测条件：云量 / 太阳高度 / 观星指数；缺测如实写未知，不猜晴雨。
  Future<void> _refreshConditions() async {
    if (!mounted || !_configured || !_canRequest || _conditionsLoading) return;
    final int generation = _generation;
    final DeviceGatewayClient? client = _client;
    final String token = _settings.deviceGatewayToken;
    if (client == null) return;
    _conditionsLoading = true;
    try {
      final Map<String, dynamic> raw = await client.panorama(token);
      if (!mounted || generation != _generation) return;
      setState(() {
        _conditions = raw;
        _conditionsFailed = false;
        _lastConditionsOkLocal = DateTime.now();
      });
    } catch (_) {
      if (!mounted || generation != _generation) return;
      // 全景失败不遮住天空快照；保留上次成功条件并在页面标注离线，
      // 不把「没取到」写成「云量未知」。
      setState(() => _conditionsFailed = true);
    } finally {
      if (generation == _generation) _conditionsLoading = false;
    }
  }

  /// 观测条件一行文本；还没取过且没失败时返回 null（不闪未知）。
  ///
  /// 取失败且**从没成功过**时也返回 null：那几项不是「测了但未知」，而是
  /// 「根本没取到」——写成「云量 未知」等于把没取到冒充成一次缺测。
  String? _conditionsLine(AppLocalizations l10n) {
    final Map<String, dynamic>? data = _conditions;
    if (data == null) return null;
    String cloud = '${l10n.remoteSkyCloud} ${l10n.settingsGatewayUnknown}';
    String sun = '—';
    String index = l10n.settingsGatewayUnknown;
    final Object? weather = data['weather'];
    if (weather is Map &&
        weather['known'] == true &&
        weather['cloud_cover_pct'] is num) {
      cloud = l10n.settingsGatewayWeatherCloud(
        (weather['cloud_cover_pct'] as num).toStringAsFixed(0),
      );
    }
    final Object? sunBlock = data['sun'];
    if (sunBlock is Map && sunBlock['alt_deg'] is num) {
      sun = '${(sunBlock['alt_deg'] as num).toStringAsFixed(1)}°';
    }
    final Object? tonight = data['tonight'];
    if (tonight is Map && tonight['index'] is Map) {
      final Map<dynamic, dynamic> block = tonight['index'] as Map;
      if (block['known'] == true && block['score'] is num) {
        index = '${block['score']}';
      }
    }
    return '${l10n.remoteSkyConditions}: $cloud · '
        '${l10n.remoteSkySunAlt} $sun · '
        '${l10n.remoteSkyIndex} $index';
  }

  /// 只读拉取桌面 /passes（本地 TLE 现算）；失败不猜过境。
  Future<void> _refreshPasses() async {
    if (!mounted || !_configured || !_canRequest || _passesLoading) return;
    final int generation = _generation;
    final DeviceGatewayClient? client = _client;
    final String token = _settings.deviceGatewayToken;
    if (client == null) return;
    _passesLoading = true;
    try {
      final Map<String, dynamic> raw = await client.passes(token);
      if (!mounted || generation != _generation) return;
      setState(() {
        _passes = raw;
        _passesFailed = false;
        _lastPassesOkLocal = DateTime.now();
      });
      unawaited(_syncPassAlert());
    } catch (_) {
      if (!mounted || generation != _generation) return;
      // 失败不抹掉上次成功结果：保留并在页面上明标「过境未联网 · 上次结果」，
      // 不能把「没取到」显示成「未来 24 小时无过境」。
      setState(() => _passesFailed = true);
      unawaited(_syncPassAlert());
    } finally {
      if (generation == _generation) _passesLoading = false;
    }
  }

  /// 只读拉取桌面 /proactive（主动值守规则引擎）；失败不猜建议。
  Future<void> _refreshProactive() async {
    if (!mounted || !_configured || !_canRequest || _proactiveLoading) return;
    final int generation = _generation;
    final DeviceGatewayClient? client = _client;
    final String token = _settings.deviceGatewayToken;
    if (client == null) return;
    _proactiveLoading = true;
    try {
      final Map<String, dynamic> raw = await client.proactive(token);
      if (!mounted || generation != _generation) return;
      setState(() {
        _proactive = raw;
        _proactiveFailed = false;
        _lastProactiveOkLocal = DateTime.now();
      });
    } catch (_) {
      if (!mounted || generation != _generation) return;
      // 失败保留上次成功结果并在行尾标注离线，不把「没取到」写成「没有建议」。
      setState(() => _proactiveFailed = true);
    } finally {
      if (generation == _generation) _proactiveLoading = false;
    }
  }

  /// 桌面主动值守一行：列出最多 3 条建议（只读，需用户在桌面确认执行）。
  String? _proactiveLine(AppLocalizations l10n) {
    final Map<String, dynamic>? data = _proactive;
    if (data == null && !_proactiveFailed) return null;
    if (data == null) return l10n.remoteSkyProactiveFailed;
    final String stale = _proactiveFailed
        ? ' · ${l10n.remoteSkyOfflineStale(_hms(_lastProactiveOkLocal))}'
        : '';
    final Object? rawList = data['suggestions'];
    if (rawList is! List || rawList.isEmpty) {
      return '${l10n.remoteSkyProactive}: ${l10n.remoteSkyProactiveNone}$stale';
    }
    final List<String> parts = <String>[];
    for (final Object? item in rawList.take(3)) {
      if (item is! Map) continue;
      final Object? title = item['title'];
      final Object? detail = item['detail'];
      if (title is String && title.isNotEmpty) {
        parts.add(
          detail is String && detail.isNotEmpty ? '$title（$detail）' : title,
        );
      }
    }
    if (parts.isEmpty) {
      return '${l10n.remoteSkyProactive}: ${l10n.remoteSkyProactiveNone}$stale';
    }
    return '${l10n.remoteSkyProactive}: ${parts.join('；')}$stale';
  }

  /// 解析 `/passes` 里第一条**还没落地平线**的记录（容忍 60 s，与头显
  /// `passTargets` 同口径）；已结束的过境跳过，缺字段/类型不符返回 null
  /// （不猜过境，也不把刚结束的那条当成「下一过境」）。
  _NextPass? _parseNextPass() {
    final Object? rawList = _passes?['passes'];
    if (rawList is! List || rawList.isEmpty) return null;
    final double now =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    for (final Object? entry in rawList) {
      if (entry is! Map) continue;
      final Object? name = entry['name'];
      final Object? rise = entry['rise_unix'];
      final Object? set = entry['set_unix'];
      if (name is! String || rise is! num || set is! num) continue;
      if (set.toDouble() < now - 60.0) continue;
      final Object? maxAlt = entry['max_alt_deg'];
      final Object? downlinkHz = entry['downlink_hz'];
      final Object? downlinkMode = entry['downlink_mode'];
      final Object? downlinkCount = entry['downlink_count'];
      return _NextPass(
        name: name,
        riseUnix: rise.toDouble(),
        setUnix: set.toDouble(),
        maxAlt: maxAlt is num ? maxAlt.toDouble() : null,
        downlinkHz: downlinkHz is num && downlinkHz.isFinite &&
                downlinkHz >= 1e5 && downlinkHz <= 1e11
            ? downlinkHz.toDouble()
            : null,
        downlinkMode: downlinkMode is String && downlinkMode.trim().isNotEmpty
            ? downlinkMode.trim()
            : null,
        downlinkCount: downlinkCount is num && downlinkCount >= 0
            ? downlinkCount.toInt()
            : null,
      );
    }
    return null;
  }

  /// 提醒正文：分钟数 + 目录下行频点/模式（缺测不拼）。
  String _alertBody(AppLocalizations l10n, _NextPass pass, int minutes) {
    String body = l10n.remoteSkyPassAlertBody(pass.name, minutes);
    final double? hz = pass.downlinkHz;
    if (hz != null) {
      body =
          '$body · '
          '${l10n.remoteSkyPassDownlink((hz / 1e6).toStringAsFixed(3))}';
      final String? mode = pass.downlinkMode;
      if (mode != null) body = '$body ${mode.toUpperCase()}';
    }
    return body;
  }

  /// 下一过境进入 30 分钟窗口时发一条系统提醒；同一过境只发一次。
  /// 窗口还没到时预约系统闹钟（应用关闭也能触发）；过境中/空窗口/数据不可用
  /// 时清除旧提醒与预约。系统通知不可用不影响页面。
  bool _passAlertSyncing = false;
  bool _passAlertQueued = false;

  Future<void> _syncPassAlert() async {
    if (!mounted) return;
    if (_passAlertSyncing) {
      _passAlertQueued = true;
      return;
    }
    _passAlertSyncing = true;
    try {
      do {
        _passAlertQueued = false;
        await _syncPassAlertOnce();
      } while (_passAlertQueued && mounted);
    } finally {
      _passAlertSyncing = false;
    }
  }

  Future<void> _syncPassAlertOnce() async {
    if (!mounted) return;
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final PassAlertNotifier? alerter = _passAlerts;
    final _NextPass? pass = _parseNextPass();
    final double now = DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    if (!_settings.proactivePassReminders) {
      _alertedRiseUnix = null;
      _scheduledRiseUnix = null;
      _setAlertUnavailable(false);
      if (alerter != null) await alerter.cancel(_passAlertId);
      if (mounted) setState(() {});
      return;
    }
    if (pass == null || pass.riseUnix <= now) {
      _alertedRiseUnix = null;
      _scheduledRiseUnix = null;
      _setAlertUnavailable(false);
      if (alerter != null) await alerter.cancel(_passAlertId);
      return;
    }
    final int riseKey = pass.riseUnix.round();
    final double remaining = pass.riseUnix - now;
    if (alerter == null) {
      // 通知插件缺失：不假装预约成功，也不影响应用内倒计时。
      _scheduledRiseUnix = null;
      _setAlertUnavailable(true);
      return;
    }
    if (remaining > _passAlertWindow.inSeconds) {
      _alertedRiseUnix = null;
      if (_scheduledRiseUnix == riseKey) {
        _setAlertUnavailable(false);
        return;
      }
      // 换了下一颗星/换了时间：先撤掉旧预约，再按新时刻重排。
      if (_scheduledRiseUnix != null) {
        await alerter.cancel(_passAlertId);
      }
      _scheduledRiseUnix = null;
      final DateTime at = DateTime.fromMillisecondsSinceEpoch(
        ((pass.riseUnix - _passAlertWindow.inSeconds) * 1000).round(),
        isUtc: true,
      );
      final bool ok = await alerter.scheduleNextPass(
        id: _passAlertId,
        at: at,
        title: l10n.remoteSkyPassAlertTitle,
        body: _alertBody(l10n, pass, _passAlertWindow.inMinutes),
      );
      if (!mounted) return;
      if (ok) {
        unawaited(AppHaptics.passAlert());
        setState(() {
          _scheduledRiseUnix = riseKey;
          _alertUnavailable = false;
        });
      } else {
        _setAlertUnavailable(true);
      }
      return;
    }
    if (_alertedRiseUnix == riseKey) return;
    final int minutes = (remaining / 60.0).ceil().clamp(0, 999).toInt();
    final bool ok = await alerter.showNextPass(
      id: _passAlertId,
      title: l10n.remoteSkyPassAlertTitle,
      body: _alertBody(l10n, pass, minutes),
    );
    if (!mounted) return;
    if (ok) {
      unawaited(AppHaptics.passAlert());
      _alertedRiseUnix = riseKey;
      _setAlertUnavailable(false);
    } else {
      _setAlertUnavailable(true);
    }
  }

  void _setAlertUnavailable(bool value) {
    if (!mounted || _alertUnavailable == value) return;
    setState(() => _alertUnavailable = value);
  }

  /// 系统提醒状态行：已预约写到点时刻；不可用如实说，不假装提醒会响。
  String? _alertLine(AppLocalizations l10n) {
    final _NextPass? pass = _parseNextPass();
    if (pass == null) return null;
    final double now = DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    if (pass.riseUnix <= now) return null;
    if (!_settings.proactivePassReminders) {
      return l10n.remoteSkyPassAlertDisabled;
    }
    if (_scheduledRiseUnix == pass.riseUnix.round()) {
      final DateTime at = DateTime.fromMillisecondsSinceEpoch(
        ((pass.riseUnix - _passAlertWindow.inSeconds) * 1000).round(),
        isUtc: true,
      ).toLocal();
      final String clock =
          '${at.hour.toString().padLeft(2, '0')}:'
          '${at.minute.toString().padLeft(2, '0')}';
      return l10n.remoteSkyPassAlertScheduled(clock);
    }
    if (_alertUnavailable) return l10n.remoteSkyPassAlertUnavailable;
    return null;
  }

  /// 下一过境一行文本；没取过且没失败时返回 null。
  String? _passesLine(AppLocalizations l10n) {
    final Map<String, dynamic>? data = _passes;
    if (data == null && !_passesFailed) return null;
    final String basePrefix = l10n.remoteSkyNextPass;
    if (data == null) {
      // 一次都没取到：说「未取到」并说明会自动重试，不写「无过境数据」——
      // 那句话读起来像「未来没有过境」，与失败是两回事。
      return '$basePrefix: ${l10n.remoteSkyPassesNotFetched}';
    }
    final Object? rawList = data['passes'];
    if (rawList is! List || rawList.isEmpty) {
      // 「未来 24 小时」不该写死：回执给了 hours 就按它说，缺失才用默认文案。
      final Object? hours = data['hours'];
      if (hours is num && hours.isFinite && hours > 0) {
        final String window = hours % 1 == 0
            ? hours.toInt().toString()
            : hours.toStringAsFixed(1);
        return '$basePrefix: ${l10n.remoteSkyNoPassesWithin(window)}';
      }
      return '$basePrefix: ${l10n.remoteSkyNoPasses}';
    }
    final _NextPass? pass = _parseNextPass();
    if (pass == null) {
      // 列表里有过境但都已落地平线：不能说「无过境数据」（数据在，只是过期），
      // 也不能把刚结束的那条当「下一过境」。
      return '$basePrefix: ${l10n.remoteSkyPassesAllEnded}';
    }
    final DateTime riseLocal = DateTime.fromMillisecondsSinceEpoch(
      (pass.riseUnix * 1000).round(),
      isUtc: true,
    ).toLocal();
    final String clock =
        '${riseLocal.hour.toString().padLeft(2, '0')}:'
        '${riseLocal.minute.toString().padLeft(2, '0')}';
    final double now =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    // 正在过境就不能再叫「下一过境」：同一句前缀在两种状态下意思不同。
    final bool inProgress = pass.riseUnix <= now && pass.setUnix > now;
    final String prefix = inProgress
        ? l10n.remoteSkyPassNow
        : l10n.remoteSkyNextPass;
    final String timing;
    if (inProgress) {
      timing = l10n.remoteSkyPassInProgress;
    } else {
      final int minutes = ((pass.riseUnix - now) / 60.0).ceil();
      timing = l10n.remoteSkyPassMinutes(minutes < 0 ? 0 : minutes);
    }
    String alt = '';
    final double? maxAlt = pass.maxAlt;
    if (maxAlt != null) {
      alt = ' · ${l10n.remoteSkyPassMaxAlt(maxAlt.toStringAsFixed(0))}';
    }
    String downlink = '';
    final double? hz = pass.downlinkHz;
    if (hz != null) {
      final String mhz = (hz / 1e6).toStringAsFixed(3);
      downlink = ' · ${l10n.remoteSkyPassDownlink(mhz)}';
      final String? mode = pass.downlinkMode;
      if (mode != null) downlink = '$downlink ${mode.toUpperCase()}';
    } else {
      // 有下行但网关没替我们选（多链路卫星）：不写成「缺测」，
      // 否则会被读成这颗星没有可收的下行。
      final int? count = pass.downlinkCount;
      if (count != null && count > 1) {
        downlink = ' · ${l10n.remoteSkyPassDownlinks(count)}';
      }
    }
    // TLE 龄：与头显/设置页同一口径；老网关没给就不写，不编年龄。
    final String? ageText = formatTleAge(data['tle_age_hours'], l10n);
    final String tle = ageText == null ? '' : ' · $ageText';
    return '$prefix: ${pass.name} $clock ($timing$alt$downlink$tle)';
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      unawaited(_refresh());
      unawaited(_refreshConditions());
      unawaited(_refreshPasses());
      unawaited(_refreshProactive());
      final PassAlertNotifier? alerter = _passAlerts;
      if (alerter != null) {
        unawaited(alerter.onAppResumed().then((_) {
          if (mounted) unawaited(_syncPassAlert());
        }));
      }
    }
  }

  @override
  void dispose() {
    _timer?.cancel();
    _conditionsTimer?.cancel();
    _passesTimer?.cancel();
    _proactiveTimer?.cancel();
    if (_configured) _settings.removeListener(_onSettingsChanged);
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  /// 本机时刻 HH:mm:ss；从未成功过写「—」。
  String _hms(DateTime? at) {
    if (at == null) return '—';
    final DateTime t = at.toLocal();
    String two(int v) => v.toString().padLeft(2, '0');
    return '${two(t.hour)}:${two(t.minute)}:${two(t.second)}';
  }

  /// 用户可见的失败原因：网关异常取其业务 message；其他异常不暴露类名/堆栈。
  String _errorReason(Object error, AppLocalizations l10n) {
    if (error is DeviceGatewayException) {
      final String message = deviceGatewayErrorMessage(error, l10n).trim();
      if (message.isNotEmpty) return message;
    }
    return l10n.remoteSkyErrorHint;
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final RemoteSkySnapshot? snapshot = _snapshot;
    final String? conditions = _conditionsLine(l10n);
    final String? nextPass = _passesLine(l10n);
    final String? alertLine = _alertLine(l10n);
    final String? proactiveLine = _proactiveLine(l10n);
    final String? errorLine = _error == null
        ? null
        : '${l10n.remoteSkyError}: ${_errorReason(_error!, l10n)}';
    return Scaffold(
      appBar: AppBar(
        title: Text(l10n.remoteSkyTitle),
        actions: <Widget>[
          IconButton(
            tooltip: l10n.remoteSkyRefresh,
            onPressed: _loading
                ? null
                : () {
                    unawaited(_refresh());
                    unawaited(_refreshConditions());
                    unawaited(_refreshPasses());
                    unawaited(_refreshProactive());
                  },
            icon: const Icon(Icons.refresh),
          ),
        ],
      ),
      body: !_canRequest
          ? (_settings.deviceGatewayAuthorizationInvalid
                ? EmptyState(
                    icon: Icons.key_off_outlined,
                    title: l10n.settingsGatewayAuthorizationExpired,
                    message: l10n.remoteSkyAuthExpiredHint,
                    actionLabel: widget.onOpenSettings == null
                        ? null
                        : l10n.chatOpenSettings,
                    onAction: widget.onOpenSettings == null
                        ? null
                        : () {
                            Navigator.of(context).maybePop();
                            widget.onOpenSettings!();
                          },
                  )
                : EmptyState(
                    icon: Icons.cloud_outlined,
                    title: l10n.remoteSkyUnpaired,
                    message: l10n.remoteSkyUnpairedHint,
                    actionLabel: widget.onOpenSettings == null
                        ? null
                        : l10n.chatOpenSettings,
                    onAction: widget.onOpenSettings == null
                        ? null
                        : () {
                            Navigator.of(context).maybePop();
                            widget.onOpenSettings!();
                          },
                  ))
          : Column(
              children: <Widget>[
                Padding(
                  padding: const EdgeInsets.symmetric(
                    horizontal: AppTokens.spacingL,
                  ),
                  child: DesktopHardwareStatusLine(
                    onTap: widget.onOpenSettings == null
                        ? null
                        : () {
                            Navigator.of(context).maybePop();
                            widget.onOpenSettings!();
                          },
                  ),
                ),
                if (conditions != null)
                  Padding(
                    padding: const EdgeInsets.symmetric(
                      horizontal: AppTokens.spacingL,
                    ),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(conditions, style: AppTokens.auxiliary),
                    ),
                  ),
                if (nextPass != null)
                  Padding(
                    padding: const EdgeInsets.symmetric(
                      horizontal: AppTokens.spacingL,
                    ),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(nextPass, style: AppTokens.auxiliary),
                    ),
                  ),
                if (alertLine != null)
                  Padding(
                    padding: const EdgeInsets.symmetric(
                      horizontal: AppTokens.spacingL,
                    ),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(
                        alertLine,
                        style: _alertUnavailable
                            ? const TextStyle(color: AppTokens.warning)
                            : AppTokens.auxiliary,
                      ),
                    ),
                  ),
                if (proactiveLine != null)
                  Padding(
                    padding: const EdgeInsets.symmetric(
                      horizontal: AppTokens.spacingL,
                    ),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(
                        proactiveLine,
                        style: _proactiveFailed && _proactive == null
                            ? const TextStyle(color: AppTokens.warning)
                            : AppTokens.auxiliary,
                      ),
                    ),
                  ),
                if (_error != null && snapshot != null && !snapshot.stale)
                  Padding(
                    padding: const EdgeInsets.symmetric(
                      horizontal: AppTokens.spacingL,
                    ),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(
                        l10n.remoteSkyOfflineStale(_hms(_lastSkyOkLocal)),
                        style: const TextStyle(color: AppTokens.warning),
                      ),
                    ),
                  ),
                if (_passesFailed && _passes != null)
                  Padding(
                    padding: const EdgeInsets.symmetric(
                      horizontal: AppTokens.spacingL,
                    ),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(
                        l10n.remoteSkyPassesOffline(_hms(_lastPassesOkLocal)),
                        style: const TextStyle(color: AppTokens.warning),
                      ),
                    ),
                  ),
                if (_conditionsFailed && _conditions == null)
                  Padding(
                    padding: const EdgeInsets.symmetric(
                        horizontal: AppTokens.spacingL),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(
                        l10n.remoteSkyConditionsNotFetched,
                        style: const TextStyle(color: AppTokens.warning),
                      ),
                    ),
                  ),
                if (_conditionsFailed && _conditions != null)
                  Padding(
                    padding: const EdgeInsets.symmetric(
                      horizontal: AppTokens.spacingL,
                    ),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(
                        l10n.remoteSkyConditionsOffline(
                          _hms(_lastConditionsOkLocal),
                        ),
                        style: const TextStyle(color: AppTokens.warning),
                      ),
                    ),
                  ),
                if (errorLine != null)
                  Padding(
                    padding: const EdgeInsets.all(AppTokens.spacingL),
                    child: Text(
                      errorLine,
                      style: const TextStyle(color: AppTokens.danger),
                    ),
                  ),
                if (snapshot == null && _loading)
                  const LinearProgressIndicator(minHeight: 2),
                if (snapshot == null && !_loading && _error == null)
                  Padding(
                    padding: const EdgeInsets.all(AppTokens.spacingL),
                    child: Text(l10n.remoteSkyLoading),
                  ),
                if (snapshot != null) ...<Widget>[
                  if (snapshot.stale)
                    Padding(
                      padding: const EdgeInsets.symmetric(
                        horizontal: AppTokens.spacingL,
                      ),
                      child: Text(
                        l10n.remoteSkyStale,
                        style: const TextStyle(color: AppTokens.warning),
                      ),
                    ),
                  Padding(
                    padding: const EdgeInsets.symmetric(
                      horizontal: AppTokens.spacingL,
                    ),
                    child: Text(
                      '${l10n.remoteSkyViewMeta} · '
                      'AZ ${snapshot.view.centerAz.toStringAsFixed(1)}° · '
                      'ALT ${snapshot.view.centerAlt.toStringAsFixed(1)}° · '
                      'FOV ${snapshot.view.fovDeg.toStringAsFixed(1)}° · '
                      '${snapshot.stars.length}',
                      style: AppTokens.auxiliary,
                    ),
                  ),
                  Expanded(child: _SkyCanvas(snapshot: snapshot)),
                  SizedBox(
                    height: 132,
                    child: snapshot.objects.isEmpty
                        ? Center(child: Text(l10n.remoteSkyNoObjects))
                        : ListView.builder(
                            scrollDirection: Axis.horizontal,
                            padding: const EdgeInsets.all(AppTokens.spacingL),
                            itemCount: snapshot.objects.length,
                            itemBuilder: (BuildContext context, int index) {
                              final RemoteSkyPoint point =
                                  snapshot.objects[index];
                              final String frequency = point.frequencyHz == null
                                  ? ''
                                  : ' · ${(point.frequencyHz! / 1e6).toStringAsFixed(6)} MHz';
                              return Padding(
                                padding: const EdgeInsets.only(
                                  right: AppTokens.spacingM,
                                ),
                                child: SizedBox(
                                  width: 240,
                                  child: Card(
                                    child: Padding(
                                      padding: const EdgeInsets.all(
                                        AppTokens.spacingM,
                                      ),
                                      child: Column(
                                        crossAxisAlignment:
                                            CrossAxisAlignment.start,
                                        mainAxisSize: MainAxisSize.min,
                                        children: <Widget>[
                                          Text(
                                            point.name,
                                            maxLines: 1,
                                            overflow: TextOverflow.ellipsis,
                                            style: AppTokens.body,
                                          ),
                                          const SizedBox(
                                            height: AppTokens.spacingS,
                                          ),
                                          // 小屏/长频点时详情会换行；用 Flexible + 省略号
                                          // 保证卡片内不溢出，而不是裁掉别人看不到的内容。
                                          Flexible(
                                            child: Text(
                                              '${point.type} · AZ ${point.azDeg.toStringAsFixed(1)}°'
                                              ' · ALT ${point.altDeg.toStringAsFixed(1)}°$frequency',
                                              maxLines: 2,
                                              overflow: TextOverflow.ellipsis,
                                              style: AppTokens.auxiliary,
                                            ),
                                          ),
                                        ],
                                      ),
                                    ),
                                  ),
                                ),
                              );
                            },
                          ),
                  ),
                ],
              ],
            ),
    );
  }
}

class _SkyCanvas extends StatelessWidget {
  const _SkyCanvas({required this.snapshot});

  final RemoteSkySnapshot snapshot;

  @override
  Widget build(BuildContext context) {
    return CustomPaint(
      painter: _RemoteSkyPainter(snapshot),
      child: const SizedBox.expand(),
    );
  }
}

class _RemoteSkyPainter extends CustomPainter {
  _RemoteSkyPainter(this.snapshot);

  final RemoteSkySnapshot snapshot;

  void _gridLine(
    Canvas canvas,
    Size size,
    List<({double az, double alt})> points,
  ) {
    final Paint paint = Paint()
      ..color = AppTokens.textAt(0.10)
      ..strokeWidth = 1;
    final Path path = Path();
    bool started = false;
    for (final point in points) {
      final projected = projectRemoteSkyPoint(
        snapshot.view,
        point.az,
        point.alt,
      );
      if (projected == null) {
        started = false;
        continue;
      }
      final Offset offset = Offset(
        size.width / 2 + projected.x * size.shortestSide / 2,
        size.height / 2 + projected.y * size.shortestSide / 2,
      );
      if (!started) {
        path.moveTo(offset.dx, offset.dy);
        started = true;
      } else {
        path.lineTo(offset.dx, offset.dy);
      }
    }
    canvas.drawPath(path, paint);
  }

  void _label(Canvas canvas, Offset offset, String text, Color color) {
    if (text.isEmpty) return;
    final TextPainter painter = TextPainter(
      text: TextSpan(
        text: text,
        style: TextStyle(color: color, fontSize: AppTokens.annotationFontSize),
      ),
      textDirection: TextDirection.ltr,
    )..layout();
    painter.paint(canvas, Offset(offset.dx + 6, offset.dy - 6));
  }

  @override
  void paint(Canvas canvas, Size size) {
    for (final double alt in <double>[-60, -30, 0, 30, 60]) {
      _gridLine(canvas, size, <({double az, double alt})>[
        for (int az = 0; az <= 360; az += 2) (az: az.toDouble(), alt: alt),
      ]);
    }
    for (int az = 0; az < 360; az += 30) {
      _gridLine(canvas, size, <({double az, double alt})>[
        for (int alt = -80; alt <= 90; alt += 2)
          (az: az.toDouble(), alt: alt.toDouble()),
      ]);
    }

    for (final RemoteSkyPoint star in snapshot.stars) {
      final projected = projectRemoteSkyPoint(
        snapshot.view,
        star.azDeg,
        star.altDeg,
      );
      if (projected == null) continue;
      final Offset offset = Offset(
        size.width / 2 + projected.x * size.shortestSide / 2,
        size.height / 2 + projected.y * size.shortestSide / 2,
      );
      final double magnitude = star.mag ?? 6;
      final double radius = (2.8 - magnitude * 0.28).clamp(0.5, 3.0).toDouble();
      canvas.drawCircle(offset, radius, Paint()..color = AppTokens.textPrimary);
      if (star.name.isNotEmpty && magnitude < 3.5) {
        _label(canvas, offset, star.name, AppTokens.textSecondary);
      }
    }

    final Map<String, Color> colors = <String, Color>{
      'sun': AppTokens.warning,
      'moon': AppTokens.textPrimary,
      'planet': AppTokens.traceColor,
      'satellite': AppTokens.success,
      'signal': AppTokens.warning,
      'interferer': AppTokens.danger,
      'custom': AppTokens.accent,
    };
    for (final RemoteSkyPoint point in <RemoteSkyPoint>[
      ...snapshot.bodies,
      ...snapshot.objects,
    ]) {
      final projected = projectRemoteSkyPoint(
        snapshot.view,
        point.azDeg,
        point.altDeg,
      );
      if (projected == null) continue;
      final Offset offset = Offset(
        size.width / 2 + projected.x * size.shortestSide / 2,
        size.height / 2 + projected.y * size.shortestSide / 2,
      );
      final Color color = colors[point.type] ?? AppTokens.accent;
      final Paint paint = Paint()..color = color;
      if (point.type == 'satellite') {
        final Path diamond = Path()
          ..moveTo(offset.dx, offset.dy - 5)
          ..lineTo(offset.dx + 5, offset.dy)
          ..lineTo(offset.dx, offset.dy + 5)
          ..lineTo(offset.dx - 5, offset.dy)
          ..close();
        canvas.drawPath(diamond, paint);
      } else {
        canvas.drawCircle(
          offset,
          point.type == 'sun' || point.type == 'moon' ? 4 : 3,
          paint,
        );
      }
      _label(canvas, offset, point.name, color);
    }
  }

  @override
  bool shouldRepaint(covariant _RemoteSkyPainter oldDelegate) =>
      oldDelegate.snapshot != snapshot;
}

/// /passes 第一条过境的解析结果；只包含页面上确实要用的字段。
class _NextPass {
  const _NextPass({
    required this.name,
    required this.riseUnix,
    required this.setUnix,
    required this.maxAlt,
    required this.downlinkHz,
    required this.downlinkMode,
    required this.downlinkCount,
  });

  final String name;
  final double riseUnix;
  final double setUnix;
  final double? maxAlt;
  final double? downlinkHz;
  final String? downlinkMode;

  /// 该星公开下行条数（老网关没给就 null）。多条时网关不替我们挑频点。
  final int? downlinkCount;
}
