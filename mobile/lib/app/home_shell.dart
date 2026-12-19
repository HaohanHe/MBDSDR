import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';

import '../audio/file_player.dart';
import '../gnss/usb_gnss_controller.dart';
import '../l10n/gen/app_localizations.dart';
import '../models/recording.dart';
import '../models/radio_state.dart';
import '../models/satellite.dart';
import '../models/task_template.dart';
import '../pages/activity_log_page.dart';
import '../pages/chat_page.dart';
import '../pages/help_page.dart';
import '../pages/recordings_page.dart';
import '../pages/remote_sky_page.dart';
import '../pages/settings_page.dart';
import '../pages/sky_page.dart';
import '../pages/spectrum_page.dart';
import '../services/ai_client.dart';
import '../services/chat_session_store.dart';
import '../services/device_gateway_status_controller.dart';
import '../services/pose_reporter.dart';
import '../services/proactive_agent.dart';
import '../services/proactive_notifier.dart';
import '../services/radio_controller.dart';
import '../services/recording_store.dart';
import '../services/sat_passes_provider.dart';
import '../services/settings_service.dart';
import '../widgets/connection_status_line.dart';
import '../widgets/desktop_hardware_status_line.dart';
import '../widgets/first_run_guide.dart';
import '../widgets/nav_bounce_icon.dart';
import 'ai_tools.dart';
import 'station_controller.dart';
import 'tokens.dart';

// ============================================================================
// App 外壳：响应式导航
//   * 宽屏（≥720）左侧 NavigationRail（≥900 自动展开）：6 个目的地全保留；
//   * 窄屏底部 BottomNavigationBar：收敛为 5 个高频项，「活动记录」收进
//     AppBar 历史入口（Material 3 建议底栏 ≤5）；
//   * IndexedStack 保活全部子页：频谱 / 天空 / AI / 录音 / 活动 / 设置。
// ============================================================================

class HomeShell extends StatefulWidget {
  const HomeShell({
    super.key,
    @visibleForTesting this.skyPageBuilder,
    @visibleForTesting this.settingsPageBuilder,
    @visibleForTesting this.proactiveNotifier,
  });

  /// 天空页构建注入（仅测试）：生产不传，走真实 SkyPage（系统定位/真实
  /// TLE/IMU）。「首次成功」端到端用例借此注入 fake 定位与固定时钟，
  /// 但仍走 HomeShell 的真实导航与页面栈，不会绕开被测路径。
  final Widget Function(Station? manualStation, RadioApi? radio)?
  skyPageBuilder;

  /// 设置页构建注入（仅测试）：生产走默认构造，状态仍从 Provider 读取。
  final Widget Function(SettingsService settings, RadioApi radio)?
  settingsPageBuilder;
  final ProactiveNotifier? proactiveNotifier;

