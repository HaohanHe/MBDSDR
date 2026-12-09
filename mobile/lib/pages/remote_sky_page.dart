import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import 'package:mbdsdr_mobile/app/tokens.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/remote_sky.dart';
import 'package:mbdsdr_mobile/services/device_gateway_client.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';
import 'package:mbdsdr_mobile/widgets/desktop_hardware_status_line.dart';

/// P2-06 手机远程天空：只读 GET /sky，不控制射频、不提交位姿、不上传录音。
class RemoteSkyPage extends StatefulWidget {
  const RemoteSkyPage({
    super.key,
    @visibleForTesting this.client,
    @visibleForTesting this.clientBuilder,
  });

  final DeviceGatewayClient? client;
  final DeviceGatewayClient Function(String host, int port)? clientBuilder;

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
  int _generation = 0;
  bool _loading = false;
  bool _conditionsLoading = false;
  bool _conditionsFailed = false;
  bool _passesLoading = false;
  bool _passesFailed = false;
  bool _configured = false;
  String? _error;
  RemoteSkySnapshot? _snapshot;
  /// 最近一次成功拿到 `/sky` 的本机时刻（只用于「未联网·上次结果」标注）。
  DateTime? _lastSkyOkLocal;
  /// 最近一次成功拿到 `/passes` 的本机时刻；与天空分开记。
  DateTime? _lastPassesOkLocal;
  /// 最近一次成功拿到 `/panorama` 的本机时刻；与天空/过境分开记。
  DateTime? _lastConditionsOkLocal;
  Map<String, dynamic>? _conditions;
  Map<String, dynamic>? _passes;
  String _configurationKey = '';

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _timer = Timer.periodic(const Duration(seconds: 3), (_) => _refresh());
    // 天气/观星指数变化慢，且 /panorama 可能现采网络数据：60 秒足够。
    _conditionsTimer = Timer.periodic(
        const Duration(seconds: 60), (_) => _refreshConditions());
    // 过境预报由桌面按本地 TLE 现算；1 分钟刷新足够，且避免高频读盘。
    _passesTimer = Timer.periodic(
        const Duration(seconds: 60), (_) => _refreshPasses());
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
  }

  void _onSettingsChanged() {
    _configureClient();
    unawaited(_refresh());
    unawaited(_refreshConditions());
    unawaited(_refreshPasses());
  }

  void _configureClient() {
    final String key = '${_settings.controlHubHost}|'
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
    _error = null;
    _loading = false;
    _conditionsLoading = false;
    _passesLoading = false;
    if (widget.client != null) {
      _client = widget.client;
    } else {
      final builder = widget.clientBuilder ??
          (String host, int port) => DeviceGatewayClient(host: host, port: port);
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
      setState(() => _error = '$error');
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
  String? _conditionsLine(AppLocalizations l10n) {
    final Map<String, dynamic>? data = _conditions;
    if (data == null && !_conditionsFailed) return null;
    String cloud = '${l10n.remoteSkyCloud} ${l10n.settingsGatewayUnknown}';
    String sun = '—';
    String index = l10n.settingsGatewayUnknown;
    if (data != null) {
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
    } catch (_) {
      if (!mounted || generation != _generation) return;
      // 失败不抹掉上次成功结果：保留并在页面上明标「过境未联网 · 上次结果」，
      // 不能把「没取到」显示成「未来 24 小时无过境」。
      setState(() => _passesFailed = true);
    } finally {
      if (generation == _generation) _passesLoading = false;
    }
  }

  /// 下一过境一行文本；没取过且没失败时返回 null。
  String? _passesLine(AppLocalizations l10n) {
    final Map<String, dynamic>? data = _passes;
    if (data == null && !_passesFailed) return null;
    final String prefix = l10n.remoteSkyNextPass;
    if (data == null) return '$prefix: ${l10n.remoteSkyPassesUnknown}';
    final Object? rawList = data['passes'];
    if (rawList is! List || rawList.isEmpty) {
      return '$prefix: ${l10n.remoteSkyNoPasses}';
    }
    final Object? rawFirst = rawList.first;
    if (rawFirst is! Map) {
      return '$prefix: ${l10n.remoteSkyPassesUnknown}';
    }
    final Object? name = rawFirst['name'];
    final Object? rise = rawFirst['rise_unix'];
    final Object? set = rawFirst['set_unix'];
    if (name is! String || rise is! num || set is! num) {
      return '$prefix: ${l10n.remoteSkyPassesUnknown}';
    }
    final DateTime riseLocal = DateTime.fromMillisecondsSinceEpoch(
      (rise * 1000).round(),
      isUtc: true,
    ).toLocal();
    final String clock = '${riseLocal.hour.toString().padLeft(2, '0')}:'
        '${riseLocal.minute.toString().padLeft(2, '0')}';
    final double now =
        DateTime.now().toUtc().millisecondsSinceEpoch / 1000.0;
    final String timing;
    if (rise <= now && set > now) {
      timing = l10n.remoteSkyPassInProgress;
    } else {
      final int minutes = ((rise - now) / 60.0).ceil();
      timing = l10n.remoteSkyPassMinutes(minutes < 0 ? 0 : minutes);
    }
    String alt = '';
    final Object? maxAlt = rawFirst['max_alt_deg'];
    if (maxAlt is num) {
      alt = ' · ${l10n.remoteSkyPassMaxAlt(maxAlt.toStringAsFixed(0))}';
    }
    return '$prefix: $name $clock ($timing$alt)';
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      unawaited(_refresh());
      unawaited(_refreshConditions());
      unawaited(_refreshPasses());
    }
  }

  @override
  void dispose() {
    _timer?.cancel();
    _conditionsTimer?.cancel();
    _passesTimer?.cancel();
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

  @override
  Widget build(BuildContext context) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final RemoteSkySnapshot? snapshot = _snapshot;
    final String? conditions = _conditionsLine(l10n);
    final String? nextPass = _passesLine(l10n);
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
                  },
            icon: const Icon(Icons.refresh),
          ),
        ],
      ),
      body: !_canRequest
          ? _Empty(message: l10n.remoteSkyUnpaired, hint: l10n.remoteSkyUnpairedHint)
          : Column(
              children: <Widget>[
                const Padding(
                  padding: EdgeInsets.symmetric(horizontal: AppTokens.spacingL),
                  child: DesktopHardwareStatusLine(),
                ),
                if (conditions != null)
                  Padding(
                    padding: const EdgeInsets.symmetric(
                        horizontal: AppTokens.spacingL),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(conditions, style: AppTokens.auxiliary),
                    ),
                  ),
                if (nextPass != null)
                  Padding(
                    padding: const EdgeInsets.symmetric(
                        horizontal: AppTokens.spacingL),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(nextPass, style: AppTokens.auxiliary),
                    ),
                  ),
                if (_error != null && snapshot != null && !snapshot.stale)
                  Padding(
                    padding: const EdgeInsets.symmetric(
                        horizontal: AppTokens.spacingL),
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
                        horizontal: AppTokens.spacingL),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(
                        l10n.remoteSkyPassesOffline(_hms(_lastPassesOkLocal)),
                        style: const TextStyle(color: AppTokens.warning),
                      ),
                    ),
                  ),
                if (_conditionsFailed && _conditions != null)
                  Padding(
                    padding: const EdgeInsets.symmetric(
                        horizontal: AppTokens.spacingL),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(
                        l10n.remoteSkyConditionsOffline(
                            _hms(_lastConditionsOkLocal)),
                        style: const TextStyle(color: AppTokens.warning),
                      ),
                    ),
                  ),
                if (_error != null)
                  Padding(
                    padding: const EdgeInsets.all(AppTokens.spacingL),
                    child: Text('${l10n.remoteSkyError}: $_error',
                        style: const TextStyle(color: AppTokens.danger)),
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
                      padding: const EdgeInsets.symmetric(horizontal: AppTokens.spacingL),
                      child: Text(l10n.remoteSkyStale,
                          style: const TextStyle(color: AppTokens.warning)),
                    ),
                  Padding(
                    padding: const EdgeInsets.symmetric(horizontal: AppTokens.spacingL),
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
                              final RemoteSkyPoint point = snapshot.objects[index];
                              final String frequency = point.frequencyHz == null
                                  ? ''
                                  : ' · ${(point.frequencyHz! / 1e6).toStringAsFixed(6)} MHz';
                              return Padding(
                                padding: const EdgeInsets.only(right: AppTokens.spacingM),
                                child: SizedBox(
                                  width: 240,
                                  child: Card(
                                    child: Padding(
                                      padding: const EdgeInsets.all(AppTokens.spacingM),
                                      child: Column(
                                        crossAxisAlignment: CrossAxisAlignment.start,
                                        mainAxisSize: MainAxisSize.min,
                                        children: <Widget>[
                                          Text(point.name,
                                              maxLines: 1,
                                              overflow: TextOverflow.ellipsis,
                                              style: AppTokens.body),
                                          const SizedBox(height: AppTokens.spacingS),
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

class _Empty extends StatelessWidget {
  const _Empty({required this.message, required this.hint});

  final String message;
  final String hint;

  @override
  Widget build(BuildContext context) {
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(AppTokens.spacingXXL),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            const Icon(Icons.cloud_outlined,
                size: AppTokens.iconSizeEmpty, color: AppTokens.textSecondary),
            const SizedBox(height: AppTokens.spacingL),
            Text(message, textAlign: TextAlign.center, style: AppTokens.body),
            const SizedBox(height: AppTokens.spacingM),
            Text(hint, textAlign: TextAlign.center, style: AppTokens.auxiliary),
          ],
        ),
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

  void _gridLine(Canvas canvas, Size size, List<({double az, double alt})> points) {
    final Paint paint = Paint()
      ..color = AppTokens.textAt(0.10)
      ..strokeWidth = 1;
    final Path path = Path();
    bool started = false;
    for (final point in points) {
      final projected = projectRemoteSkyPoint(
          snapshot.view, point.az, point.alt);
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
      text: TextSpan(text: text, style: TextStyle(color: color, fontSize: 11)),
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
          snapshot.view, star.azDeg, star.altDeg);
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
          snapshot.view, point.azDeg, point.altDeg);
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
        canvas.drawCircle(offset, point.type == 'sun' || point.type == 'moon' ? 4 : 3, paint);
      }
      _label(canvas, offset, point.name, color);
    }
  }

  @override
  bool shouldRepaint(covariant _RemoteSkyPainter oldDelegate) =>
      oldDelegate.snapshot != snapshot;
}
