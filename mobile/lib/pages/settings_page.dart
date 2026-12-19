import 'dart:async';

import 'package:flutter/material.dart';
import 'package:geolocator/geolocator.dart';
import 'package:provider/provider.dart';

import '../app/tokens.dart';
import '../l10n/gen/app_localizations.dart';
import '../services/device_gateway_client.dart';
import '../services/device_gateway_copy.dart';
import '../services/device_gateway_status_controller.dart';
import '../services/lan_discovery.dart';
import '../services/nfc_connect.dart';
import '../services/radio_controller.dart';
import '../services/settings_service.dart';
import '../widgets/device_info_card.dart';
import '../widgets/app_toast.dart';
import '../widgets/haptics.dart';
import '../widgets/timing_panel.dart';

// ============================================================================
// 设置页：rtl_tcp / 桌面 ControlHub / 设备信息 / 时间与授时 / 音频 /
//        AI 助手 / 本站位置 / 语言 / 外观
// 保存即时生效（失焦提交即写回 SettingsService），不硬编码任何坐标或 key。
// 文案全部走 gen-l10n（AppLocalizations）；语言选择写 uiLocaleCode 即持久化。
// ============================================================================

class SettingsPage extends StatefulWidget {
  const SettingsPage({
    required this.settings,
    required this.radio,
    this.gatewayClientBuilder,
    this.lanDiscovery,
    this.nfcGateway,
    this.aiFocusTick = 0,
    this.stationFocusTick = 0,
    this.gatewayFocusTick = 0,
    super.key,
  });

  final SettingsService settings;

  /// AI 页空态「去设置」发起时递增：页面先滚到「AI 助手」分区，
  /// 用户不用从顶部一路下滑找 API key 输入框。
  final int aiFocusTick;

  /// 天空页「手动填写坐标」发起时递增：页面滚到「本站位置」分区。
  final int stationFocusTick;

  /// 首跑引导「去设置」发起时递增：页面滚到「多设备网关（配对）」分区。
  final int gatewayFocusTick;

  /// 收音机接口：用于「设备信息」分区真实回读连接态/采样率/频率。
  final RadioApi radio;

  /// 多设备网关客户端工厂（host, port）→ 客户端。
  ///
  /// 默认指向真实桌面网关；测试注入 fake 传输即可离线验证配对/全景路径。
  final DeviceGatewayClient Function(String host, int port)?
  gatewayClientBuilder;

  /// 局域网发现器（测试可注入返回固定结果的子类）；null 时用真实 UDP 广播。
  final LanDesktopDiscovery? lanDiscovery;

  /// NFC 读写服务（测试可注入替身）；null 时用真实 mbdsdr/nfc 通道。
  final NfcGatewayService? nfcGateway;

  @override
  State<SettingsPage> createState() => _SettingsPageState();
}

class _SettingsPageState extends State<SettingsPage> {
  late final TextEditingController _hostCtrl;
  late final TextEditingController _portCtrl;
  late final TextEditingController _chHostCtrl;
  late final TextEditingController _chPortCtrl;
  late final TextEditingController _keyCtrl;
  late final TextEditingController _modelCtrl;
  late final TextEditingController _latCtrl;
  late final TextEditingController _lonCtrl;
  late final TextEditingController _altCtrl;
  late final TextEditingController _gwPortCtrl;
  late final TextEditingController _gwNameCtrl;
  late final TextEditingController _gwCodeCtrl;
  final TextEditingController _searchCtrl = TextEditingController();
  String _searchQuery = '';

  bool _obscureKey = true;
  bool _keyMasked = true;
  bool _locating = false;

  final ScrollController _scrollCtrl = ScrollController();
  final GlobalKey _rtlSectionKey = GlobalKey();
  final GlobalKey _controlHubSectionKey = GlobalKey();
  final GlobalKey _deviceInfoSectionKey = GlobalKey();
  final GlobalKey _timingSectionKey = GlobalKey();
  final GlobalKey _audioSectionKey = GlobalKey();
  final GlobalKey _agentSectionKey = GlobalKey();
  final GlobalKey _languageSectionKey = GlobalKey();
  final GlobalKey _appearanceSectionKey = GlobalKey();
  final GlobalKey _aiSectionKey = GlobalKey();
  final GlobalKey _stationSectionKey = GlobalKey();
  final GlobalKey _gatewaySectionKey = GlobalKey();
  final GlobalKey _aboutSectionKey = GlobalKey();
  int _aboutLogoTaps = 0;

  /// 待滚目标集合：菜单可连续点选/切目标，只保留最后一次请求，避免互相打架。
  final Set<GlobalKey> _pendingJumps = <GlobalKey>{};
  final ExpansibleController _timingExpansionCtrl = ExpansibleController();
  bool _expandTimingOnReveal = false;

  /// 网关请求在途：禁用重复动作；端点/凭据变化会立即使旧请求失效。
  bool _gatewayActionBusy = false;
  int _gatewayPairGeneration = 0;
  late String _lastGatewayHost;
  late int _lastGatewayPort;
  late String _lastGatewayToken;

  bool _gwDiscovering = false;
  bool _gwNfcBusy = false;
  bool _gwDiscoverAttempted = false;
  List<DiscoveredDesktop> _gwFound = const <DiscoveredDesktop>[];

  /// 最近一次取回的全景摘要（null = 还没取过）。
  String? _gwPanoramaText;

  /// 最近一次取回的名册摘要（null = 还没取过）。
  String? _gwRosterText;

  /// 最近一次取回的过境摘要（null = 还没取过）。
  String? _gwPassesText;

  /// 最近一次取回的频谱快照摘要（null = 还没取过）。
  String? _gwSpectrumText;

  /// 最近一次取回的融合位姿摘要（null = 还没取过）。
  String? _gwFuseText;

  /// 最近一次取回的逐设备位姿摘要（null = 还没取过）。
  String? _gwPosesText;

  /// 下拉框的本地草稿角色；null = 沿用已保存的服务端确认角色。
  /// 改草稿绝不写 SettingsService，已配对凭据不会被人为换角色。
  String? _gwRoleDraft;

  String get _requestedGatewayRole =>
      _gwRoleDraft ?? widget.settings.deviceGatewayRole;

  String get _apiKey => widget.settings.apiKey;

  static String _masked(String key) {
    if (key.isEmpty) return '';
    final tail = key.length <= 4 ? key : key.substring(key.length - 4);
    return '••••$tail';
  }

  @override
  void initState() {
    super.initState();
    final SettingsService s = widget.settings;
    _hostCtrl = TextEditingController(text: s.rtlHost);
    _portCtrl = TextEditingController(text: '${s.rtlPort}');
    _chHostCtrl = TextEditingController(text: s.controlHubHost);
    _chPortCtrl = TextEditingController(text: '${s.controlHubPort}');
    _keyCtrl = TextEditingController(text: _masked(s.apiKey));
    _modelCtrl = TextEditingController(text: s.apiModel);
    _latCtrl = TextEditingController(text: _d2s(s.stationLat));
    _lonCtrl = TextEditingController(text: _d2s(s.stationLon));
    _altCtrl = TextEditingController(text: _d2s(s.stationAlt));
    _gwPortCtrl = TextEditingController(text: '${s.deviceGatewayPort}');
    _gwNameCtrl = TextEditingController(text: s.deviceGatewayName);
    _gwCodeCtrl = TextEditingController();
    _lastGatewayHost = s.controlHubHost.trim();
    _lastGatewayPort = s.deviceGatewayPort;
    _lastGatewayToken = s.deviceGatewayToken;
    s.addListener(_handleGatewaySettingsChanged);
    // 首跑引导切页会改变树结构、重建设置页状态：初始 tick 非 0 时
    // 同样在首帧后滚到目标分区（否则 didUpdateWidget 不会触发）。
    if (widget.aiFocusTick > 0) _jumpToSection(_aiSectionKey);
    if (widget.stationFocusTick > 0) _jumpToSection(_stationSectionKey);
    if (widget.gatewayFocusTick > 0) _jumpToSection(_gatewaySectionKey);
  }

