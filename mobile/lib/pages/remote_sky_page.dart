import 'dart:async';
import 'dart:math' as math;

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
  int _generation = 0;
  bool _loading = false;
  bool _configured = false;
  String? _error;
  RemoteSkySnapshot? _snapshot;
  String _configurationKey = '';

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _timer = Timer.periodic(const Duration(seconds: 3), (_) => _refresh());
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
  }

  void _onSettingsChanged() {
    _configureClient();
    unawaited(_refresh());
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
    _error = null;
    _loading = false;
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

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) unawaited(_refresh());
  }

  @override
  void dispose() {
    _timer?.cancel();
    if (_configured) _settings.removeListener(_onSettingsChanged);
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final RemoteSkySnapshot? snapshot = _snapshot;
    return Scaffold(
      appBar: AppBar(
        title: Text(l10n.remoteSkyTitle),
        actions: <Widget>[
          IconButton(
            tooltip: l10n.remoteSkyRefresh,
            onPressed: _loading ? null : _refresh,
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