  @override
  State<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends State<HomeShell>
    with WidgetsBindingObserver, SingleTickerProviderStateMixin {
  int _index = 0;

  /// 常驻在线：冷启动自动连接只尝试一次（失败后由 RadioController 退避自愈）。
  bool _bootConnectTried = false;
  int _settingsAiFocusTick = 0;
  int _settingsStationFocusTick = 0;
  int _settingsGatewayFocusTick = 0;
  String _chatDraft = '';
  int _chatDraftRevision = 0;

  /// 当前正在回放的录音（FilePlayer 状态镜像）；无回放/未注入时为 null。
  RecordingMeta? _playing;
  StreamSubscription<PlaybackState>? _playSub;

  /// 最近一次回放失败原因；正常完成、重试或主动停止后清空。
  String? _playbackError;

  /// 已由停止异常分支处理的快照；忽略广播流对同一对象的迟到重复投递。
  PlaybackState? _handledStopState;

  /// UI 播放请求代：每次播放/停止递增，只允许最新请求更新镜像状态。
  /// 实际音频生命周期仍由 FilePlayer 的原生 generation 决定。
  int _playRequestGeneration = 0;

  /// 本地主动 Agent（无需 API key）：监听设置/射频/站址状态，产出可执行建议。
  ProactiveAgentController? _proactiveAgent;

  /// AI 工具 predict_passes 的数据源（Celestrak TLE + 本地 SGP4）。构造无副作用，
  /// 首次 predict 才联网；与天空页共用同一预测路径，不另造执行链。未注入前
  /// predict_passes 恒回「未配置」诚实空态（见 ai_tools.dart）。
  final SatPassesService _passesService = SatPassesService();

  late final AnimationController _tabFade;
  late final Animation<double> _tabOpacity;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _tabFade = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 240),
      value: 1.0,
    );
    _tabOpacity = Tween<double>(
      begin: 0.72,
      end: 1.0,
    ).animate(CurvedAnimation(parent: _tabFade, curve: Curves.easeOutCubic));
  }

  /// 切页：保持 IndexedStack 页面状态，只做 240ms 淡入。
  void _switchTab(int i) {
    if (i == _index) return;
    setState(() => _index = i);
    _tabFade.forward(from: 0.0);
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      _maybeRead<RadioController>()?.retryReconnectNow(); _maybeRead<DeviceGatewayStatusController>()?.refresh();
      _connectSavedReceiverIfDisconnected();
      final ProactiveNotifier? notifier = _proactiveNotifier;
      if (notifier != null) {
        unawaited(notifier.onAppResumed().then((_) {
          if (mounted) _dispatchNotifications();
        }));
      }
    }
  }

  /// 常驻在线：已保存接收机地址且「接收机断连值守」开启时，启动/回前台
  /// 若处于断开态就自动发起连接。连接失败由 RadioController 指数退避自愈；
  /// 退避中面板仍提供「重连接收机」立即重试。
  void _connectSavedReceiverIfDisconnected() {
    final SettingsService? settings = _maybeRead<SettingsService>();
    final RadioController? radio = _maybeRead<RadioController>();
    if (settings == null || radio == null) return;
    if (!settings.proactiveReceiverWatch) return;
    final String host = settings.rtlHost.trim();
    if (host.isEmpty) return;
    if (radio.status != ConnectionStatus.disconnected) return;
    unawaited(radio.connect(host, settings.rtlPort));
  }

  /// 系统通知（主动值守）：新出现的建议用系统通知提醒一次。
  ProactiveNotifier? _proactiveNotifier;
  final Map<String, int> _notifiedIds = <String, int>{};
  AppLocalizations? _l10n;
  Timer? _notifyDebounce;

  /// 输入过程（如逐字符改主机地址）会连续触发多次建议变化：去抖 600ms，
  /// 只在状态稳定后把最终建议发成系统通知，避免每敲一个字弹一条。
  void _onAgentForNotifications() {
    _notifyDebounce?.cancel();
    _notifyDebounce = Timer(const Duration(milliseconds: 600), () {
      if (mounted) _dispatchNotifications();
    });
  }

  void _dispatchNotifications() {
    final ProactiveAgentController? agent = _proactiveAgent;
    final ProactiveNotifier? notifier = _proactiveNotifier;
    if (!(_maybeRead<SettingsService>()?.proactiveNotifications ?? false)) {
      final List<int> staleIds = _notifiedIds.values.toList(growable: false);
      _notifiedIds.clear();
      for (final int id in staleIds) {
        if (notifier != null) unawaited(notifier.cancel(id));
      }
      return;
    }
    final AppLocalizations? l10n = _l10n;
    if (agent == null || notifier == null || l10n == null || !mounted) return;
    final List<ProactiveSuggestion> list = agent.suggestions;
    // 按「标题+正文」去重而不是按建议 id：天空页重算会让同一场过境的
    // riseTime 毫秒变化导致 id 变化，但用户看到的仍是同一条提醒（同一分钟）。
    final Set<String> currentSignatures = <String>{};
    for (final ProactiveSuggestion s in list) {
      // 缺站址启动瞬间常见、且通常很快由定位恢复——只留面板卡，不发系统通知。
      if (s.action == ProactiveAction.openSettings) continue;
      final (String title, String body) = _notificationText(l10n, s);
      final String sig = '$title|$body';
      currentSignatures.add(sig);
      if (_notifiedIds.containsKey(sig)) continue;
      final int id = sig.hashCode & 0x7fffffff;
      _notifiedIds[sig] = id;
      unawaited(
        notifier.show(id: id, title: title, body: body).then((bool ok) {
          if (!ok) {
            _notifiedIds.remove(sig);
          } else if (!_notifiedIds.containsKey(sig)) {
            unawaited(notifier.cancel(id));
          }
        }),
      );
    }
    final List<String> gone = _notifiedIds.keys
        .where((String sig) => !currentSignatures.contains(sig))
        .toList(growable: false);
    for (final String sig in gone) {
      final int? id = _notifiedIds.remove(sig);
      if (id != null) unawaited(notifier.cancel(id));
    }
  }

  /// 点主动值守系统通知 → 切到 AI 值守页（底栏「AI」，索引 2）。
  void _openAgentWatchTab() {
    if (!mounted) return;
    _switchTab(2);
  }

  static String _hm(DateTime? t) {
    if (t == null) return '—';
    final DateTime local = t.toLocal();
    String two(int v) => v.toString().padLeft(2, '0');
    return '${two(local.hour)}:${two(local.minute)}';
  }

  (String, String) _notificationText(
    AppLocalizations l10n,
    ProactiveSuggestion s,
  ) {
    switch (s.action) {
      case ProactiveAction.reconnectReceiver:
        return (
          l10n.agentSuggestionReconnectTitle,
          l10n.agentReconnectReceiverDetail(s.host ?? '', s.port ?? 0),
        );
      case ProactiveAction.openSettings:
        return (l10n.agentSuggestionStationTitle, l10n.agentSetStationDetail);
      case ProactiveAction.openSky:
        final String detail = l10n.agentPassDetail(
          s.passName ?? '',
          _hm(s.passRise),
          (s.passMaxEl ?? 0).toStringAsFixed(0),
        );
        return (
          l10n.agentSuggestionPassTitle,
          s.passOffline ? '$detail · ${l10n.skyPassOfflineBadge}' : detail,
        );
      case ProactiveAction.openSpectrum:
        return (
          l10n.agentSuggestionSignalTitle,
          l10n.agentSignalDetail(
            ((s.signalFreqHz ?? 0) / 1e6).toStringAsFixed(4),
            (s.signalMode ?? '').isEmpty
                ? '—'
                : (s.signalMode ?? '').toUpperCase(),
            s.signalLevelDbfs == null
                ? '—'
                : s.signalLevelDbfs!.toStringAsFixed(1),
          ),
        );
    }
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _l10n = AppLocalizations.of(context);
    // 订阅原生回放终态：失败展示原因，正常完成不展示错误。
    _playSub?.cancel();
    final FilePlayer? player = _maybeRead();
    _playSub = player?.onState.listen((s) {
      if (!mounted || identical(s, _handledStopState)) return;
      if (s.reason != null) {
        setState(() {
          _playing = null;
          _playbackError = s.reason;
        });
      } else if (s.completed) {
        setState(() {
          _playing = null;
          _playbackError = null;
        });
      }
    });
    // Provider 就绪后创建一次本地主动 Agent；缺少可选依赖时降级不建。
    if (_proactiveAgent == null) {
      final SettingsService? settings = _maybeRead<SettingsService>();
      final RadioController? radio = _maybeRead<RadioController>();
      if (settings != null && radio != null) {
        _proactiveAgent = ProactiveAgentController(
          settings: settings,
          radio: radio,
          stations: _maybeRead<StationController>(),
        );
      }
    }
    if (_proactiveAgent != null && _proactiveNotifier == null) {
      _proactiveNotifier =
          widget.proactiveNotifier ??
          LocalProactiveNotifier(onTap: _openAgentWatchTab);
      _proactiveAgent!.addListener(_onAgentForNotifications);
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted) return;
        _onAgentForNotifications();
        // 通知点击冷启动：初始化后查询 launch details，命中则切 AI 值守页。
        unawaited(
          _proactiveNotifier?.handleLaunchTap() ?? Future<void>.value(),
        );
      });
    }
    if (!_bootConnectTried) {
      _bootConnectTried = true;
      // 首帧后再发起连接：connect() 会同步 notifyListeners，构建期触发会撞
      // Provider 的 _dirty 断言。
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) _connectSavedReceiverIfDisconnected();
      });
    }
  }

  @override
  void dispose() {
    _tabFade.dispose();
    WidgetsBinding.instance.removeObserver(this);
    _notifyDebounce?.cancel();
    _playSub?.cancel();
    _proactiveAgent?.removeListener(_onAgentForNotifications);
    _proactiveAgent?.dispose();
    super.dispose();
  }

  /// 可选读取：未注入 RecordingStore/FilePlayer（如外壳导航单测）时退化为
  /// null——录音页因此不渲染回放按钮，诚实空态、不假接。
  T? _maybeRead<T>() {
    try {
      return context.read<T>();
    } catch (_) {
      return null;
    }
  }

  String _playbackErrorReason(Object error) {
    if (error is PlatformException) {
      final message = error.message;
      return message == null || message.isEmpty
          ? error.code
          : '${error.code}: $message';
    }
    return error.toString();
  }

  /// 宽屏 NavigationRail 目的地（文案走 AppLocalizations，随 locale 重建）。
  List<NavigationRailDestination> _railDestinations(
    AppLocalizations l10n,
    int selectedIndex,
  ) {
    return <NavigationRailDestination>[
      NavigationRailDestination(
        icon: const Icon(Icons.waterfall_chart_outlined),
        selectedIcon: NavBounceIcon(
          key: ValueKey<String>('rail-0-${selectedIndex == 0}'),
          icon: Icons.waterfall_chart,
          active: selectedIndex == 0,
        ),
        label: Text(l10n.navSpectrum),
      ),
      NavigationRailDestination(
        icon: const Icon(Icons.public_outlined),
        selectedIcon: NavBounceIcon(
          key: ValueKey<String>('rail-1-${selectedIndex == 1}'),
          icon: Icons.public,
          active: selectedIndex == 1,
        ),
        label: Text(l10n.navSky),
      ),
      NavigationRailDestination(
        icon: const Icon(Icons.chat_bubble_outline),
        selectedIcon: NavBounceIcon(
          key: ValueKey<String>('rail-2-${selectedIndex == 2}'),
          icon: Icons.chat_bubble,
          active: selectedIndex == 2,
        ),
        label: Text(l10n.navAi),
      ),
      NavigationRailDestination(
        icon: const Icon(Icons.fiber_manual_record_outlined),
        selectedIcon: NavBounceIcon(
          key: ValueKey<String>('rail-3-${selectedIndex == 3}'),
          icon: Icons.fiber_manual_record,
          active: selectedIndex == 3,
        ),
        label: Text(l10n.navRecordings),
      ),
      NavigationRailDestination(
        icon: const Icon(Icons.history_outlined),
        selectedIcon: NavBounceIcon(
          key: ValueKey<String>('rail-4-${selectedIndex == 4}'),
          icon: Icons.history,
          active: selectedIndex == 4,
        ),
        label: Text(l10n.navActivity),
      ),
      NavigationRailDestination(
        icon: const Icon(Icons.settings_outlined),
        selectedIcon: NavBounceIcon(
          key: ValueKey<String>('rail-5-${selectedIndex == 5}'),
          icon: Icons.settings,
          active: selectedIndex == 5,
        ),
        label: Text(l10n.navSettings),
      ),
    ];
  }

  /// 窄屏底栏目的地（≤5，Material 3 建议）。
  /// 宽屏 NavigationRail 保留全部 6 项（Rail 不拥挤）；窄屏把「活动记录」
  /// 收进 AppBar 的历史入口，底栏只放 5 个高频项，避免图标+标签被压窄。
  /// [stackIndex] 指向 IndexedStack 子页下标，底栏位置与页下标解耦。
  List<({BottomNavigationBarItem item, int stackIndex})> _barDestinations(
    AppLocalizations l10n,
    int selectedStackIndex,
  ) {
    return <({BottomNavigationBarItem item, int stackIndex})>[
      (
        item: BottomNavigationBarItem(
          icon: const Icon(Icons.waterfall_chart_outlined),
          activeIcon: NavBounceIcon(
            key: ValueKey<String>('bar-0-${selectedStackIndex == 0}'),
            icon: Icons.waterfall_chart,
            active: selectedStackIndex == 0,
          ),
          label: l10n.navSpectrum,
        ),
        stackIndex: 0,
      ),
      (
        item: BottomNavigationBarItem(
          icon: const Icon(Icons.public_outlined),
          activeIcon: NavBounceIcon(
            key: ValueKey<String>('bar-1-${selectedStackIndex == 1}'),
            icon: Icons.public,
            active: selectedStackIndex == 1,
          ),
          label: l10n.navSky,
        ),
        stackIndex: 1,
      ),
      (
        item: BottomNavigationBarItem(
          icon: const Icon(Icons.chat_bubble_outline),
          activeIcon: NavBounceIcon(
            key: ValueKey<String>('bar-2-${selectedStackIndex == 2}'),
            icon: Icons.chat_bubble,
            active: selectedStackIndex == 2,
          ),
          label: l10n.navAi,
        ),
        stackIndex: 2,
      ),
      (
        item: BottomNavigationBarItem(
          icon: const Icon(Icons.fiber_manual_record_outlined),
          activeIcon: NavBounceIcon(
            key: ValueKey<String>('bar-3-${selectedStackIndex == 3}'),
            icon: Icons.fiber_manual_record,
            active: selectedStackIndex == 3,
          ),
          label: l10n.navRecordings,
        ),
        stackIndex: 3,
      ),
      (
        item: BottomNavigationBarItem(
          icon: const Icon(Icons.settings_outlined),
          activeIcon: NavBounceIcon(
            key: ValueKey<String>('bar-5-${selectedStackIndex == 5}'),
            icon: Icons.settings,
            active: selectedStackIndex == 5,
          ),
          label: l10n.navSettings,
        ),
        stackIndex: 5,
      ),
    ];
  }

  void _openSettings() {
    _switchTab(5);
  }

  /// AI 页空态「去设置」：切到设置页并滚到「AI 助手」分区。
  void _openAiSettings() {
    final bool changed = _index != 5;
    setState(() {
      _index = 5;
      _settingsAiFocusTick++;
    });
    if (changed) _tabFade.forward(from: 0.0);
  }

  /// 天空页取不到定位时的「手动填写坐标」：切到设置页并把「本站位置」滚进视口。
  void _openStationSettings() {
    final bool changed = _index != 5;
    setState(() {
      _index = 5;
      _settingsStationFocusTick++;
    });
    if (changed) _tabFade.forward(from: 0.0);
  }

  /// 首跑引导「去设置」：切到设置页并把「多设备网关（配对）」分区滚进视口
  /// （引导第 2 步说的「发现电脑（局域网）/手填地址」就在这个分区）。
  void _openGatewaySettings() {
    final bool changed = _index != 5;
    setState(() {
      _index = 5;
      _settingsGatewayFocusTick++;
    });
    if (changed) _tabFade.forward(from: 0.0);
  }

  void _openTelescopeSetupGuide() {
    final bool changed = _index != 2;
    setState(() {
      _chatDraft = telescopeSetupGuideDraft;
      _chatDraftRevision++;
      _index = 2;
    });
    if (changed) _tabFade.forward(from: 0.0);
  }

  AppBar _buildAppBar(AppLocalizations l10n) {
    final DeviceGatewayStatusController? desktopStatus =
        _maybeRead<DeviceGatewayStatusController>();
    // 两行状态（本机 rtl_tcp / 桌面网关）放到 AppBar 下方的独立状态条：
    // 顶栏标题只留 "MBDSDR"，不再与 4 个动作图标抢宽度（窄屏曾把
    // 「桌面未配对 · 去设置」截成「桌面未配对 · 去…」）。
    final double statusLineH =
        MediaQuery.textScalerOf(context).scale(AppTokens.annotationFontSize) * 1.5;
    final double statusBarH = statusLineH * 2 + 8;
    return AppBar(
      title: const Text('MBDSDR'),
      bottom: PreferredSize(
        preferredSize: Size.fromHeight(statusBarH),
        child: Padding(
          padding: const EdgeInsets.only(
            left: AppTokens.spacingL,
            right: AppTokens.spacingL,
            bottom: 6,
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            mainAxisAlignment: MainAxisAlignment.center,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Consumer<RadioController>(
                builder: (BuildContext context, RadioController radio, _) {
                  return ConnectionStatusLine(radio: radio);
                },
              ),
              if (desktopStatus != null)
                DesktopHardwareStatusLine(onTap: _openGatewaySettings),
            ],
          ),
        ),
      ),
      actions: <Widget>[
        // 主动 Agent 有未处理建议时在顶栏常驻提醒（任何页面可见），点击直达 AI 值守页。
        if (_proactiveAgent != null)
          ListenableBuilder(
            listenable: _proactiveAgent!,
            builder: (BuildContext context, _) {
              final int count = _proactiveAgent!.suggestions.length;
              return AnimatedSwitcher(
                duration: const Duration(milliseconds: 260),
                switchInCurve: Curves.easeOutCubic,
                switchOutCurve: Curves.easeInCubic,
                transitionBuilder: (Widget child, Animation<double> a) {
                  return FadeTransition(
                    opacity: a,
                    child: ScaleTransition(
                      scale: Tween<double>(begin: 0.6, end: 1.0).animate(a),
                      child: child,
                    ),
                  );
                },
                child: count == 0
                    ? const SizedBox.shrink(key: ValueKey<String>('bell-off'))
                    : IconButton(
                        key: const ValueKey<String>('bell-on'),
                        icon: const Icon(Icons.notifications_active_outlined),
                        color: AppTokens.accent,
                        padding: EdgeInsets.zero,
                        style: IconButton.styleFrom(
                          fixedSize: const Size(
                            AppTokens.touchMin,
                            AppTokens.touchMin,
                          ),
                          padding: EdgeInsets.zero,
                          tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                        ),
                        tooltip: l10n.agentPendingTooltip(count),
                        onPressed: () => _switchTab(2),
                      ),
              );
            },
          ),
        IconButton(
          icon: const Icon(Icons.cloud_outlined),
          tooltip: l10n.tooltipRemoteSky,
          onPressed: () => Navigator.of(context).push(
            MaterialPageRoute<void>(
              builder: (_) =>
                  RemoteSkyPage(onOpenSettings: _openGatewaySettings),
            ),
          ),
        ),
        // 「帮助」入口：应用内手册（sdroxide F1 模式），快速开始/页面导览/
        // 解调模式/FAQ/术语速查。随时可查，不占导航位。
        IconButton(
          icon: const Icon(Icons.help_outline),
          tooltip: l10n.tooltipHelp,
          onPressed: () => Navigator.of(
            context,
          ).push(MaterialPageRoute<void>(builder: (_) => const HelpPage())),
        ),
        // 「活动记录」入口：窄屏底栏收敛到 5 项后它不在底栏里，从 AppBar 进入
        // （宽屏 Rail 本就有该项，这里作为快捷入口，行为一致）。
        IconButton(
          icon: const Icon(Icons.history),
          tooltip: l10n.tooltipActivityLog,
          onPressed: () => _switchTab(4),
        ),
      ],
    );
  }

  Widget _buildBody() {
    return Consumer<SettingsService>(
      builder: (BuildContext context, SettingsService settings, _) {
        final RadioController radio = context.read<RadioController>();
        // 首跑引导（OnAir 向导模式轻量版）：未看过时横幅挂 body 顶部，
        // 不阻断操作；「知道了」写持久化标记后永不再现。
        // 首跑引导只在频谱页（首页，index 0）挂出，不再挤压天空/过境等页。
        final bool showGuide = !settings.firstRunGuideSeen && _index == 0;
        // 回放注入：store 解析 wav 绝对路径，player 走 mbdsdr/audio 通道。
        // 任一缺失（导航单测）→ onPlay/onStop 为 null，录音页不渲染假播放按钮。
        final RecordingStore? store = _maybeRead<RecordingStore>();
        final FilePlayer? player = _maybeRead<FilePlayer>();
        final UsbGnssController? usbGnss = _maybeRead<UsbGnssController>();
        final StationController? stations = _maybeRead<StationController>();
        // 多会话存储可选注入：未提供（如导航单测）时 ChatPage 退化为纯内存单会话。
        final ChatSessionStore? chatSessions = _maybeRead<ChatSessionStore>();
        Station? station;
        if (settings.hasManualStation) {
          station = Station(
            lat: settings.stationLat!,
            lon: settings.stationLon!,
            alt: settings.stationAlt!,
          );
        }
        final Widget stack = IndexedStack(
          index: _index,
          children: <Widget>[
            SpectrumPage(
              controller: radio,
              rtlHost: settings.rtlHost,
              rtlPort: settings.rtlPort,
              controlHubHost: settings.controlHubHost,
              controlHubPort: settings.controlHubPort,
              bookmarks: settings.bookmarks,
              onAddBookmark: (name, hz, mode, bw) => settings.addBookmark(
                name: name,
                frequencyHz: hz,
                mode: mode,
                bandwidthHz: bw,
              ),
              onRemoveBookmark: (hz) => settings.removeBookmark(hz),
              fixedMarksHz: settings.fixedMarksHz,
              onAddFixedMark: () =>
                  settings.addFixedMarkHz(radio.freqHz.toDouble()),
              onRemoveFixedMark: (hz) => settings.removeFixedMarkHz(hz),
              onMarkChanged: (oldHz, newHz) {
                // 拖动/键盘微调：先删旧再落新，立即持久化。
                settings.removeFixedMarkHz(oldHz);
                settings.addFixedMarkHz(newHz);
              },
              onOpenSettings: _openSettings,
            ),
            widget.skyPageBuilder?.call(station, radio) ??
                SkyPage(
                  manualStation: station,
                  radio: radio,
                  usbGnss: usbGnss,
                  stationController: stations,
                  poseReporter: PoseReporter(settings: settings),
                  settings: settings,
                  onOpenSetupGuide: _openTelescopeSetupGuide,
                  onOpenStationSettings: _openStationSettings,
                  onPassesChanged: (pass, offline) {
                    _proactiveAgent?.updateNextPass(pass, offline: offline);
                  },
                ),
            ChatPage(
              isConfigured: settings.apiKey.isNotEmpty,
              // 每次发送时新建 client：闭包实时读取当前 aiManualMode，
              // 模式切换后下一轮对话立即生效。
              clientFactory: () => AiClient(
                apiKey: settings.apiKey,
                model: settings.apiModel,
                tools: buildRadioTools(
                  radio,
                  manualMode: settings.aiManualMode,
                  // 只注入共享仲裁快照；null 时明确拒绝，不回退未仲裁手填快照。
                  passesService: _passesService,
                  stationSnapshotProvider: () => stations?.snapshot,
                  // 书签/录音索引的实时视图：每次发送现取（闭包捕获 settings），
                  // 保证 list_bookmarks / list_recordings 读到的是当前真值。
                  bookmarksProvider: () => settings.bookmarks,
                  recordingsProvider: () => settings.recordings,
                ),
              ),
              manualMode: settings.aiManualMode,
              onOpenSettings: _openAiSettings,
              store: chatSessions,
              initialDraft: _chatDraft,
              draftRevision: _chatDraftRevision,
              proactiveAgent: _proactiveAgent,
              onOpenSky: () => _switchTab(1),
              onOpenSpectrum: () => _switchTab(0),
            ),
            RecordingsPage(
              radio: radio,
              settings: settings,
              store: store,
              onOpenConnect: () => _switchTab(0),
              // 有 wavFileName 的条目才渲染播放按钮；store/player 齐全才可点。
              onPlay: (store != null && player != null)
                  ? (RecordingMeta meta) async {
                      final requestGeneration = ++_playRequestGeneration;
                      final wav = meta.wavFileName;
                      if (wav == null || wav.isEmpty) return;
                      if (!mounted ||
                          requestGeneration != _playRequestGeneration) {
                        return;
                      }
                      setState(() => _playbackError = null);
                      try {
                        final dir = await store.recordingsDir();
                        if (!mounted ||
                            requestGeneration != _playRequestGeneration) {
                          return;
                        }
                        await player.startFile(
                          path: '${dir.path}/$wav',
                          sampleRate:
                              meta.sampleRateHz ??
                              RadioController.audioSampleRateHz,
                          channels: meta.channels ?? 1,
                        );
                        if (!mounted ||
                            requestGeneration != _playRequestGeneration) {
                          return;
                        }
                        // 原生可能在 startFile 回复前已播完/失败，勿用迟到的
                        // 成功回复重新选中该项；终态由 onState 统一处理。
                        if (player.state.completed ||
                            player.state.reason != null) {
                          return;
                        }
                        setState(() {
                          _playing = meta;
                          _playbackError = null;
                        });
                      } catch (error) {
                        if (!mounted ||
                            requestGeneration != _playRequestGeneration) {
                          return;
                        }
                        setState(() {
                          _playing = null;
                          _playbackError = _playbackErrorReason(error);
                        });
                      }
                    }
                  : null,
              onStop: (player != null)
                  ? () async {
                      final requestGeneration = ++_playRequestGeneration;
                      try {
                        await player.stopFile();
                      } catch (error) {
                        if (!mounted ||
                            requestGeneration != _playRequestGeneration) {
                          return;
                        }
                        // 停止异常不一定代表仍在播放：以 FilePlayer 对账后的
                        // 原生快照决定选中项，并保留原始停止错误。
                        final state = player.state;
                        _handledStopState = state;
                        final stopReason = _playbackErrorReason(error);
                        final reconciledReason = state.reason;
                        setState(() {
                          if (!state.playing) _playing = null;
                          _playbackError = state.stopOutcomeUncertain
                              ? (reconciledReason ?? stopReason)
                              : (reconciledReason == null ||
                                        reconciledReason.isEmpty
                                    ? stopReason
                                    : '$stopReason; $reconciledReason');
                        });
                        return;
                      }
                      if (!mounted ||
                          requestGeneration != _playRequestGeneration) {
                        return;
                      }
                      setState(() {
                        _playing = null;
                        _playbackError = null;
                      });
                    }
                  : null,
              playing: _playing,
              playbackError: _playbackError,
              onDismissPlaybackError: () =>
                  setState(() => _playbackError = null),
            ),
            const ActivityLogPage(),
            widget.settingsPageBuilder?.call(settings, radio) ??
                SettingsPage(
                  settings: settings,
                  radio: radio,
                  aiFocusTick: _settingsAiFocusTick,
                  stationFocusTick: _settingsStationFocusTick,
                  gatewayFocusTick: _settingsGatewayFocusTick,
                ),
          ],
        );
        final Widget animated = FadeTransition(
          opacity: _tabOpacity,
          child: stack,
        );
        if (!showGuide) return animated;
        return Column(
          children: <Widget>[
            FirstRunGuide(
              onOpenSettings: _openGatewaySettings,
              onOpenSky: () => _switchTab(1),
              onDismiss: () => settings.firstRunGuideSeen = true,
            ),
            Expanded(child: animated),
          ],
        );
      },
    );
  }

  @override
  Widget build(BuildContext context) {
    return LayoutBuilder(
      builder: (BuildContext context, BoxConstraints constraints) {
        final AppLocalizations l10n = AppLocalizations.of(context)!;
        final AppBar appBar = _buildAppBar(l10n);
        final Widget body = _buildBody();
        final List<({BottomNavigationBarItem item, int stackIndex})>
        barDestinations = _barDestinations(l10n, _index == 4 ? -1 : _index);
        if (constraints.maxWidth >= 720) {
          return Scaffold(
            appBar: appBar,
            body: Row(
              children: <Widget>[
                NavigationRail(
                  extended: constraints.maxWidth >= 900,
                  selectedIndex: _index,
                  onDestinationSelected: _switchTab,
                  destinations: _railDestinations(l10n, _index),
                ),
                const VerticalDivider(
                  width: 1,
                  thickness: 1,
                  color: AppTokens.cardEdge,
                ),
                Expanded(child: body),
              ],
            ),
          );
        }
        final int barIndex = barDestinations.indexWhere(
          (d) => d.stackIndex == _index,
        );
        final bool barOnPage = barIndex >= 0;
        return Scaffold(
          appBar: appBar,
          body: body,
          bottomNavigationBar: BottomNavigationBar(
            // 显式 fixed：传了 selected/unselected 颜色时 Flutter 默认会变成
            // shifting（未选中项隐藏文字），原界面是 5 项都带标签。
            type: BottomNavigationBarType.fixed,
            // 底栏位置与 IndexedStack 页下标解耦。当前页不在底栏（活动记录）时
            // indexWhere 返回 -1；BottomNavigationBar 断言 currentIndex >= 0
            //（真机点历史入口直接红屏），故传合法下标 0 占位，并把颜色与图标都
            // 按未选中渲染，不高亮任何一项。
            currentIndex: barOnPage ? barIndex : 0,
            selectedItemColor: barOnPage ? null : AppTokens.textSecondary,
            unselectedItemColor: barOnPage ? null : AppTokens.textSecondary,
            selectedFontSize: barOnPage ? 14.0 : 12.0,
            onTap: (int i) => _switchTab(barDestinations[i].stackIndex),
            items: <BottomNavigationBarItem>[
              for (final d in barDestinations)
                barOnPage
                    ? d.item
                    : BottomNavigationBarItem(
                        icon: d.item.icon,
                        label: d.item.label,
                      ),
            ],
          ),
        );
      },
    );
  }
}