  @override
  void didUpdateWidget(covariant SettingsPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.aiFocusTick != oldWidget.aiFocusTick) {
      _jumpToSection(_aiSectionKey);
    }
    if (widget.stationFocusTick != oldWidget.stationFocusTick) {
      _jumpToSection(_stationSectionKey);
    }
    if (widget.gatewayFocusTick != oldWidget.gatewayFocusTick) {
      _jumpToSection(_gatewaySectionKey);
    }
  }

  /// 请求跳到指定分区：以最后一次请求为准（新目标清掉旧目标，旧扫描
  /// 在下一帧读 pending 即自然退出）。延后一帧开始——顶部索引菜单收起
  /// 与当前帧布局完成后再定位。
  void _jumpToSection(GlobalKey key) {
    if (!mounted || _pendingJumps.contains(key)) return;
    _pendingJumps
      ..clear()
      ..add(key);
    WidgetsBinding.instance.addPostFrameCallback((Duration _) {
      _scrollToSection(
        key,
        () => _pendingJumps.contains(key),
        () => _pendingJumps.remove(key),
      );
    });
  }

  /// 逐步跳转直到目标分区进入构建范围（ListView 懒加载，分区未构建时
  /// 拿不到 RenderObject）：先向下逐屏构建，触底仍未找到则掉头向上扫描，
  /// 找到后平滑滚到视口顶部附近。目标已构建时直接 ensureVisible。
  void _scrollToSection(
    GlobalKey key,
    bool Function() pending,
    VoidCallback done,
  ) {
    _scanToSection(key, pending, done, 400.0);
  }

  void _scanToSection(
    GlobalKey key,
    bool Function() pending,
    VoidCallback done,
    double step,
  ) {
    if (!mounted || !pending()) return;
    final BuildContext? target = key.currentContext;
    if (target != null) {
      done();
      if (_expandTimingOnReveal) {
        _expandTimingOnReveal = false;
        _timingExpansionCtrl.expand();
      }
      // 目标分区整体已在视口内（如顶部 rtl_tcp）：不滚动，顶部索引/搜索框
      // 保持在屏幕上；否则 ensureVisible 会把它们顶出视口。
      if (_isSectionFullyVisible(target)) return;
      Scrollable.ensureVisible(
        target,
        alignment: 0.04,
        duration: const Duration(milliseconds: 220),
        curve: Curves.easeOut,
      );
      return;
    }
    if (!_scrollCtrl.hasClients) {
      WidgetsBinding.instance.addPostFrameCallback(
        (Duration _) => _scanToSection(key, pending, done, step),
      );
      return;
    }
    final ScrollPosition pos = _scrollCtrl.position;
    if (step > 0 && pos.pixels >= pos.maxScrollExtent) {
      // 到底仍未找到：目标在上方（从底部分区跳回顶部），掉头向上找。
      if (pos.maxScrollExtent <= 0) {
        done();
        return;
      }
      WidgetsBinding.instance.addPostFrameCallback(
        (Duration _) => _scanToSection(key, pending, done, -400.0),
      );
      return;
    }
    if (step < 0 && pos.pixels <= 0) {
      done();
      return;
    }
    final double next = (pos.pixels + step).clamp(0.0, pos.maxScrollExtent);
    _scrollCtrl.jumpTo(next);
    WidgetsBinding.instance.addPostFrameCallback(
      (Duration _) => _scanToSection(key, pending, done, step),
    );
  }

  /// 分区目标在滚动视口内是否上下都完整可见（用于跳转时免滚动）。
  bool _isSectionFullyVisible(BuildContext target) {
    final RenderObject? targetObj = target.findRenderObject();
    final RenderObject? viewportObj =
        Scrollable.maybeOf(target)?.context.findRenderObject();
    if (targetObj is! RenderBox || viewportObj is! RenderBox) return false;
    if (!targetObj.hasSize || !viewportObj.hasSize) return false;
    final Rect rect = targetObj.localToGlobal(Offset.zero) & targetObj.size;
    final Rect viewport =
        viewportObj.localToGlobal(Offset.zero) & viewportObj.size;
    return viewport.top <= rect.top && rect.bottom <= viewport.bottom;
  }

  @override
  void dispose() {
    if (_gwNfcBusy) {
      (widget.nfcGateway ?? const NfcGatewayService()).cancel();
    }
    widget.settings.removeListener(_handleGatewaySettingsChanged);
    _scrollCtrl.dispose();
    _timingExpansionCtrl.dispose();
    _hostCtrl.dispose();
    _portCtrl.dispose();
    _chHostCtrl.dispose();
    _chPortCtrl.dispose();
    _keyCtrl.dispose();
    _modelCtrl.dispose();
    _latCtrl.dispose();
    _lonCtrl.dispose();
    _altCtrl.dispose();
    _gwPortCtrl.dispose();
    _gwNameCtrl.dispose();
    _gwCodeCtrl.dispose();
    _searchCtrl.dispose();
    super.dispose();
  }

  static String _d2s(double? v) => v == null ? '' : _trimDouble(v);

  static String _trimDouble(double v) {
    final String s = v.toString();
    return s.contains('.')
        ? s.replaceFirst(RegExp(r'0+$'), '').replaceFirst(RegExp(r'\.$'), '')
        : s;
  }

  void _toast(String message, {bool error = false}) {
    if (!mounted) return;
    AppToast.show(context, message, error: error);
  }

  // ------------------------------------------------------------ 各字段保存
  void _saveHost() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    widget.settings.rtlHost = _hostCtrl.text;
    _toast(l10n.toastHostSaved);
  }

  void _savePort() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final int? port = int.tryParse(_portCtrl.text.trim());
    if (port == null) {
      _toast(l10n.toastPortInvalid, error: true);
      return;
    }
    try {
      widget.settings.rtlPort = port;
      _toast(l10n.toastPortSaved);
    } on FormatException catch (e) {
      // 越界原因由 setter 给中文 FormatException；界面统一用本地化端口提示，
      // 原始详情只写日志，避免英文/日文界面弹出中文原文。
      debugPrint('SettingsPage: port save rejected: $e');
      _toast(l10n.toastPortInvalid, error: true);
    }
  }

  void _saveControlHubHost() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    widget.settings.controlHubHost = _chHostCtrl.text;
    _toast(l10n.toastChHostSaved);
  }

  void _saveControlHubPort() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final int? port = int.tryParse(_chPortCtrl.text.trim());
    if (port == null) {
      _toast(l10n.toastPortInvalid, error: true);
      return;
    }
    try {
      widget.settings.controlHubPort = port;
      _toast(l10n.toastChPortSaved);
    } on FormatException catch (e) {
      // 越界原因由 setter 给中文 FormatException；界面统一用本地化端口提示，
      // 原始详情只写日志，避免英文/日文界面弹出中文原文。
      debugPrint('SettingsPage: port save rejected: $e');
      _toast(l10n.toastPortInvalid, error: true);
    }
  }

  // 输入即静默落盘（不弹 toast）：Android 返回键收起键盘不会触发
  // onSubmitted / onEditingComplete，只在提交时保存会丢掉刚输入的地址
  // （实测缺陷：填完按返回键，频谱页仍显示「设置 rtl_tcp 地址」）。
  // 显式提交仍走 _saveX 给 toast 反馈；这里值没变就什么都不做。
  void _commitHost() {
    final String v = _hostCtrl.text.trim();
    if (v != widget.settings.rtlHost) widget.settings.rtlHost = v;
  }

  void _commitPort() {
    final int? port = int.tryParse(_portCtrl.text.trim());
    // 越界/半截输入不落盘（setter 会抛 FormatException），等用户改完整。
    if (port == null || port < 1 || port > 65535) return;
    if (port != widget.settings.rtlPort) widget.settings.rtlPort = port;
  }

  void _commitControlHubHost() {
    final String v = _chHostCtrl.text.trim();
    if (v != widget.settings.controlHubHost) widget.settings.controlHubHost = v;
  }

  void _commitControlHubPort() {
    final int? port = int.tryParse(_chPortCtrl.text.trim());
    if (port == null || port < 1 || port > 65535) return;
    if (port != widget.settings.controlHubPort) {
      widget.settings.controlHubPort = port;
    }
  }

  // ------------------------------------------------------------ 多设备网关
  /// 角色短标签（页面内文案，全部走 l10n）；未知角色原样显示，不硬塞成手持。
  String _roleLabel(AppLocalizations l10n, String role) {
    return switch (role) {
      'lens' => l10n.settingsGatewayRoleLens,
      'eyepiece' => l10n.settingsGatewayRoleEyepiece,
      'handheld' => l10n.settingsGatewayRoleHandheld,
      'headset' => l10n.settingsGatewayRoleHeadset,
      _ => role,
    };
  }

  /// 端口即输即存；越界/半截先不落盘。
  void _commitGatewayPort() {
    final int? port = int.tryParse(_gwPortCtrl.text.trim());
    if (port == null || port < 1 || port > 65535) return;
    if (port != widget.settings.deviceGatewayPort) {
      widget.settings.deviceGatewayPort = port;
    }
  }

  void _saveGatewayPort() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final int? port = int.tryParse(_gwPortCtrl.text.trim());
    if (port == null) {
      _toast(l10n.toastPortInvalid, error: true);
      return;
    }
    try {
      widget.settings.deviceGatewayPort = port;
      _toast(l10n.toastPortSaved);
    } on FormatException catch (e) {
      // 越界原因由 setter 给中文 FormatException；界面统一用本地化端口提示，
      // 原始详情只写日志，避免英文/日文界面弹出中文原文。
      debugPrint('SettingsPage: port save rejected: $e');
      _toast(l10n.toastPortInvalid, error: true);
    }
  }

  Future<void> _discoverDesktop() async {
    if (_gwDiscovering) return;
    setState(() {
      _gwDiscovering = true;
      _gwDiscoverAttempted = false;
      _gwFound = const <DiscoveredDesktop>[];
    });
    List<DiscoveredDesktop> found;
    try {
      found = await (widget.lanDiscovery ?? LanDesktopDiscovery()).discover();
    } catch (_) {
      found = const <DiscoveredDesktop>[];
    }
    if (!mounted) return;
    setState(() {
      _gwDiscovering = false;
      _gwDiscoverAttempted = true;
      _gwFound = found;
    });
  }

  void _applyDiscoveredDesktop(DiscoveredDesktop d) {
    setState(() {
      _chHostCtrl.text = d.host;
      _gwPortCtrl.text = '${d.port}';
      widget.settings.controlHubHost = d.host;
      widget.settings.deviceGatewayPort = d.port;
      _lastGatewayHost = d.host;
      _lastGatewayPort = d.port;
    });
    _toast(
      AppLocalizations.of(context)!.settingsGatewayApplied(d.host, '${d.port}'),
    );
  }

  Future<void> _nfcReadGateway() async {
    if (_gwNfcBusy) return;
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final NfcGatewayService svc =
        widget.nfcGateway ?? const NfcGatewayService();
    if (!await svc.isAvailable()) {
      if (mounted) _toast(l10n.settingsGatewayNfcUnavailable, error: true);
      return;
    }
    if (!mounted) return;
    setState(() => _gwNfcBusy = true);
    final NfcConnectResult r = await svc.read();
    if (!mounted) return;
    setState(() => _gwNfcBusy = false);
    if (r.status == 'read') {
      final NfcGatewayConfig? cfg = parseNfcGatewayUri(r.text ?? '');
      if (cfg == null) {
        _toast(l10n.settingsGatewayNfcInvalid, error: true);
        return;
      }
      if (cfg.discover) {
        await _discoverDesktop();
        return;
      }
      _applyDiscoveredDesktop(
        DiscoveredDesktop(
          host: cfg.host,
          port: cfg.port,
          name: cfg.name ?? 'NFC',
        ),
      );
    } else if (r.status == 'timeout') {
      _toast(l10n.settingsGatewayNfcTimeout, error: true);
    } else if (r.status == 'unavailable' || r.status == 'disabled') {
      _toast(l10n.settingsGatewayNfcUnavailable, error: true);
    } else if (r.status == 'cancelled') {
      return;
    } else {
      _toast(l10n.settingsGatewayNfcInvalid, error: true);
    }
  }

  Future<void> _nfcWriteGateway() async {
    if (_gwNfcBusy) return;
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final String host = _chHostCtrl.text.trim();
    final int? port = int.tryParse(_gwPortCtrl.text.trim());
    final bool hostOk =
        host.isNotEmpty &&
        host.length <= 253 &&
        RegExp(r'^[A-Za-z0-9._-]+$').hasMatch(host);
    if (!hostOk || port == null || port < 1 || port > 65535) {
      _toast(l10n.settingsGatewayNfcWriteNeedEndpoint, error: true);
      return;
    }
    final NfcGatewayService svc =
        widget.nfcGateway ?? const NfcGatewayService();
    if (!await svc.isAvailable()) {
      if (mounted) _toast(l10n.settingsGatewayNfcUnavailable, error: true);
      return;
    }
    final String uri = buildNfcGatewayUri(host: host, port: port);
    if (!mounted) return;
    setState(() => _gwNfcBusy = true);
    final NfcConnectResult r = await svc.write(uri);
    if (!mounted) return;
    setState(() => _gwNfcBusy = false);
    if (r.status == 'written') {
      _toast(l10n.settingsGatewayNfcWritten(uri));
    } else if (r.status == 'timeout') {
      _toast(l10n.settingsGatewayNfcTimeout, error: true);
    } else if (r.status == 'unavailable' || r.status == 'disabled') {
      _toast(l10n.settingsGatewayNfcUnavailable, error: true);
    } else if (r.status == 'cancelled') {
      return;
    } else {
      _toast(l10n.settingsGatewayNfcWriteFailed, error: true);
    }
  }

  DeviceGatewayClient _gatewayClient({String? host, int? port}) {
    final String resolvedHost = (host ?? widget.settings.controlHubHost).trim();
    final SettingsService s = widget.settings;
    final int resolvedPort = port ?? s.deviceGatewayPort;
    final DeviceGatewayClient Function(String, int)? builder =
        widget.gatewayClientBuilder;
    return builder != null
        ? builder(resolvedHost, resolvedPort)
        : DeviceGatewayClient(host: resolvedHost, port: resolvedPort);
  }

  /// 端点或凭据变化时，令所有在途网关请求失效并释放按钮。
  ///
  /// 仅比较网关实际使用的 host/port/token；ControlHub 端口不参与网关请求。
  void _handleGatewaySettingsChanged() {
    if (!mounted) return;
    final SettingsService s = widget.settings;
    final String host = s.controlHubHost.trim();
    final int port = s.deviceGatewayPort;
    final String token = s.deviceGatewayToken;
    if (host == _lastGatewayHost &&
        port == _lastGatewayPort &&
        token == _lastGatewayToken) {
      return;
    }
    _lastGatewayHost = host;
    _lastGatewayPort = port;
    _lastGatewayToken = token;
    _gatewayPairGeneration++;
    if (_gatewayActionBusy) {
      setState(() => _gatewayActionBusy = false);
    }
  }

  bool _isCurrentGatewayRequest(
    ({String host, int port, String token, int generation}) request,
  ) {
    final SettingsService s = widget.settings;
    return mounted &&
        request.generation == _gatewayPairGeneration &&
        s.controlHubHost.trim() == request.host &&
        s.deviceGatewayPort == request.port &&
        s.deviceGatewayToken == request.token;
  }

  /// 六个只读 GET 的公共并发/代次守卫；解析与 UI 提交仍由各端点负责。
  Future<void> _runGatewayGet<T>({
    required AppLocalizations l10n,
    required Future<Map<String, dynamic>> Function(
      ({String host, int port, String token, int generation}) request,
    )
    send,
    required T Function(Map<String, dynamic> data) parse,
    required void Function(T value) commit,
    required String Function(DeviceGatewayException error) errorText,
  }) async {
    if (_gatewayActionBusy) return;
    final SettingsService s = widget.settings;
    final String host = s.controlHubHost.trim();
    if (host.isEmpty) {
      _toast(l10n.settingsGatewayHostMissing, error: true);
      return;
    }
    final ({String host, int port, String token, int generation}) request = (
      host: host,
      port: s.deviceGatewayPort,
      token: s.deviceGatewayToken,
      generation: _gatewayPairGeneration,
    );
    setState(() => _gatewayActionBusy = true);
    try {
      final Map<String, dynamic> data = await send(request);
      if (!_isCurrentGatewayRequest(request)) return;
      commit(parse(data));
    } on DeviceGatewayException catch (e) {
      if (!_isCurrentGatewayRequest(request)) return;
      _toast(errorText(e), error: true);
      if (_isCurrentGatewayRequest(request)) {
        _invalidateGatewayAuthorizationIfNeeded(e, request.token);
      }
    } finally {
      if (_isCurrentGatewayRequest(request)) {
        setState(() => _gatewayActionBusy = false);
      }
    }
  }

  void _invalidateGatewayAuthorizationIfNeeded(
    DeviceGatewayException error,
    String requestedToken,
  ) {
    if (error.status == 401 &&
        widget.settings.deviceGatewayToken == requestedToken) {
      widget.settings.invalidateDeviceGatewayAuthorization();
    }
  }

  void _selectGatewayRole(String? role) {
    if (role == null || role == _requestedGatewayRole) return;
    setState(() {
      _gwRoleDraft = role;
      // 角色变化使在途配对失效，并释放旧请求占用的 busy。
      _gatewayPairGeneration++;
      _gatewayActionBusy = false;
    });
  }

  /// 用配对码把本机绑定为所选角色；成功即把整份回执落安全存储/设置。
  Future<void> _pairGateway() async {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    if (_gatewayActionBusy) return;
    final SettingsService s = widget.settings;
    if (s.controlHubHost.trim().isEmpty) {
      _toast(l10n.settingsGatewayHostMissing, error: true);
      return;
    }
    final String name = _gwNameCtrl.text.trim();
    if (name.isEmpty) {
      _toast(l10n.toastGatewayNameRequired, error: true);
      return;
    }
    final String code = _gwCodeCtrl.text.trim();
    if (!RegExp(r'^\d{6}$').hasMatch(code)) {
      _toast(l10n.toastGatewayCodeInvalid, error: true);
      return;
    }
    final String host = s.controlHubHost.trim();
    final int port = s.deviceGatewayPort;
    final String role = _requestedGatewayRole;
    final int pairGeneration = ++_gatewayPairGeneration;
    bool pairRequestCurrent() =>
        mounted &&
        pairGeneration == _gatewayPairGeneration &&
        s.controlHubHost.trim() == host &&
        s.deviceGatewayPort == port &&
        _requestedGatewayRole == role &&
        _gwNameCtrl.text.trim() == name;
    setState(() => _gatewayActionBusy = true);
    try {
      final Map<String, dynamic> out = await _gatewayClient(
        host: host,
        port: port,
      ).pair(code: code, deviceName: name, role: role);
      if (!pairRequestCurrent()) return;

      // 自定义 clientBuilder 也可能返回畸形回执：落盘前再次独立校验。
      final DeviceGatewayPairReceipt receipt = validateDeviceGatewayPairReceipt(
        out,
        requestedRole: role,
      );
      final String? confirmedName = receipt.deviceName;
      if (confirmedName == null) {
        throw const DeviceGatewayException('配对回执缺少有效的设备名，未保存任何凭据', status: 200);
      }
      if (!pairRequestCurrent()) return;
      await s.confirmDeviceGatewayPairing(
        token: receipt.token,
        deviceId: receipt.deviceId,
        deviceName: confirmedName,
        role: receipt.role,
      );
      if (!mounted ||
          s.controlHubHost.trim() != host ||
          s.deviceGatewayPort != port ||
          _requestedGatewayRole != role ||
          _gwNameCtrl.text.trim() != name ||
          s.deviceGatewayToken != receipt.token) {
        return;
      }
      // confirm 的通知会推进代次；这里只提交本次成功对应的草稿/code。
      setState(() {
        _gwRoleDraft = null;
        _gatewayActionBusy = false;
      });
      _gwCodeCtrl.clear();
      _gwNameCtrl.text = confirmedName;
      _toast(l10n.toastGatewayPaired);
      unawaited(AppHaptics.success());
    } on DeviceGatewayException catch (e) {
      if (!pairRequestCurrent()) return;
      _toast(l10n.toastGatewayPairFailed(deviceGatewayErrorMessage(e, l10n)), error: true);
    } catch (_) {
      if (!pairRequestCurrent()) return;
      _toast(l10n.gatewayPairFailedGeneric, error: true);
    } finally {
      if (mounted && pairGeneration == _gatewayPairGeneration) {
        setState(() => _gatewayActionBusy = false);
      }
    }
  }

  /// 解除配对：清掉本机 token（桌面名册侧由权威端自行清理）。
  void _unpairGateway() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    _gatewayPairGeneration++;
    widget.settings.deviceGatewayToken = '';
    widget.settings.clearDeviceGatewayAuthorizationFailure();
    setState(() {
      _gwCodeCtrl.clear();
      _gwPanoramaText = null;
      _gwRosterText = null;
      _gwPassesText = null;
      _gwSpectrumText = null;
      _gwFuseText = null;
      _gwPosesText = null;
    });
    _toast(l10n.toastGatewayUnpaired);
  }

  /// 取回权威端名册：只显示角色/设备名，不展示任何凭据。
  Future<void> _fetchRoster() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    return _runGatewayGet<String>(
      l10n: l10n,
      send: (request) => _gatewayClient(
        host: request.host,
        port: request.port,
      ).roster(request.token),
      parse: (Map<String, dynamic> data) {
        final Object? rawDevices = data['devices'];
        final List<Object?> devices = rawDevices is List
            ? rawDevices
            : const <Object?>[];
        String text;
        if (devices.isEmpty) {
          text = l10n.settingsGatewayRosterEmpty;
        } else {
          final List<String> items = <String>[];
          for (final Object? raw in devices) {
            if (raw is! Map) continue;
            final String role = _roleLabel(l10n, '${raw['role'] ?? ''}');
            final String name = '${raw['name'] ?? ''}'.trim();
            items.add(name.isEmpty ? role : '$role · $name');
          }
          text = l10n.settingsGatewayRosterSummary(
            '${devices.length}',
            items.join('，'),
          );
        }
        return text;
      },
      commit: (String text) => setState(() => _gwRosterText = text),
      errorText: (DeviceGatewayException e) =>
          l10n.toastGatewayPairFailed(deviceGatewayErrorMessage(e, l10n)),
    );
  }

  /// 取回全景摘要：站址 / 太阳高度 / 缺项如实展示，缺项不猜。
  Future<void> _fetchPanorama() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    return _runGatewayGet<String>(
      l10n: l10n,
      send: (request) => _gatewayClient(
        host: request.host,
        port: request.port,
      ).panorama(request.token),
      parse: (Map<String, dynamic> data) {
        String siteText = '—';
        final Object? site = data['site'];
        if (site is Map) {
          final Object? lat = site['lat_deg'];
          final Object? lon = site['lon_deg'];
          if (lat is num && lon is num) {
            siteText = '${lat.toStringAsFixed(2)}, ${lon.toStringAsFixed(2)}';
          }
        }
        String sunAlt = '—';
        final Object? sun = data['sun'];
        if (sun is Map && sun['alt_deg'] is num) {
          sunAlt = (sun['alt_deg'] as num).toStringAsFixed(1);
        }
        // 天气：已知就报云量；缺测就写「未知」，不拿晴/多云当默认值。
        final Object? weather = data['weather'];
        String weatherText = l10n.settingsGatewayUnknown;
        if (weather is Map &&
            weather['known'] == true &&
            weather['cloud_cover_pct'] is num) {
          weatherText = l10n.settingsGatewayWeatherCloud(
            (weather['cloud_cover_pct'] as num).toStringAsFixed(0),
          );
        }
        // 空间天气：known=false 时仍可能有部分数值（F10.7/SSN/X 射线），
        // 有就列出来并标「不完整」，一项都没有才写「未知」。
        final Object? sw = data['space_weather'];
        String spaceText = l10n.settingsGatewayUnknown;
        if (sw is Map) {
          final List<String> parts = <String>[];
          if (sw['kp'] is num) {
            parts.add(l10n.settingsGatewaySpaceKp('${sw['kp']}'));
          }
          if (sw['f107'] is num) {
            parts.add(
              l10n.settingsGatewaySpaceF107(
                (sw['f107'] as num).toStringAsFixed(1),
              ),
            );
          }
          if (sw['ssn'] is num) {
            parts.add(
              l10n.settingsGatewaySpaceSsn(
                (sw['ssn'] as num).toStringAsFixed(1),
              ),
            );
          }
          final Object? xray = sw['xray_class'];
          if (xray is String && xray.trim().isNotEmpty) {
            parts.add(l10n.settingsGatewaySpaceXray(xray.trim()));
          }
          if (parts.isNotEmpty) {
            spaceText = sw['known'] == true
                ? parts.join(' · ')
                : l10n.settingsGatewaySpacePartial(parts.join(' · '));
          }
        }
        final Object? missingRaw = data['missing'];
        final List<String> missing = missingRaw is List
            ? missingRaw.map((Object? e) => e.toString()).toList()
            : const <String>[];
        final String summary = l10n.settingsGatewayPanoramaSummary(
          siteText,
          sunAlt,
          weatherText,
          spaceText,
          _stargazingIndexText(data, l10n),
          missing.isEmpty ? '—' : missing.join(', '),
        );
        final String astro = _astroText(data, l10n);
        return astro.isEmpty ? summary : '$summary · $astro';
      },
      commit: (String summary) => setState(() => _gwPanoramaText = summary),
      errorText: (DeviceGatewayException e) =>
          l10n.toastGatewayPairFailed(deviceGatewayErrorMessage(e, l10n)),
    );
  }

  String _stargazingIndexText(
    Map<String, dynamic> data,
    AppLocalizations l10n,
  ) {
    String unknown() {
      final Object? tonight = data['tonight'];
      final Object? index = tonight is Map ? tonight['index'] : null;
      final Object? reason = index is Map ? index['reason'] : null;
      if (reason is String && reason.trim().isNotEmpty) {
        return '${l10n.settingsGatewayIndexUnknown} · ${reason.trim()}';
      }
      return l10n.settingsGatewayIndexUnknown;
    }

    final Object? tonight = data['tonight'];
    final Object? index = tonight is Map ? tonight['index'] : null;
    if (index is! Map) return unknown();
    final Object? score = index['score'];
    final Object? level = index['level'];
    if (index['known'] != true ||
        score is! num ||
        !score.isFinite ||
        score < 0 ||
        score > 100 ||
        level is! String) {
      return unknown();
    }
    final String? levelText;
    switch (level) {
      case 'excellent':
        levelText = l10n.settingsGatewayIndexExcellent;
        break;
      case 'good':
        levelText = l10n.settingsGatewayIndexGood;
        break;
      case 'fair':
        levelText = l10n.settingsGatewayIndexFair;
        break;
      case 'poor':
        levelText = l10n.settingsGatewayIndexPoor;
        break;
      case 'bad':
        levelText = l10n.settingsGatewayIndexBad;
        break;
      default:
        levelText = null;
    }
    if (levelText == null) return unknown();
    final Object? rawDetail = index['text'];
    final String detail = rawDetail is String && rawDetail.trim().isNotEmpty
        ? ' · ${rawDetail.trim()}'
        : '';
    return l10n.settingsGatewayIndexKnown(
      score.toStringAsFixed(1),
      levelText,
      detail,
    );
  }

  String _astroText(Map<String, dynamic> data, AppLocalizations l10n) {
    final Object? tonight = data['tonight'];
    if (tonight is! Map || !tonight.containsKey('astro')) return '';
    final Object? astro = tonight['astro'];
    if (astro is! Map) return l10n.settingsGatewayAstroUnknown;
    final Object? rawDetail = astro['text'];
    if (astro['known'] == true &&
        rawDetail is String &&
        rawDetail.trim().isNotEmpty) {
      final Object? rawAt = astro['at'];
      final Object? rawSource = astro['source'];
      final String at = rawAt is String && rawAt.trim().isNotEmpty
          ? rawAt.trim()
          : '—';
      final String source = rawSource is String && rawSource.trim().isNotEmpty
          ? rawSource.trim()
          : '—';
      return l10n.settingsGatewayAstroKnown(rawDetail.trim(), at, source);
    }
    final Object? reason = astro['reason'];
    if (reason is String && reason.trim().isNotEmpty) {
      return '${l10n.settingsGatewayAstroUnknown} · ${reason.trim()}';
    }
    return l10n.settingsGatewayAstroUnknown;
  }

  /// 手动读取桌面状态：只调用应用级 controller，不在这里创建轮询或快照。
  Future<void> _refreshStatus(DeviceGatewayStatusController status) async {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    if (_gatewayActionBusy || status.busy) return;
    await status.refresh(automatic: false);
    if (!mounted) return;
    final String? error = status.lastError;
    if (error != null) {
      _toast(l10n.toastGatewayStatusFailed(error), error: true);
    }
  }

  /// 取回权威端过境预报（本地 TLE 离线 SGP4）；只列前 3 条，不补假过境。
  Future<void> _fetchPasses() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    return _runGatewayGet<String>(
      l10n: l10n,
      send: (request) => _gatewayClient(
        host: request.host,
        port: request.port,
      ).passes(request.token),
      parse: (Map<String, dynamic> data) {
        final Object? raw = data['passes'];
        final List<Object?> passes = raw is List ? raw : const <Object?>[];
        String text;
        if (passes.isEmpty) {
          text = l10n.settingsGatewayPassesEmpty;
        } else {
          final List<String> items = <String>[];
          for (final Object? entry in passes.take(3)) {
            if (entry is! Map) continue;
            final String name = '${entry['name'] ?? ''}'.trim();
            final String alt = entry['max_alt_deg'] is num
                ? (entry['max_alt_deg'] as num).toStringAsFixed(0)
                : '—';
            items.add(
              l10n.settingsGatewayPassesItem(
                name.isEmpty ? '—' : name,
                _shortUtc(entry['rise_utc']),
                alt,
              ),
            );
          }
          final Object? countRaw = data['count'];
          // count 是窗口内过境总数，列表只带前几条：总数更大就加省略号，
          // 否则「过境（5 次）：A，B」会像把其余三次弄丢了。
          final int count = countRaw is num ? countRaw.toInt() : passes.length;
          final String listed =
              count > items.length ? '${items.join('，')} …' : items.join('，');
          text = l10n.settingsGatewayPassesSummary('$count', listed);
        }
        // 筛选口径（窗口/最低仰角）：与头显「今晚」抬头同一信息，缺字段不写。
        final String? criteria = formatPassCriteria(
          data['hours'],
          data['min_alt_deg'],
          l10n,
        );
        if (criteria != null) text = '$text · $criteria';
        // TLE 龄：知道就说知道，老网关没给（null）就不写，绝不编一个年龄。
        final String? ageText = formatTleAge(data['tle_age_hours'], l10n);
        if (ageText != null) text = '$text · $ageText';
        return text;
      },
      commit: (String text) => setState(() => _gwPassesText = text),
      errorText: (DeviceGatewayException e) =>
          l10n.toastGatewayPassesFailed(deviceGatewayErrorMessage(e, l10n)),
    );
  }

  /// 取回权威端频谱快照：单帧只读、不是流；没有可读帧时服务端 503，这里如实报。
  ///
  /// 功率是相对幅度（非 dBm）；非有限 bin 在服务端就是 null，不按 0 dB 重算峰值。
  Future<void> _fetchSpectrum() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    return _runGatewayGet<String>(
      l10n: l10n,
      send: (request) => _gatewayClient(
        host: request.host,
        port: request.port,
      ).spectrum(request.token),
      parse: (Map<String, dynamic> data) {
        final String mode = data['realtime'] == true
            ? l10n.settingsGatewaySpectrumModeRealtime
            : l10n.settingsGatewaySpectrumModeSnapshot;
        final String center = _mhz(data['center_freq_hz'], 3);
        final String rate = _mhz(data['sample_rate_hz'], 2);
        final Object? binsRaw = data['bins'];
        final String bins = binsRaw is num ? binsRaw.toInt().toString() : '—';
        final Object? peakFreq = data['peak_freq_hz'];
        final Object? peakPower = data['peak_power_db'];
        final String peak = peakFreq is num && peakPower is num
            ? l10n.settingsGatewaySpectrumPeak(
                _mhz(peakFreq, 3),
                peakPower.toStringAsFixed(1),
              )
            : l10n.settingsGatewaySpectrumNoPeak;
        final Object? noise = data['noise_floor_db'];
        final String noiseText = noise is num ? noise.toStringAsFixed(1) : '—';
        final Object? age = data['age_s'];
        final String ageText = age is num
            ? l10n.settingsGatewaySpectrumAge(age.toStringAsFixed(1))
            : l10n.settingsGatewaySpectrumAgeUnknown;
        final List<String> notes = <String>[];
        if (data['stale'] == true) notes.add(l10n.settingsGatewaySpectrumStale);
        final Object? powers = data['powers_db'];
        if (powers is List) {
          final int nullBins = powers.where((Object? e) => e == null).length;
          if (nullBins > 0) {
            notes.add(l10n.settingsGatewaySpectrumNullBins('$nullBins'));
          }
        }
        String summary = l10n.settingsGatewaySpectrumSummary(
          mode,
          center,
          rate,
          bins,
          peak,
          noiseText,
          ageText,
        );
        if (notes.isNotEmpty) summary = '$summary · ${notes.join(' · ')}';
        return summary;
      },
      commit: (String summary) => setState(() => _gwSpectrumText = summary),
      errorText: (DeviceGatewayException e) =>
          l10n.toastGatewaySpectrumFailed(deviceGatewayErrorMessage(e, l10n)),
    );
  }

  /// 取回权威端融合位姿：不可用时只转述 reason，绝不用旧值或猜测补位。
  Future<void> _fetchFuse() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    return _runGatewayGet<String>(
      l10n: l10n,
      send: (request) => _gatewayClient(
        host: request.host,
        port: request.port,
      ).fuse(request.token),
      parse: (Map<String, dynamic> data) {
        String text;
        if (data['valid'] == true) {
          final Object? obs = data['observations'];
          final Object? az = data['az_deg'];
          final Object? alt = data['alt_deg'];
          final Object? acc = data['accuracy_deg'];
          final Object? sources = data['sources'];
          text = l10n.settingsGatewayFuseSummary(
            obs is num ? obs.toInt().toString() : '—',
            '${data['level'] ?? '—'}',
            az is num ? az.toStringAsFixed(1) : '—',
            alt is num ? alt.toStringAsFixed(1) : '—',
            acc is num ? acc.toStringAsFixed(2) : '—',
            sources is List && sources.isNotEmpty
                ? sources.map((Object? e) => '$e').join(', ')
                : '—',
          );
        } else {
          final String reason = '${data['reason'] ?? ''}'.trim();
          text = l10n.settingsGatewayFuseUnavailable(
            reason.isEmpty ? l10n.settingsGatewayFuseNoReason : reason,
          );
        }
        return text;
      },
      commit: (String text) => setState(() => _gwFuseText = text),
      errorText: (DeviceGatewayException e) =>
          l10n.toastGatewayFuseFailed(deviceGatewayErrorMessage(e, l10n)),
    );
  }

  /// 取回逐设备位姿：一条设备一行；目镜的识别结果跟在同行末尾（单列、不融合）。
  Future<void> _fetchPoses() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    return _runGatewayGet<String>(
      l10n: l10n,
      send: (request) => _gatewayClient(
        host: request.host,
        port: request.port,
      ).poses(request.token),
      parse: (Map<String, dynamic> data) {
        final Object? raw = data['poses'];
        final List<Object?> poses = raw is List ? raw : const <Object?>[];
        String text;
        if (poses.isEmpty) {
          text = l10n.settingsGatewayPosesEmpty;
        } else {
          final List<String> items = <String>[];
          for (final Object? entry in poses) {
            if (entry is! Map) continue;
            final String role = _roleLabel(l10n, '${entry['role'] ?? ''}');
            String numText(Object? v, int digits) =>
                v is num ? v.toStringAsFixed(digits) : '—';
            String item = l10n.settingsGatewayPoseItem(
              role,
              numText(entry['az_deg'], 1),
              numText(entry['alt_deg'], 1),
              numText(entry['accuracy_deg'], 1),
            );
            final Object? id = entry['identification'];
            if (id is Map) {
              final String name = '${id['name'] ?? ''}'.trim();
              if (name.isNotEmpty) {
                item += l10n.settingsGatewayPoseIdentification(
                  name,
                  id['hip'] is num ? '${id['hip']}' : '—',
                  numText(id['separation_deg'], 2),
                );
              }
            }
            items.add(item);
          }
          text = l10n.settingsGatewayPosesSummary(
            '${items.length}',
            items.join('；'),
          );
        }
        return text;
      },
      commit: (String text) => setState(() => _gwPosesText = text),
      errorText: (DeviceGatewayException e) =>
          l10n.toastGatewayPosesFailed(deviceGatewayErrorMessage(e, l10n)),
    );
  }

  /// Hz → MHz 定点；缺失/非数字回 `—`，不拿 0 顶替。
  static String _mhz(Object? raw, int digits) =>
      raw is num ? (raw / 1000000).toStringAsFixed(digits) : '—';

  /// ISO UTC → `HH:mmZ`；解析不了就原样回显，不猜时区。
  static String _shortUtc(Object? raw) {
    if (raw is! String || raw.trim().isEmpty) return '—';
    final DateTime? dt = DateTime.tryParse(raw);
    if (dt == null) return raw;
    final DateTime utc = dt.toUtc();
    String two(int v) => v.toString().padLeft(2, '0');
    return '${two(utc.hour)}:${two(utc.minute)}Z';
  }

  void _saveApiKey() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final String value = _keyMasked ? _apiKey : _keyCtrl.text.trim();
    widget.settings.apiKey = value;
    setState(() {
      _keyMasked = true;
      _obscureKey = true;
      _keyCtrl.text = _masked(value);
    });
    _toast(value.isEmpty ? l10n.toastApiKeyCleared : l10n.toastApiKeySaved);
  }

  void _saveModel() {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    widget.settings.apiModel = _modelCtrl.text.trim();
    _toast(l10n.toastModelSaved);
  }

  void _saveCoordinate(
    TextEditingController ctrl,
    void Function(double?) set, {
    double? lo,
    double? hi,
    String? rangeError,
  }) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final String raw = ctrl.text.trim();
    if (raw.isEmpty) {
      set(null);
      _toast(l10n.toastCoordCleared);
      return;
    }
    final double? v = double.tryParse(raw);
    if (v == null || !v.isFinite) {
      _toast(l10n.toastCoordInvalid(raw), error: true);
      return;
    }
    if ((lo != null && v < lo) || (hi != null && v > hi)) {
      _toast(rangeError ?? l10n.toastCoordInvalid(raw), error: true);
      return;
    }
    set(v);
    _toast(l10n.toastCoordSaved);
  }

  /// 输入即静默落盘：不按键盘「完成」、直接切走也不丢坐标。
  ///
  /// 空串/半截输入（如「-」「40.」）先不写，也不弹 toast；等用户输入完整
  /// 数字后再落盘。越界值（纬度超出 ±90 / 经度超出 ±180）同样不落盘，
  /// 留在输入框里等用户改正。清空仍走 [_saveCoordinate]（提交时空值 = 清除坐标）。
  void _saveCoordinateSilent(
    TextEditingController ctrl,
    void Function(double?) set, {
    double? lo,
    double? hi,
  }) {
    final String raw = ctrl.text.trim();
    if (raw.isEmpty) return;
    final double? v = double.tryParse(raw);
    if (v == null || !v.isFinite) return;
    if ((lo != null && v < lo) || (hi != null && v > hi)) return;
    set(v);
  }

  // ------------------------------------------------------------ 自动定位
  /// 定位权限前置理由：先说清为什么用定位（过境/可见星/罗盘，仅本机），
  /// 用户同意后再触发系统授权弹窗；被拒后再次点定位仍会先看到这一页。
  Future<bool> _confirmLocationRationale(AppLocalizations l10n) async {
    final bool? ok = await showDialog<bool>(
      context: context,
      builder: (BuildContext ctx) => AlertDialog(
        title: Text(l10n.locationRationaleTitle),
        content: Text(l10n.locationRationaleBody),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(false),
            child: Text(l10n.locationRationaleCancel),
          ),
          FilledButton(
            onPressed: () => Navigator.of(ctx).pop(true),
            child: Text(l10n.locationRationaleContinue),
          ),
        ],
      ),
    );
    return ok ?? false;
  }

  Future<void> _locate() async {
    // 文案在异步间隙之前取定（use_build_context_synchronously 口径）。
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    setState(() => _locating = true);
    try {
      final bool serviceEnabled = await Geolocator.isLocationServiceEnabled();
      if (!serviceEnabled) {
        _toast(l10n.toastLocationServiceOff, error: true);
        return;
      }
      LocationPermission permission = await Geolocator.checkPermission();
      if (permission == LocationPermission.denied) {
        if (!mounted) return;
        if (!await _confirmLocationRationale(l10n)) return;
        permission = await Geolocator.requestPermission();
      }
      if (permission == LocationPermission.deniedForever) {
        // 永久拒绝只能去系统设置里改：直接把权限页打开，用户回来再点定位。
        await Geolocator.openAppSettings();
        if (!mounted) return;
        _toast(l10n.toastLocationDenied, error: true);
        return;
      }
      if (permission == LocationPermission.denied) {
        _toast(l10n.toastLocationDenied, error: true);
        return;
      }
      // 没有超时的话室内/无星环境里转圈可能永远不停。
      final Position pos = await Geolocator.getCurrentPosition(
        locationSettings: const LocationSettings(
          timeLimit: Duration(seconds: 15),
        ),
      );
      if (!mounted) return;
      widget.settings.stationLat = pos.latitude;
      widget.settings.stationLon = pos.longitude;
      widget.settings.stationAlt = pos.altitude;
      _latCtrl.text = _d2s(pos.latitude);
      _lonCtrl.text = _d2s(pos.longitude);
      _altCtrl.text = _d2s(pos.altitude);
      _toast(l10n.toastLocationSaved);
    } on TimeoutException {
      _toast(l10n.toastLocationTimeout, error: true);
    } on LocationServiceDisabledException {
      _toast(l10n.toastLocationServiceOff, error: true);
    } on PermissionDeniedException {
      _toast(l10n.toastLocationDenied, error: true);
    } catch (e) {
      // 不把 PlatformException/Geolocator 错误码原文直接甩给用户，只给可操作提示。
      debugPrint('SettingsPage: location failed: $e');
      _toast(l10n.toastLocationFailed(l10n.toastLocationFailedHint), error: true);
    } finally {
      if (mounted) setState(() => _locating = false);
    }
  }

  // ------------------------------------------------------------ 音频
  Widget _audioRow(SettingsService s) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final bool muted = s.muted;
    final double shown = muted ? 0.0 : s.volume;
    return Row(
      children: <Widget>[
        IconButton(
          tooltip: muted ? l10n.settingsUnmute : l10n.settingsMute,
          icon: Icon(
            muted || s.volume == 0
                ? Icons.volume_off_outlined
                : Icons.volume_up_outlined,
          ),
          onPressed: () => setState(() => s.muted = !muted),
        ),
        Expanded(
          child: Slider(
            value: shown,
            min: 0,
            max: 1,
            divisions: 20,
            label: '${(shown * 100).round()}%',
            onChanged: (double v) {
              setState(() {
                if (muted && v > 0) s.muted = false;
                s.volume = v;
              });
            },
          ),
        ),
        // 音量百分比定宽列：3 位数字右对齐所需宽度（≥ touchMin 的读位列，
        // 取触控最小宽 token 派生，禁裸写 44）。
        SizedBox(
          width: AppTokens.touchMin,
          child: Text(
            '${(shown * 100).round()}%',
            style: AppTokens.auxiliary,
            textAlign: TextAlign.right,
          ),
        ),
      ],
    );
  }

  Widget _muteSwitch(SettingsService s) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    return Row(
      children: <Widget>[
        Expanded(child: Text(l10n.settingsMute, style: AppTokens.body)),
        Switch(
          value: s.muted,
          onChanged: (bool v) => setState(() => s.muted = v),
        ),
      ],
    );
  }

  // ------------------------------------------------- 本站位置摘要 / 语言名
  /// 本站位置生效摘要（坐标方向后缀在本地拼好，交给文案模板排版）。
  String _coordinateText(AppLocalizations l10n) {
    final SettingsService s = widget.settings;
    if (!s.hasManualStation) {
      return l10n.settingsCoordUnset;
    }
    final String latDir = s.stationLat! >= 0 ? 'N' : 'S';
    final String lonDir = s.stationLon! >= 0 ? 'E' : 'W';
    return l10n.settingsCoordActive(
      '${s.stationLat!.abs().toStringAsFixed(4)}°$latDir',
      '${s.stationLon!.abs().toStringAsFixed(4)}°$lonDir',
      _trimDouble(s.stationAlt!),
    );
  }

  /// 语言名按「各语言自称」显示（简体中文 / English / 日本語），不随 UI 语言翻译。
  String _languageName(AppLocalizations l10n, String code) {
    return switch (code) {
      'zh' => l10n.languageNameZh,
      'en' => l10n.languageNameEn,
      'ja' => l10n.languageNameJa,
      _ => code,
    };
  }

  /// 顶部分区索引的稳定 ID 顺序（与页面 _section 顺序一致；不重排分区）。
  static const List<String> _sectionIds = <String>[
    'rtl_tcp',
    'control_hub',
    'device_gateway',
    'device_info',
    'timing',
    'audio',
    'ai',
    'agent',
    'station',
    'language',
    'appearance',
    'about',
  ];

  GlobalKey _sectionKeyFor(String id) => switch (id) {
    'rtl_tcp' => _rtlSectionKey,
    'control_hub' => _controlHubSectionKey,
    'device_gateway' => _gatewaySectionKey,
    'device_info' => _deviceInfoSectionKey,
    'timing' => _timingSectionKey,
    'audio' => _audioSectionKey,
    'ai' => _aiSectionKey,
    'agent' => _agentSectionKey,
    'station' => _stationSectionKey,
    'language' => _languageSectionKey,
    'about' => _aboutSectionKey,
    _ => _appearanceSectionKey,
  };

  String _sectionTitleFor(AppLocalizations l10n, String id) => switch (id) {
    'rtl_tcp' => l10n.settingsSectionRtlTcp,
    'control_hub' => l10n.settingsSectionControlHub,
    'device_gateway' => l10n.settingsSectionDeviceGateway,
    'device_info' => l10n.settingsSectionDeviceInfo,
    'timing' => l10n.settingsSectionTiming,
    'audio' => l10n.settingsSectionAudio,
    'ai' => l10n.settingsSectionAi,
    'agent' => l10n.settingsSectionAgent,
    'station' => l10n.settingsSectionStation,
    'language' => l10n.settingsSectionLanguage,
    'about' => l10n.settingsSectionAbout,
    _ => l10n.settingsSectionAppearance,
  };

  /// 分区搜索关键词索引（id 与 `_sectionIds` 一致）：中/英/日常用字段词，
  /// 对应各分区实际含有的输入项与开关；标题与 id 另行参与匹配。
  static const Map<String, List<String>> _sectionKeywords =
      <String, List<String>>{
        'rtl_tcp': <String>[
          'rtl_tcp',
          'rtl',
          'sdr',
          '主机',
          'host',
          '地址',
          'address',
          '端口',
          'port',
          '1234',
          '接收机',
          'receiver',
          'ホスト',
          'ポート',
          '受信機',
        ],
        'control_hub': <String>[
          'controlhub',
          'control hub',
          '桌面',
          'desktop',
          '远程',
          'remote',
          '解码',
          'decode',
          'decoder',
          'pocsag',
          'm17',
          'vor',
          '主机',
          'host',
          '端口',
          'port',
          'デスクトップ',
          'リモート',
          '復号',
        ],
        'device_gateway': <String>[
          '网关',
          'gateway',
          '配对',
          'pair',
          'pairing',
          'code',
          'token',
          '配对码',
          'nfc',
          '发现',
          'discover',
          '设备名',
          'name',
          '角色',
          'role',
          '全景',
          'panorama',
          '名册',
          'roster',
          '状态',
          'status',
          '过境',
          'passes',
          '解除',
          'unpair',
          'ゲートウェイ',
          'ペアリング',
          '役割',
        ],
        'device_info': <String>[
          '设备信息',
          'device',
          'info',
          '设备',
          '接收机',
          'receiver',
          '固件',
          'firmware',
          '版本',
          'version',
          '序列号',
          'serial',
          '采样率',
          'sample rate',
          '状态',
          'status',
          '機器',
          'ファームウェア',
          'バージョン',
        ],
        'timing': <String>[
          '时间',
          'time',
          'timing',
          '授时',
          'gnss',
          'gps',
          '时钟',
          'clock',
          '系统钟',
          'system clock',
          'utc',
          'ntp',
          '時刻',
          'タイミング',
        ],
        'audio': <String>[
          '音频',
          'audio',
          '音量',
          'volume',
          '静音',
          'mute',
          '输出',
          'output',
          'サウンド',
          'ミュート',
        ],
        'ai': <String>[
          'ai',
          'api key',
          'apikey',
          'api',
          'key',
          '密钥',
          '模型',
          'model',
          '手动模式',
          '手动',
          'manual',
          '对话',
          'chat',
          '接管',
          'takeover',
          '助手',
          'assistant',
          'キー',
          'モデル',
          '手動',
        ],
        'agent': <String>[
          'agent',
          '主动',
          'proactive',
          '值守',
          'watch',
          '提醒',
          'reminder',
          '通知',
          'notification',
          '断连',
          'disconnect',
          '过境',
          'pass',
          '信号',
          'signal',
          'エージェント',
          'リマインダー',
        ],
        'station': <String>[
          '测站',
          'station',
          '位置',
          'location',
          '纬度',
          'lat',
          'latitude',
          '经度',
          'lon',
          'lng',
          'longitude',
          '海拔',
          'alt',
          'altitude',
          '坐标',
          'coordinate',
          '定位',
          'locate',
          '站址',
          '観測所',
          '緯度',
          '経度',
          '標高',
        ],
        'language': <String>[
          '语言',
          'language',
          'locale',
          '中文',
          'english',
          '日本語',
          'japanese',
          '言語',
        ],
        'appearance': <String>[
          '外观',
          'appearance',
          '主题',
          'theme',
          '夜间',
          '深色',
          'dark',
          '显示',
          'display',
          '字体',
          'font',
          '动效',
          'animation',
          '外観',
          'テーマ',
          'ダーク',
        ],
        'about': <String>[
          '关于',
          'about',
          '版本',
          'version',
          '鸣谢',
          '致谢',
          'credits',
          'acknowledg',
          'このアプリ',
          'バージョン',
        ],
      };

  bool _sectionMatches(String id, AppLocalizations l10n) {
    final String q = _searchQuery.trim().toLowerCase();
    if (q.isEmpty) return true;
    if (id.toLowerCase().contains(q)) return true;
    if (_sectionTitleFor(l10n, id).toLowerCase().contains(q)) return true;
    final List<String> keys = _sectionKeywords[id] ?? const <String>[];
    return keys.any((String k) => k.toLowerCase().contains(q));
  }

  void _onSearchChanged(String value) {
    setState(() => _searchQuery = value);
  }

  void _clearSearch() {
    _searchCtrl.clear();
    setState(() => _searchQuery = '');
  }

  void _onSectionJumpSelected(String id) {
    _expandTimingOnReveal = id == 'timing';
    _jumpToSection(_sectionKeyFor(id));
  }

  /// 顶部紧凑分区索引：菜单项默认隐藏，不与页面内分区标题产生重复可见文案。
  Widget _sectionJumpBar(AppLocalizations l10n) {
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: AppTokens.spacingL),
      child: Align(
        alignment: Alignment.centerLeft,
        child: PopupMenuButton<String>(
          key: const ValueKey<String>('settings-section-jump'),
          tooltip: l10n.settingsJumpToSection,
          onSelected: _onSectionJumpSelected,
          itemBuilder: (BuildContext context) => <PopupMenuEntry<String>>[
            for (final String id in _sectionIds)
              PopupMenuItem<String>(
                key: ValueKey<String>('settings-jump-$id'),
                value: id,
                child: Text(_sectionTitleFor(l10n, id)),
              ),
          ],
          child: Container(
            constraints: const BoxConstraints(minHeight: AppTokens.touchMin),
            padding: const EdgeInsets.symmetric(horizontal: AppTokens.spacingM),
            decoration: AppTokens.cardDecoration(radius: AppTokens.radiusPill),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: <Widget>[
                const Icon(
                  Icons.list_alt_outlined,
                  size: AppTokens.iconSizeInlineLg,
                  color: AppTokens.textSecondary,
                ),
                const SizedBox(width: AppTokens.spacingS),
                Text(
                  l10n.settingsJumpToSection,
                  style: AppTokens.auxiliary.copyWith(
                    color: AppTokens.textPrimary,
                  ),
                ),
                const Icon(
                  Icons.expand_more,
                  size: AppTokens.iconSizeInlineLg,
                  color: AppTokens.textSecondary,
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  /// 分区搜索框：紧贴顶部分区索引；空查询时不改变页面既有内容。
  Widget _searchField(AppLocalizations l10n) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(
        AppTokens.spacingL,
        AppTokens.spacingS,
        AppTokens.spacingL,
        0,
      ),
      child: TextField(
        key: const ValueKey<String>('settings-search-field'),
        controller: _searchCtrl,
        textInputAction: TextInputAction.search,
        decoration: InputDecoration(
          hintText: l10n.settingsSearchHint,
          prefixIcon: const Icon(Icons.search),
          suffixIcon: _searchQuery.isEmpty
              ? null
              : IconButton(
                  key: const ValueKey<String>('settings-search-clear'),
                  tooltip: l10n.spectrumClear,
                  icon: const Icon(Icons.close),
                  onPressed: _clearSearch,
                ),
        ),
        onChanged: _onSearchChanged,
      ),
    );
  }

  /// 查询非空且无分区命中时的空态：说明文案 + 一键清除筛选。
  Widget _searchNoMatch(AppLocalizations l10n) {
    return Padding(
      padding: const EdgeInsets.symmetric(
        horizontal: AppTokens.spacingL,
        vertical: AppTokens.spacingL,
      ),
      child: Column(
        children: <Widget>[
          const Icon(
            Icons.search_off_outlined,
            size: AppTokens.iconSizeEmpty,
            color: AppTokens.textSecondary,
          ),
          const SizedBox(height: AppTokens.spacingM),
          Text(l10n.settingsSearchNoMatch, style: AppTokens.body),
          const SizedBox(height: AppTokens.spacingS),
          TextButton(
            key: const ValueKey<String>('settings-search-clear-filters'),
            onPressed: _clearSearch,
            child: Text(l10n.skyPassesClearFilters),
          ),
        ],
      ),
    );
  }

  void _onAboutLogoTap() {
    _aboutLogoTaps += 1;
    if (_aboutLogoTaps < 9) {
      AppHaptics.light();
      return;
    }
    _aboutLogoTaps = 0;
    AppHaptics.medium();
    _showAboutEasterEgg();
  }

  Future<void> _showAboutEasterEgg() async {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    await showDialog<void>(
      context: context,
      builder: (BuildContext ctx) => AlertDialog(
        backgroundColor: AppTokens.bgBar,
        title: Row(
          children: <Widget>[
            const Icon(Icons.auto_awesome, color: AppTokens.accent, size: 20),
            const SizedBox(width: AppTokens.spacingS),
            Expanded(
              child: Text(l10n.aboutEggTitle, style: AppTokens.sectionTitle),
            ),
          ],
        ),
        content: Text(l10n.aboutEggBody, style: AppTokens.body),
        actions: <Widget>[
          TextButton(
            key: const ValueKey<String>('about-egg-close'),
            onPressed: () => Navigator.of(ctx).pop(),
            child: Text(l10n.guideDismiss),
          ),
        ],
      ),
    );
  }

  Widget _section({
    Key? key,
    required String title,
    required List<Widget> children,
  }) {
    return Container(
      key: key,
      margin: const EdgeInsets.symmetric(
        horizontal: AppTokens.spacingL,
        vertical: AppTokens.spacingM,
      ),
      padding: const EdgeInsets.all(AppTokens.spacingL),
      decoration: AppTokens.cardDecoration(),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Text(title, style: AppTokens.sectionTitle),
          const SizedBox(height: AppTokens.spacingM),
          ...children,
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations l10n = AppLocalizations.of(context)!;
    final bool searching = _searchQuery.trim().isNotEmpty;
    final Set<String> visibleIds = searching
        ? _sectionIds.where((String id) => _sectionMatches(id, l10n)).toSet()
        : _sectionIds.toSet();
    return ListView(
      controller: _scrollCtrl,
      padding: const EdgeInsets.symmetric(vertical: AppTokens.spacingL),
      children: <Widget>[
        // ---------------------------------------------------- 分区索引（跳转）
        _sectionJumpBar(l10n),

        // ---------------------------------------------------- 分区搜索
        _searchField(l10n),

        if (searching && visibleIds.isEmpty) _searchNoMatch(l10n),

        // ---------------------------------------------------- rtl_tcp
        if (visibleIds.contains('rtl_tcp')) _section(
          key: _rtlSectionKey,
          title: l10n.settingsSectionRtlTcp,
          children: <Widget>[
            TextField(
              controller: _hostCtrl,
              decoration: InputDecoration(
                labelText: l10n.settingsHostLabel,
                hintText: l10n.settingsHostHint,
                prefixIcon: const Icon(Icons.lan_outlined),
              ),
              keyboardType: TextInputType.url,
              onChanged: (_) => _commitHost(),
              onTapOutside: (_) =>
                  FocusManager.instance.primaryFocus?.unfocus(),
              onEditingComplete: _saveHost,
              onSubmitted: (_) => _saveHost(),
            ),
            const SizedBox(height: AppTokens.spacingM),
            TextField(
              controller: _portCtrl,
              decoration: InputDecoration(
                labelText: l10n.settingsPortLabel,
                hintText: '1234',
                prefixIcon: const Icon(Icons.numbers),
              ),
              keyboardType: TextInputType.number,
              onChanged: (_) => _commitPort(),
              onTapOutside: (_) =>
                  FocusManager.instance.primaryFocus?.unfocus(),
              onEditingComplete: _savePort,
              onSubmitted: (_) => _savePort(),
            ),
            const SizedBox(height: AppTokens.spacingS),
            Text(l10n.settingsRtlRunHint, style: AppTokens.auxiliary),
          ],
        ),

        // ---------------------------------------------------- 桌面 ControlHub（远程只读解码）
        // 与本机 rtl_tcp 相互独立：移动端只读查看桌面引擎的 POCSAG/M17/VOR 解码结果。
        // 默认主机留空（手机上的 127.0.0.1 连不通桌面）；用户填桌面机地址
        // 才启用；主机留空时远程解码面板退化为「去设置」空态，不假连。
        if (visibleIds.contains('control_hub')) _section(
          key: _controlHubSectionKey,
          title: l10n.settingsSectionControlHub,
          children: <Widget>[
            TextField(
              controller: _chHostCtrl,
              decoration: InputDecoration(
                labelText: l10n.settingsHostLabel,
                hintText: l10n.settingsChHostHint,
                prefixIcon: const Icon(Icons.dns_outlined),
              ),
              keyboardType: TextInputType.url,
              onChanged: (_) => _commitControlHubHost(),
              onTapOutside: (_) =>
                  FocusManager.instance.primaryFocus?.unfocus(),
              onEditingComplete: _saveControlHubHost,
              onSubmitted: (_) => _saveControlHubHost(),
            ),
            const SizedBox(height: AppTokens.spacingM),
            TextField(
              controller: _chPortCtrl,
              decoration: InputDecoration(
                labelText: l10n.settingsPortLabel,
                hintText: l10n.settingsChPortHint,
                prefixIcon: const Icon(Icons.numbers),
              ),
              keyboardType: TextInputType.number,
              onChanged: (_) => _commitControlHubPort(),
              onTapOutside: (_) =>
                  FocusManager.instance.primaryFocus?.unfocus(),
              onEditingComplete: _saveControlHubPort,
              onSubmitted: (_) => _saveControlHubPort(),
            ),
            const SizedBox(height: AppTokens.spacingS),
            Text(l10n.settingsChHelp, style: AppTokens.auxiliary),
          ],
        ),

        // ---------------------------------------------------- 多设备网关（配对）
        // 桌面「多设备网关」的客户端：只读名册/全景，配对后按角色授权。
        // 主机与 ControlHub 分区共用（同一台桌面机），本机不发调谐/录音/改站址。
        if (visibleIds.contains('device_gateway')) _section(
          key: _gatewaySectionKey,
          title: l10n.settingsSectionDeviceGateway,
          children: <Widget>[
            Text(l10n.settingsGatewayHowSteps, style: AppTokens.body),
            Text(l10n.settingsGatewayCodeHelp, style: AppTokens.auxiliary),
            const SizedBox(height: AppTokens.spacingS),
            Text(
              widget.settings.controlHubHost.trim().isEmpty
                  ? l10n.settingsGatewayHostMissing
                  : l10n.settingsGatewayEndpoint(
                      '${widget.settings.controlHubHost.trim()}:'
                      '${widget.settings.deviceGatewayPort}',
                    ),
              style: AppTokens.auxiliary,
            ),
            const SizedBox(height: AppTokens.spacingS),
            Wrap(
              spacing: AppTokens.spacingS,
              runSpacing: AppTokens.spacingS,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: <Widget>[
                OutlinedButton.icon(
                  key: const Key('settings-gateway-discover'),
                  onPressed: _gwDiscovering ? null : _discoverDesktop,
                  icon: _gwDiscovering
                      ? const SizedBox(
                          width: 14,
                          height: 14,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : const Icon(
                          Icons.wifi_find_outlined,
                          size: AppTokens.iconSizeInline,
                        ),
                  label: Text(l10n.settingsGatewayDiscover),
                ),
                OutlinedButton.icon(
                  key: const Key('settings-gateway-nfc-read'),
                  onPressed: _gwNfcBusy ? null : _nfcReadGateway,
                  icon: _gwNfcBusy
                      ? const SizedBox(
                          width: 14,
                          height: 14,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : const Icon(Icons.nfc, size: AppTokens.iconSizeInline),
                  label: Text(l10n.settingsGatewayNfcRead),
                ),
                OutlinedButton.icon(
                  key: const Key('settings-gateway-nfc-write'),
                  onPressed: _gwNfcBusy ? null : _nfcWriteGateway,
                  icon: const Icon(
                    Icons.edit_outlined,
                    size: AppTokens.iconSizeInline,
                  ),
                  label: Text(l10n.settingsGatewayNfcWrite),
                ),
              ],
            ),
            if (_gwNfcBusy)
              Padding(
                padding: const EdgeInsets.only(top: AppTokens.spacingS),
                child: Text(
                  l10n.settingsGatewayNfcWaiting,
                  style: AppTokens.auxiliary,
                ),
              ),
            if (_gwDiscovering)
              Padding(
                padding: const EdgeInsets.only(top: AppTokens.spacingS),
                child: Text(
                  l10n.settingsGatewayDiscovering,
                  style: AppTokens.auxiliary,
                ),
              )
            else if (_gwDiscoverAttempted && _gwFound.isEmpty)
              Padding(
                padding: const EdgeInsets.only(top: AppTokens.spacingS),
                child: Text(
                  l10n.settingsGatewayDiscoverNone,
                  style: AppTokens.auxiliary,
                ),
              )
            else if (_gwFound.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: AppTokens.spacingS),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: <Widget>[
                    Text(
                      l10n.settingsGatewayDiscoverHelp,
                      style: AppTokens.auxiliary,
                    ),
                    const SizedBox(height: AppTokens.spacingS),
                    Wrap(
                      spacing: AppTokens.spacingS,
                      runSpacing: AppTokens.spacingS,
                      children: <Widget>[
                        for (final DiscoveredDesktop d in _gwFound)
                          ActionChip(
                            key: ValueKey<String>(
                              'settings-gateway-found-${d.host}:${d.port}',
                            ),
                            avatar: const Icon(Icons.computer, size: 16),
                            label: Text('${d.name} · ${d.host}:${d.port}'),
                            onPressed: () => _applyDiscoveredDesktop(d),
                          ),
                      ],
                    ),
                  ],
                ),
              ),
            const SizedBox(height: AppTokens.spacingM),
            TextField(
              controller: _gwPortCtrl,
              decoration: InputDecoration(
                labelText: l10n.settingsPortLabel,
                hintText: l10n.settingsGatewayPortHint,
                prefixIcon: const Icon(Icons.settings_ethernet),
              ),
              keyboardType: TextInputType.number,
              onChanged: (_) => _commitGatewayPort(),
              onTapOutside: (_) =>
                  FocusManager.instance.primaryFocus?.unfocus(),
              onEditingComplete: _saveGatewayPort,
              onSubmitted: (_) => _saveGatewayPort(),
            ),
            const SizedBox(height: AppTokens.spacingM),
            TextField(
              controller: _gwNameCtrl,
              decoration: InputDecoration(
                labelText: l10n.settingsGatewayDeviceName,
                hintText: l10n.settingsGatewayDeviceNameHint,
                prefixIcon: const Icon(Icons.badge_outlined),
              ),
              onChanged: (String v) {
                if (v.trim() != widget.settings.deviceGatewayName) {
                  widget.settings.deviceGatewayName = v;
                }
              },
              onTapOutside: (_) =>
                  FocusManager.instance.primaryFocus?.unfocus(),
            ),
            const SizedBox(height: AppTokens.spacingM),
            InputDecorator(
              decoration: InputDecoration(
                labelText: l10n.settingsGatewayRole,
                prefixIcon: const Icon(Icons.assignment_ind_outlined),
              ),
              child: DropdownButtonHideUnderline(
                child: DropdownButton<String>(
                  isExpanded: true,
                  value: _requestedGatewayRole,
                  items: kDeviceRoles
                      .map(
                        (String role) => DropdownMenuItem<String>(
                          value: role,
                          child: Text(_roleLabel(l10n, role)),
                        ),
                      )
                      .toList(),
                  onChanged: _gatewayActionBusy ? null : _selectGatewayRole,
                ),
              ),
            ),
            if (widget.settings.deviceGatewayPaired &&
                _gwRoleDraft != null &&
                _gwRoleDraft != widget.settings.deviceGatewayRole)
              Padding(
                padding: const EdgeInsets.only(top: AppTokens.spacingS),
                child: Text(
                  l10n.settingsGatewayRoleRepairRequired,
                  style: AppTokens.auxiliary,
                ),
              )
            else if (widget.settings.deviceGatewayPaired &&
                !widget.settings.deviceGatewayPairingConfirmed)
              Padding(
                padding: const EdgeInsets.only(top: AppTokens.spacingS),
                child: Text(
                  l10n.settingsGatewayRoleUnconfirmed,
                  style: AppTokens.auxiliary,
                ),
              ),
            const SizedBox(height: AppTokens.spacingM),
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Expanded(
                  child: TextField(
                    controller: _gwCodeCtrl,
                    decoration: InputDecoration(
                      labelText: l10n.settingsGatewayCode,
                      prefixIcon: const Icon(Icons.pin_outlined),
                    ),
                    keyboardType: TextInputType.number,
                    maxLength: 6,
                    onTapOutside: (_) =>
                        FocusManager.instance.primaryFocus?.unfocus(),
                  ),
                ),
                const SizedBox(width: AppTokens.spacingS),
                Padding(
                  padding: const EdgeInsets.only(top: 6),
                  child: FilledButton(
                    onPressed: _gatewayActionBusy ? null : _pairGateway,
                    child: Text(l10n.settingsGatewayPair),
                  ),
                ),
              ],
            ),
            if (widget.settings.deviceGatewayPaired) ...<Widget>[
              Wrap(
                spacing: AppTokens.spacingS,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: <Widget>[
                  Text(
                    l10n.settingsGatewayPaired(
                      _roleLabel(l10n, widget.settings.deviceGatewayRole),
                    ),
                    style: AppTokens.auxiliary,
                  ),
                  TextButton(
                    onPressed: _unpairGateway,
                    child: Text(l10n.settingsGatewayUnpair),
                  ),
                  OutlinedButton(
                    onPressed: _gatewayActionBusy ? null : _fetchPanorama,
                    child: Text(l10n.settingsGatewayPanorama),
                  ),
                  OutlinedButton(
                    onPressed: _gatewayActionBusy ? null : _fetchRoster,
                    child: Text(l10n.settingsGatewayRoster),
                  ),
                  Consumer<DeviceGatewayStatusController>(
                    builder:
                        (
                          BuildContext context,
                          DeviceGatewayStatusController status,
                          _,
                        ) => OutlinedButton(
                          onPressed: _gatewayActionBusy || status.busy
                              ? null
                              : () => _refreshStatus(status),
                          child: Text(l10n.settingsGatewayStatus),
                        ),
                  ),
                  OutlinedButton(
                    onPressed: _gatewayActionBusy ? null : _fetchPasses,
                    child: Text(l10n.settingsGatewayPasses),
                  ),
                  OutlinedButton(
                    onPressed: _gatewayActionBusy ? null : _fetchSpectrum,
                    child: Text(l10n.settingsGatewaySpectrum),
                  ),
                  OutlinedButton(
                    onPressed: _gatewayActionBusy ? null : _fetchFuse,
                    child: Text(l10n.settingsGatewayFuse),
                  ),
                  OutlinedButton(
                    onPressed: _gatewayActionBusy ? null : _fetchPoses,
                    child: Text(l10n.settingsGatewayPoses),
                  ),
                ],
              ),
              if (_gwPanoramaText != null)
                Padding(
                  padding: const EdgeInsets.only(top: AppTokens.spacingS),
                  child: Text(_gwPanoramaText!, style: AppTokens.auxiliary),
                ),
              if (_gwRosterText != null)
                Padding(
                  padding: const EdgeInsets.only(top: AppTokens.spacingS),
                  child: Text(_gwRosterText!, style: AppTokens.auxiliary),
                ),
              Consumer<DeviceGatewayStatusController>(
                builder:
                    (
                      BuildContext context,
                      DeviceGatewayStatusController status,
                      _,
                    ) {
                      final Map<String, dynamic>? raw = status.rawStatus;
                      final String? fullSummary = raw == null
                          ? null
                          : formatDeviceGatewayStatusSummary(raw, l10n);
                      if (!status.stale && fullSummary == null) {
                        return const SizedBox.shrink();
                      }
                      final String text = status.stale
                          ? (fullSummary == null
                                ? l10n.settingsGatewayStatusNoResult
                                : '${l10n.settingsGatewayStatusStale} · $fullSummary')
                          : fullSummary!;
                      return Padding(
                        padding: const EdgeInsets.only(top: AppTokens.spacingS),
                        child: Text(
                          text,
                          style: status.stale
                              ? AppTokens.auxiliary.copyWith(
                                  color: AppTokens.danger,
                                  fontWeight: FontWeight.bold,
                                )
                              : AppTokens.auxiliary,
                        ),
                      );
                    },
              ),
              if (_gwPassesText != null)
                Padding(
                  padding: const EdgeInsets.only(top: AppTokens.spacingS),
                  child: Text(_gwPassesText!, style: AppTokens.auxiliary),
                ),
              if (_gwSpectrumText != null)
                Padding(
                  padding: const EdgeInsets.only(top: AppTokens.spacingS),
                  child: Text(_gwSpectrumText!, style: AppTokens.auxiliary),
                ),
              if (_gwFuseText != null)
                Padding(
                  padding: const EdgeInsets.only(top: AppTokens.spacingS),
                  child: Text(_gwFuseText!, style: AppTokens.auxiliary),
                ),
              if (_gwPosesText != null)
                Padding(
                  padding: const EdgeInsets.only(top: AppTokens.spacingS),
                  child: Text(_gwPosesText!, style: AppTokens.auxiliary),
                ),
            ] else
              Text(
                widget.settings.deviceGatewayAuthorizationInvalid
                    ? l10n.settingsGatewayAuthorizationExpired
                    : l10n.settingsGatewayNotPaired,
                style: AppTokens.auxiliary,
              ),
            const SizedBox(height: AppTokens.spacingS),
            Text(l10n.settingsGatewayHelp, style: AppTokens.auxiliary),
          ],
        ),

        // ---------------------------------------------------- 设备信息（真实回读）
        // 与桌面端「设备管理」对称：连接态/后端/采样率/当前频率全部来自 RadioApi，
        // 未连接时诚实空态「—」。监听 RadioController(ChangeNotifier) 实时刷新。
        if (visibleIds.contains('device_info')) _section(
          key: _deviceInfoSectionKey,
          title: l10n.settingsSectionDeviceInfo,
          children: <Widget>[
            ListenableBuilder(
              listenable: widget.radio as Listenable,
              builder: (BuildContext context, _) =>
                  DeviceInfoCard(radio: widget.radio),
            ),
          ],
        ),

        // ---------------------------------------------------- 时间与授时（默认折叠）
        // 系统钟 + GNSS 授时三态属底层机制，不占观测主界面；本分区默认收起，
        // 展开才真正创建 TimingPanel，收起即销毁（maintainState: false）——
        // 不展开就不跑 1 Hz 计时器，与「不展开就不跑」同一条规则。
        if (visibleIds.contains('timing')) Container(
          key: _timingSectionKey,
          margin: const EdgeInsets.symmetric(
            horizontal: AppTokens.spacingL,
            vertical: AppTokens.spacingM,
          ),
          decoration: AppTokens.cardDecoration(),
          clipBehavior: Clip.antiAlias,
          child: ExpansionTile(
            controller: _timingExpansionCtrl,
            maintainState: false,
            shape: const Border(),
            collapsedShape: const Border(),
            title: Text(
              l10n.settingsSectionTiming,
              style: AppTokens.sectionTitle,
            ),
            childrenPadding: const EdgeInsets.fromLTRB(
              AppTokens.spacingL,
              0,
              AppTokens.spacingL,
              AppTokens.spacingL,
            ),
            children: <Widget>[
              const TimingPanel(),
              const SizedBox(height: AppTokens.spacingS),
              Text(l10n.settingsTimingHelp, style: AppTokens.auxiliary),
            ],
          ),
        ),

        // ---------------------------------------------------- 音频
        if (visibleIds.contains('audio')) _section(
          key: _audioSectionKey,
          title: l10n.settingsSectionAudio,
          children: <Widget>[
            _audioRow(widget.settings),
            const SizedBox(height: AppTokens.spacingS),
            _muteSwitch(widget.settings),
            const SizedBox(height: AppTokens.spacingS),
            Text(l10n.settingsAudioHelp, style: AppTokens.auxiliary),
          ],
        ),

        // ---------------------------------------------------- AI 助手
        if (visibleIds.contains('ai')) _section(
          key: _aiSectionKey,
          title: l10n.settingsSectionAi,
          children: <Widget>[
            TextField(
              controller: _keyCtrl,
              obscureText: _obscureKey,
              decoration: InputDecoration(
                labelText: 'API key',
                hintText: l10n.settingsApiKeyHint,
                prefixIcon: const Icon(Icons.key_outlined),
                suffixIcon: IconButton(
                  tooltip: _obscureKey
                      ? l10n.settingsKeyShow
                      : l10n.settingsKeyHide,
                  icon: Icon(
                    _obscureKey
                        ? Icons.visibility_off_outlined
                        : Icons.visibility_outlined,
                  ),
                  onPressed: () => setState(() => _obscureKey = !_obscureKey),
                ),
              ),
              keyboardType: TextInputType.visiblePassword,
              onTap: () {
                if (_keyMasked) {
                  setState(() {
                    _keyMasked = false;
                    _keyCtrl.text = _apiKey;
                  });
                }
              },
              onEditingComplete: _saveApiKey,
              onSubmitted: (_) => _saveApiKey(),
            ),
            const SizedBox(height: AppTokens.spacingS),
            Text(l10n.settingsKeySecurityNote, style: AppTokens.auxiliary),
            const SizedBox(height: AppTokens.spacingM),
            TextField(
              controller: _modelCtrl,
              decoration: InputDecoration(
                labelText: l10n.settingsModelLabel,
                prefixIcon: const Icon(Icons.psychology_outlined),
              ),
              keyboardType: TextInputType.text,
              onEditingComplete: _saveModel,
              onSubmitted: (_) => _saveModel(),
            ),
            const SizedBox(height: AppTokens.spacingS),
            // AI 接管 / 手动 二态开关。
            //   * AI 接管（on）：AI 的调谐/模式/增益等动作真正下发接收机；
            //   * 手动（off）：AI 仍可对话，工具动作仅记录不执行。
            Row(
              children: <Widget>[
                Expanded(
                  child: Text(l10n.settingsAiTakeover, style: AppTokens.body),
                ),
                Switch(
                  value: !widget.settings.aiManualMode,
                  onChanged: (bool on) =>
                      setState(() => widget.settings.aiManualMode = !on),
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingS),
            Text(
              widget.settings.aiManualMode
                  ? l10n.settingsAiManual
                  : l10n.settingsAiTakeoverOn,
              style: AppTokens.auxiliary,
            ),
          ],
        ),

        // ---------------------------------------------------- 主动 Agent
        if (visibleIds.contains('agent')) _section(
          key: _agentSectionKey,
          title: l10n.settingsSectionAgent,
          children: <Widget>[
            Row(
              children: <Widget>[
                Expanded(
                  child: Text(
                    l10n.settingsAgentLocalWatch,
                    style: AppTokens.body,
                  ),
                ),
                Switch(
                  value: widget.settings.proactiveLocalEnabled,
                  onChanged: (bool on) => setState(
                    () => widget.settings.proactiveLocalEnabled = on,
                  ),
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingS),
            Text(l10n.settingsAgentLocalWatchHelp, style: AppTokens.auxiliary),
            const SizedBox(height: AppTokens.spacingL),
            Row(
              children: <Widget>[
                Expanded(
                  child: Text(
                    l10n.settingsAgentReceiverWatch,
                    style: AppTokens.body,
                  ),
                ),
                Switch(
                  value: widget.settings.proactiveReceiverWatch,
                  onChanged: (bool on) => setState(
                    () => widget.settings.proactiveReceiverWatch = on,
                  ),
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingS),
            Text(
              l10n.settingsAgentReceiverWatchHelp,
              style: AppTokens.auxiliary,
            ),
            const SizedBox(height: AppTokens.spacingL),
            Row(
              children: <Widget>[
                Expanded(
                  child: Text(
                    l10n.settingsAgentSignalReminders,
                    style: AppTokens.body,
                  ),
                ),
                Switch(
                  value: widget.settings.proactiveSignalReminders,
                  onChanged: (bool on) => setState(
                    () => widget.settings.proactiveSignalReminders = on,
                  ),
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingS),
            Text(
              l10n.settingsAgentSignalRemindersHelp,
              style: AppTokens.auxiliary,
            ),
            const SizedBox(height: AppTokens.spacingL),
            Row(
              children: <Widget>[
                Expanded(
                  child: Text(
                    l10n.settingsAgentPassReminders,
                    style: AppTokens.body,
                  ),
                ),
                Switch(
                  value: widget.settings.proactivePassReminders,
                  onChanged: (bool on) => setState(
                    () => widget.settings.proactivePassReminders = on,
                  ),
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingS),
            Text(
              l10n.settingsAgentPassRemindersHelp,
              style: AppTokens.auxiliary,
            ),
            const SizedBox(height: AppTokens.spacingL),
            Row(
              children: <Widget>[
                Expanded(
                  child: Text(
                    l10n.settingsAgentNotifications,
                    style: AppTokens.body,
                  ),
                ),
                Switch(
                  value: widget.settings.proactiveNotifications,
                  onChanged: (bool on) => setState(
                    () => widget.settings.proactiveNotifications = on,
                  ),
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingS),
            Text(
              l10n.settingsAgentNotificationsHelp,
              style: AppTokens.auxiliary,
            ),
          ],
        ),

        // ---------------------------------------------------- 本站位置
        if (visibleIds.contains('station')) _section(
          key: _stationSectionKey,
          title: l10n.settingsSectionStation,
          children: <Widget>[
            Row(
              children: <Widget>[
                FilledButton.icon(
                  onPressed: _locating ? null : _locate,
                  icon: _locating
                      // 按钮内联 16px 发丝进度圈，与文字按钮等高。
                      ? const SizedBox(
                          width: 16,
                          height: 16,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : const Icon(Icons.my_location),
                  label: Text(
                    _locating ? l10n.settingsLocating : l10n.settingsLocate,
                  ),
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingM),
            TextField(
              controller: _latCtrl,
              decoration: InputDecoration(labelText: l10n.settingsLatLabel),
              keyboardType: const TextInputType.numberWithOptions(
                decimal: true,
              ),
              // 失焦/返回键收起键盘不触发提交：输入即静默落盘兜底。
              onChanged: (_) => _saveCoordinateSilent(
                _latCtrl,
                (double? v) => widget.settings.stationLat = v,
                lo: -90,
                hi: 90,
              ),
              onTapOutside: (_) =>
                  FocusManager.instance.primaryFocus?.unfocus(),
              onEditingComplete: () => _saveCoordinate(
                _latCtrl,
                (double? v) => widget.settings.stationLat = v,
                lo: -90,
                hi: 90,
                rangeError: l10n.toastLatOutOfRange,
              ),
              onSubmitted: (_) => _saveCoordinate(
                _latCtrl,
                (double? v) => widget.settings.stationLat = v,
                lo: -90,
                hi: 90,
                rangeError: l10n.toastLatOutOfRange,
              ),
            ),
            const SizedBox(height: AppTokens.spacingM),
            TextField(
              controller: _lonCtrl,
              decoration: InputDecoration(labelText: l10n.settingsLonLabel),
              keyboardType: const TextInputType.numberWithOptions(
                decimal: true,
              ),
              onChanged: (_) => _saveCoordinateSilent(
                _lonCtrl,
                (double? v) => widget.settings.stationLon = v,
                lo: -180,
                hi: 180,
              ),
              onTapOutside: (_) =>
                  FocusManager.instance.primaryFocus?.unfocus(),
              onEditingComplete: () => _saveCoordinate(
                _lonCtrl,
                (double? v) => widget.settings.stationLon = v,
                lo: -180,
                hi: 180,
                rangeError: l10n.toastLonOutOfRange,
              ),
              onSubmitted: (_) => _saveCoordinate(
                _lonCtrl,
                (double? v) => widget.settings.stationLon = v,
                lo: -180,
                hi: 180,
                rangeError: l10n.toastLonOutOfRange,
              ),
            ),
            const SizedBox(height: AppTokens.spacingM),
            TextField(
              controller: _altCtrl,
              decoration: InputDecoration(labelText: l10n.settingsAltLabel),
              keyboardType: const TextInputType.numberWithOptions(
                decimal: true,
              ),
              onChanged: (_) => _saveCoordinateSilent(
                _altCtrl,
                (double? v) => widget.settings.stationAlt = v,
              ),
              onTapOutside: (_) =>
                  FocusManager.instance.primaryFocus?.unfocus(),
              onEditingComplete: () => _saveCoordinate(
                _altCtrl,
                (double? v) => widget.settings.stationAlt = v,
              ),
              onSubmitted: (_) => _saveCoordinate(
                _altCtrl,
                (double? v) => widget.settings.stationAlt = v,
              ),
            ),
            const SizedBox(height: AppTokens.spacingS),
            Text(_coordinateText(l10n), style: AppTokens.auxiliary),
          ],
        ),

        // ---------------------------------------------------- 语言（gen-l10n，选择即持久化）
        if (visibleIds.contains('language')) _section(
          key: _languageSectionKey,
          title: l10n.settingsSectionLanguage,
          children: <Widget>[
            Wrap(
              spacing: AppTokens.spacingM,
              children: <Widget>[
                for (final String code in kSupportedUiLocales)
                  ChoiceChip(
                    label: Text(_languageName(l10n, code)),
                    selected: widget.settings.uiLocaleCode == code,
                    onSelected: (bool selected) {
                      if (!selected || widget.settings.uiLocaleCode == code) {
                        return;
                      }
                      setState(() => widget.settings.uiLocaleCode = code);
                      // 新语言在下一帧随 MaterialApp 重建生效：等这一帧结束再取
                      // 新 locale 的文案弹提示，避免切到英文后仍弹「已切换语言」。
                      WidgetsBinding.instance.addPostFrameCallback((_) {
                        if (!mounted) return;
                        final AppLocalizations? fresh = AppLocalizations.of(
                          context,
                        );
                        _toast(
                          fresh?.toastLanguageSaved ?? l10n.toastLanguageSaved,
                        );
                      });
                    },
                  ),
              ],
            ),
          ],
        ),

        // ---------------------------------------------------- 外观
        if (visibleIds.contains('appearance')) _section(
          key: _appearanceSectionKey,
          title: l10n.settingsSectionAppearance,
          children: <Widget>[
            Wrap(
              spacing: AppTokens.spacingM,
              children: <Widget>[
                // 目前只有默认主题一种：用不可点的 Chip 陈述，不给假操作。
                Chip(label: Text(l10n.settingsThemeDefault)),
              ],
            ),
          ],
        ),

        // ---------------------------------------------------- 关于（图标隐藏彩蛋：点 9 下）
        if (visibleIds.contains('about')) _section(
          key: _aboutSectionKey,
          title: l10n.settingsSectionAbout,
          children: <Widget>[
            Row(
              children: <Widget>[
                GestureDetector(
                  key: const ValueKey<String>('settings-about-icon'),
                  behavior: HitTestBehavior.opaque,
                  onTap: _onAboutLogoTap,
                  child: ClipRRect(
                    borderRadius: BorderRadius.circular(AppTokens.radiusCard),
                    child: Image.asset(
                      'assets/branding/icon.png',
                      width: 56,
                      height: 56,
                      fit: BoxFit.cover,
                      semanticLabel: 'MBDSDR',
                      errorBuilder: (_, __, ___) => Container(
                        width: 56,
                        height: 56,
                        color: AppTokens.card1,
                        child: const Icon(
                          Icons.radar,
                          color: AppTokens.accent,
                          size: 32,
                        ),
                      ),
                    ),
                  ),
                ),
                const SizedBox(width: AppTokens.spacingM),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Text('MBDSDR', style: AppTokens.sectionTitle),
                      const SizedBox(height: 2),
                      Text(l10n.aboutTagline, style: AppTokens.auxiliary),
                      const SizedBox(height: 2),
                      Text(
                        l10n.aboutVersion('0.2.0'),
                        style: AppTokens.auxiliary.copyWith(
                          color: AppTokens.textAt(AppTokens.textAlphaTertiary),
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ],
        ),
      ],
    );
  }
}
