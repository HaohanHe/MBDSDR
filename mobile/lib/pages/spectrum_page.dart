// 频谱页：头部控制区 + 紧凑仪器状态栏 + 统一频谱/瀑布显示。
//
// 诚实原则：未连接 rtl_tcp 时绝不画模拟峰，只给空态（复用 EmptyState）+ 连接按钮。
// 状态栏信息全部来自真实 controller / 最新帧：RSSI 取最新帧峰值 dBFS（真实测量）；
// 静噪（SQ）基于解调音频真实 RMS 电平门控，显示 OPEN/CLOSED/OFF，不造假读数。
// 构造契约固定：SpectrumPage({controller, rtlHost, rtlPort, onOpenSettings})。
library;

import 'dart:async';

import 'package:flutter/material.dart';

import '../app/readout_source.dart';
import '../app/tokens.dart';
import '../dsp/fft_processor.dart';
import '../l10n/gen/app_localizations.dart';
import '../models/bookmark.dart';
import '../models/radio_state.dart';
import '../services/control_hub_client.dart';
import '../services/radio_controller.dart';
import '../services/reconnect_copy.dart';
import '../widgets/app_toast.dart';
import '../widgets/empty_state.dart';
import '../widgets/remote_decoder_panel.dart';
import '../widgets/s_meter.dart';
import '../widgets/spectrum_display.dart';
import '../widgets/haptics.dart';

/// 由解调模式派生的信道带宽（Hz）。移动端带宽随模式而定，不单独控制。
int bandwidthForMode(DemodMode mode) => switch (mode) {
  DemodMode.nfm => 12500,
  DemodMode.wfm => 200000,
};

/// 频谱页文案束：纯模型默认中文（与历史钉扎字面量逐字一致），
/// widget 侧从 AppLocalizations 注入其他语言；无 l10n 祖先时回落中文。
final RegExp _errorPrefixLike = RegExp(
  r'^[A-Za-z_$][A-Za-z0-9_$.]*( [A-Za-z]+)?:\s+',
);

/// 频谱 toast 的短原因：去掉异常类名前缀（如 `Bad state:` / `SocketException:`），
/// 保留人能看懂的原因部分；为空时回退中性文案。
String shortSpectrumError(Object error) {
  final String raw = error.toString().trim();
  final String text = raw.replaceFirst(_errorPrefixLike, '').trim();
  return text.isEmpty ? '未知错误' : text;
}

class SpectrumStrings {
  const SpectrumStrings({
    required this.unknownError,
    required this.noRealtimeIq,
    required this.connectError,
    required this.notConnectedTitle,
    required this.retryConnect,
    required this.setRtlTcpAddress,
    required this.reconnecting,
    required this.connecting,
    required this.squelchOpen,
    required this.squelchClosed,
    required this.squelchOff,
    required this.autoGain,
    required this.disconnect,
    required this.frequencyDialogTitle,
    required this.cancel,
    required this.frequencyInvalid,
    required this.confirm,
    required this.scanTitle,
    required this.scanStartLabel,
    required this.scanEndLabel,
    required this.scanDirection,
    required this.scanUp,
    required this.scanDown,
    required this.scanHitHold,
    required this.scanContinueNow,
    required this.scanInvalidNumbers,
    required this.scanEndAfterStart,
    required this.scanFreqPositive,
    required this.start,
    required this.bookmarkTitle,
    required this.bookmarkNameHint,
    required this.bookmarkSave,
    required this.sampleRateLabel,
    required this.sampleRateUnknownUnsupported,
    required this.sampleRateUnknownOutOfRange,
    required this.gain,
    required this.mute,
    required this.unmute,
    required this.squelch,
    required this.threshold,
    required this.auto,
    required this.persistence,
    required this.clear,
    required this.persistenceOff,
    required this.persistenceLow,
    required this.persistenceHigh,
    required this.recordingStopTooltip,
    required this.recordingStartTooltip,
    required this.recordingNotConnectedTooltip,
    required this.recordingActive,
    required this.record,
    required this.scanPaused,
    required this.scanning,
    required this.resume,
    required this.pause,
    required this.stop,
    required this.scanNearbyTooltip,
    required this.scanNeedsDevice,
    required this.scanNeedsConnection,
    required this.bookmarkCurrent,
    required this.bookmarkedCurrent,
    required this.pinTooltip,
    required this.markedCurrent,
    required this.pinCurrentHint,
    required this.calipersTitle,
    required this.placeCursorA,
    required this.placeCursorB,
    required this.placeCursorNeedsConnection,
    required this.clearCursors,
    required this.plotSemanticsLabel,
    required this.plotSemanticsHint,
    AppLocalizations? l10n,
  }) : _l10n = l10n;

  final String unknownError;
  final String noRealtimeIq;
  final String connectError;
  final String notConnectedTitle;
  final String retryConnect;
  final String setRtlTcpAddress;
  final String reconnecting;
  final String connecting;
  final String squelchOpen;
  final String squelchClosed;
  final String squelchOff;
  final String autoGain;
  final String disconnect;
  final String frequencyDialogTitle;
  final String cancel;
  final String frequencyInvalid;
  final String confirm;
  final String scanTitle;
  final String scanStartLabel;
  final String scanEndLabel;
  final String scanDirection;
  final String scanUp;
  final String scanDown;
  final String scanHitHold;
  final String scanContinueNow;
  final String scanInvalidNumbers;
  final String scanEndAfterStart;
  final String scanFreqPositive;
  final String start;
  final String bookmarkTitle;
  final String bookmarkNameHint;
  final String bookmarkSave;
  final String sampleRateLabel;
  final String sampleRateUnknownUnsupported;
  final String sampleRateUnknownOutOfRange;
  final String gain;
  final String mute;
  final String unmute;
  final String squelch;
  final String threshold;
  final String auto;
  final String persistence;
  final String clear;
  final String persistenceOff;
  final String persistenceLow;
  final String persistenceHigh;
  final String recordingStopTooltip;
  final String recordingStartTooltip;
  final String recordingNotConnectedTooltip;
  final String recordingActive;
  final String record;
  final String scanPaused;
  final String scanning;
  final String resume;
  final String pause;
  final String stop;
  final String scanNearbyTooltip;
  final String scanNeedsDevice;
  final String scanNeedsConnection;
  final String bookmarkCurrent;
  final String bookmarkedCurrent;
  final String pinTooltip;
  final String markedCurrent;
  final String pinCurrentHint;
  final String calipersTitle;
  final String placeCursorA;
  final String placeCursorB;
  final String placeCursorNeedsConnection;
  final String clearCursors;
  final String plotSemanticsLabel;
  final String plotSemanticsHint;

  /// 非 null 时，带插值的方法直接委托给生成的 l10n 方法。
  final AppLocalizations? _l10n;

  static const SpectrumStrings zh = SpectrumStrings(
    unknownError: '未知错误',
    noRealtimeIq: '当前没有实时数据，连接接收机后这里会显示频谱。',
    connectError: '连接错误',
    notConnectedTitle: '未连接 rtl_tcp',
    retryConnect: '重试连接',
    setRtlTcpAddress: '设置 rtl_tcp 地址',
    reconnecting: '连接中断，自动重连中',
    connecting: '正在连接 rtl_tcp…',
    squelchOpen: '静噪打开 · 有声',
    squelchClosed: '静噪关闭 · 静音',
    squelchOff: '静噪关闭',
    autoGain: '自动增益',
    disconnect: '断开',
    frequencyDialogTitle: '输入频率 (MHz)',
    cancel: '取消',
    frequencyInvalid: '请输入数字，如 145.800',
    confirm: '确定',
    scanTitle: '范围扫描',
    scanStartLabel: '起始 (MHz)',
    scanEndLabel: '结束 (MHz)',
    scanDirection: '方向',
    scanUp: '上行',
    scanDown: '下行',
    scanHitHold: '命中停留',
    scanContinueNow: '立即继续',
    scanInvalidNumbers: '请输入数字（MHz），如 144.800',
    scanEndAfterStart: '结束频率需大于起始频率',
    scanFreqPositive: '频率需大于 0',
    start: '开始',
    bookmarkTitle: '收藏此频点',
    bookmarkNameHint: '名称（可留空，默认显示频率）',
    bookmarkSave: '收藏',
    sampleRateLabel: '采样率',
    sampleRateUnknownUnsupported: '未知（设备未报告采样率范围）',
    sampleRateUnknownOutOfRange: '未知（当前速率不在可用档位内）',
    gain: '增益',
    mute: '静音',
    unmute: '取消静音',
    squelch: '静噪',
    threshold: '门限',
    auto: '自动',
    persistence: '余晖',
    clear: '清除',
    persistenceOff: '关',
    persistenceLow: '低',
    persistenceHigh: '高',
    recordingStopTooltip: '停止录制并保存 .wav',
    recordingStartTooltip: '录制当前解调音频（落盘 .wav）',
    recordingNotConnectedTooltip: '未连接 rtl_tcp：无真实解调音频可录制',
    recordingActive: '录制中…',
    record: '录制',
    scanPaused: '已暂停',
    scanning: '扫描中',
    resume: '恢复',
    pause: '暂停',
    stop: '停止',
    scanNearbyTooltip: '在当前频率附近范围扫描',
    scanNeedsDevice: '需连接设备后才能范围扫描',
    scanNeedsConnection: '范围扫描（需连接）',
    bookmarkCurrent: '收藏当前频点',
    bookmarkedCurrent: '已收藏当前频点',
    pinTooltip: '钉住此频点为固定标记',
    markedCurrent: '已标记当前频点',
    pinCurrentHint: '钉住当前频点（画布琥珀虚线）',
    calipersTitle: '测频差游标 A/B（只读测量，不调谐）',
    placeCursorA: '在视窗中心放游标 A',
    placeCursorB: '在视窗中心放游标 B',
    placeCursorNeedsConnection: '需连接后才能放置游标',
    clearCursors: '清除游标 A/B',
    plotSemanticsLabel: '频谱图',
    plotSemanticsHint: '点击或拖动放置游标与标记',
  );

  factory SpectrumStrings.of(AppLocalizations l10n) => SpectrumStrings(
    unknownError: l10n.spectrumUnknownError,
    noRealtimeIq: l10n.spectrumNoRealtimeIq,
    connectError: l10n.spectrumConnectError,
    notConnectedTitle: l10n.emptyNotConnectedTitle,
    retryConnect: l10n.spectrumRetryConnect,
    setRtlTcpAddress: l10n.spectrumSetRtlTcpAddress,
    reconnecting: l10n.statusReconnecting,
    connecting: l10n.spectrumConnecting,
    squelchOpen: l10n.spectrumSquelchOpen,
    squelchClosed: l10n.spectrumSquelchClosed,
    squelchOff: l10n.spectrumSquelchOff,
    autoGain: l10n.spectrumAutoGain,
    disconnect: l10n.spectrumDisconnect,
    frequencyDialogTitle: l10n.spectrumFrequencyDialogTitle,
    cancel: l10n.chatCancel,
    frequencyInvalid: l10n.spectrumFrequencyInvalid,
    confirm: l10n.spectrumConfirm,
    scanTitle: l10n.spectrumScanTitle,
    scanStartLabel: l10n.spectrumScanStartLabel,
    scanEndLabel: l10n.spectrumScanEndLabel,
    scanDirection: l10n.spectrumScanDirection,
    scanUp: l10n.spectrumScanUp,
    scanDown: l10n.spectrumScanDown,
    scanHitHold: l10n.spectrumScanHitHold,
    scanContinueNow: l10n.spectrumScanContinueNow,
    scanInvalidNumbers: l10n.spectrumScanInvalidNumbers,
    scanEndAfterStart: l10n.spectrumScanEndAfterStart,
    scanFreqPositive: l10n.spectrumScanFreqPositive,
    start: l10n.spectrumStart,
    bookmarkTitle: l10n.spectrumBookmarkTitle,
    bookmarkNameHint: l10n.spectrumBookmarkNameHint,
    bookmarkSave: l10n.spectrumBookmarkSave,
    sampleRateLabel: l10n.deviceSampleRateLabel,
    sampleRateUnknownUnsupported: l10n.spectrumSampleRateUnknownUnsupported,
    sampleRateUnknownOutOfRange: l10n.spectrumSampleRateUnknownOutOfRange,
    gain: l10n.spectrumGain,
    mute: l10n.settingsMute,
    unmute: l10n.settingsUnmute,
    squelch: l10n.spectrumSquelch,
    threshold: l10n.spectrumThreshold,
    auto: l10n.spectrumAuto,
    persistence: l10n.spectrumPersistence,
    clear: l10n.spectrumClear,
    persistenceOff: l10n.spectrumPersistenceOff,
    persistenceLow: l10n.spectrumPersistenceLow,
    persistenceHigh: l10n.spectrumPersistenceHigh,
    recordingStopTooltip: l10n.spectrumRecordingStopTooltip,
    recordingStartTooltip: l10n.spectrumRecordingStartTooltip,
    recordingNotConnectedTooltip: l10n.spectrumRecordingNotConnectedTooltip,
    recordingActive: l10n.spectrumRecordingActive,
    record: l10n.spectrumRecord,
    scanPaused: l10n.spectrumScanPaused,
    scanning: l10n.spectrumScanning,
    resume: l10n.spectrumResume,
    pause: l10n.spectrumPause,
    stop: l10n.spectrumStop,
    scanNearbyTooltip: l10n.spectrumScanNearbyTooltip,
    scanNeedsDevice: l10n.spectrumScanNeedsDevice,
    scanNeedsConnection: l10n.spectrumScanNeedsConnection,
    bookmarkCurrent: l10n.spectrumBookmarkCurrent,
    bookmarkedCurrent: l10n.spectrumBookmarkedCurrent,
    pinTooltip: l10n.spectrumPinTooltip,
    markedCurrent: l10n.spectrumMarkedCurrent,
    pinCurrentHint: l10n.spectrumPinCurrentHint,
    calipersTitle: l10n.spectrumCalipersTitle,
    placeCursorA: l10n.spectrumPlaceCursorA,
    placeCursorB: l10n.spectrumPlaceCursorB,
    placeCursorNeedsConnection: l10n.spectrumPlaceCursorNeedsConnection,
    clearCursors: l10n.spectrumClearCursors,
    plotSemanticsLabel: l10n.spectrumPlotSemanticsLabel,
    plotSemanticsHint: l10n.spectrumPlotSemanticsHint,
    l10n: l10n,
  );

  String tuneFailed(String error) =>
      _l10n?.spectrumTuneFailed(error) ??
      '调谐失败：没能切到目标频率。下一步：确认已连接后再试（原始信息：$error）';

  String gainValue(String gain) =>
      _l10n?.spectrumGainValue(gain) ?? '增益 $gain dB';

  String connectTo(String host, String port) =>
      _l10n?.spectrumConnectTo(host, port) ?? '连接 $host:$port';

  String scanSummary(String db) =>
      _l10n?.spectrumScanSummary(db) ?? '步进 25 kHz · 命中门限 $db dBFS';

  String recordingFailed(String error) =>
      _l10n?.spectrumRecordingFailed(error) ??
      '录音操作失败：下一步：确认已连接且存储可写后重试（原始信息：$error）';
}

/// 调谐失败必须显式反馈；未连接/写失败不能变成未捕获异步异常。
Future<void> _setFrequencyOrReport(
  BuildContext context,
  RadioApi controller,
  int hz,
) async {
  final AppLocalizations? l10n = AppLocalizations.of(context);
  final SpectrumStrings t = l10n == null
      ? SpectrumStrings.zh
      : SpectrumStrings.of(l10n);
  try {
    await controller.setFrequencyHz(hz);
  } catch (e) {
    if (!context.mounted) return;
    debugPrint('SpectrumPage: tune failed: $e');
    AppToast.show(context, t.tuneFailed(shortSpectrumError(e)), error: true);
  }
}

class SpectrumPage extends StatefulWidget {
  /// 收音机接口（运行时为 ChangeNotifier，用于监听状态）。
  final RadioApi controller;

  /// rtl_tcp 主机（空串表示未配置，引导去设置页）。
  final String rtlHost;

  /// rtl_tcp 端口。
  final int rtlPort;

  /// 书签列表（名称/频率/模式/带宽），来自真实持久化，默认空。
  final List<Bookmark> bookmarks;

  /// 收藏当前频点：由页面收集名称后，连同真实频率/当前模式/带宽一起回调。
  final void Function(
    String name,
    int frequencyHz,
    String mode,
    int bandwidthHz,
  )?
  onAddBookmark;

  /// 按频率移除书签。
  final ValueChanged<int>? onRemoveBookmark;

  /// 固定频率标记（Hz），来自真实持久化，默认空。
  final List<double> fixedMarksHz;

  /// 钉住当前频点为固定标记。
  final VoidCallback? onAddFixedMark;

  /// 按频率移除固定标记。
  final ValueChanged<double>? onRemoveFixedMark;

  /// 标记被拖动/键盘微调后回调 (旧Hz → 新Hz)，立即持久化。
  final void Function(double oldHz, double newHz)? onMarkChanged;

  /// 空 host 时引导用户去设置页。
  final VoidCallback? onOpenSettings;

  /// 桌面 ControlHub HTTP 主机（空串 = 不启用远程解码查看）。可选，
  /// 默认空串以保持既有构造调用方（含测试）不受影响。
  final String controlHubHost;

  /// 桌面 ControlHub HTTP 端口。
  final int controlHubPort;

  const SpectrumPage({
    super.key,
    required this.controller,
    required this.rtlHost,
    required this.rtlPort,
    this.bookmarks = const <Bookmark>[],
    this.onAddBookmark,
    this.onRemoveBookmark,
    this.fixedMarksHz = const <double>[],
    this.onAddFixedMark,
    this.onRemoveFixedMark,
    this.onMarkChanged,
    this.onOpenSettings,
    this.controlHubHost = '',
    this.controlHubPort = 8080,
  });

  @override
  State<SpectrumPage> createState() => _SpectrumPageState();
}

class _SpectrumPageState extends State<SpectrumPage> {
  // 余晖档位与清除节拍为页面本地状态（不落盘）；off 为默认，与历史行为一致。
  SpectrumPersistence _persistence = SpectrumPersistence.off;
  int _clearTick = 0;

  // 只读测频差游标 A/B：页面本地态（不持久化，对齐桌面 cursorClear 语义）。
  // 纯画布叠加测量线，点「游标A/B」落在当前视窗中心（=当前调谐频率）；
  // 不改 DSP、不调谐、不写书签。置 null = 不画。
  double? _cursorAHz;
  double? _cursorBHz;

  @override
  Widget build(BuildContext context) {
    final controller = widget.controller;
    return ListenableBuilder(
      listenable: controller as Listenable,
      builder: (context, _) {
        return Scaffold(
          backgroundColor: AppTokens.bgMain,
          body: SafeArea(
            child: LayoutBuilder(
              builder: (context, constraints) {
                // 宽屏（横屏/平板）：控制区在左，显示区在右；否则竖排。
                final wide = constraints.maxWidth >= 600;
                final panelW = (constraints.maxWidth * 0.30).clamp(
                  240.0,
                  340.0,
                );
                final panel = _ControlPanel(
                  controller: controller,
                  rtlHost: widget.rtlHost,
                  rtlPort: widget.rtlPort,
                  bookmarks: widget.bookmarks,
                  onAddBookmark: widget.onAddBookmark,
                  onRemoveBookmark: widget.onRemoveBookmark,
                  persistence: _persistence,
                  onPersistenceChanged: (m) => setState(() => _persistence = m),
                  onClearPersistence: () => setState(() => _clearTick += 1),
                  fixedMarksHz: widget.fixedMarksHz,
                  onAddFixedMark: widget.onAddFixedMark,
                  onRemoveFixedMark: widget.onRemoveFixedMark,
                  cursorAHz: _cursorAHz,
                  cursorBHz: _cursorBHz,
                  onPlaceCursorA:
                      controller.status == ConnectionStatus.connected
                      ? () => setState(
                          () => _cursorAHz = controller.freqHz.toDouble(),
                        )
                      : null,
                  onPlaceCursorB:
                      controller.status == ConnectionStatus.connected
                      ? () => setState(
                          () => _cursorBHz = controller.freqHz.toDouble(),
                        )
                      : null,
                  onClearCursors: (_cursorAHz != null || _cursorBHz != null)
                      ? () => setState(() {
                          _cursorAHz = null;
                          _cursorBHz = null;
                        })
                      : null,
                  controlHubHost: widget.controlHubHost,
                  controlHubPort: widget.controlHubPort,
                  onOpenSettings: widget.onOpenSettings,
                  // 竖屏：连接/断开置顶，不必先滚过整列滑杆。
                  primaryActionFirst: !wide,
                );
                final display = _DisplayArea(
                  controller: controller,
                  rtlHost: widget.rtlHost,
                  rtlPort: widget.rtlPort,
                  persistence: _persistence,
                  persistenceClearTick: _clearTick,
                  fixedMarksHz: widget.fixedMarksHz,
                  onMarkChanged: widget.onMarkChanged,
                  onRemoveFixedMark: widget.onRemoveFixedMark,
                  onOpenSettings: widget.onOpenSettings,
                  cursorAHz: _cursorAHz,
                  cursorBHz: _cursorBHz,
                );
                return wide
                    ? Row(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          SizedBox(width: panelW, child: panel),
                          Expanded(child: display),
                        ],
                      )
                    : Column(
                        children: [
                          // 竖排：控制面板内容较高时内部滚动（loose），
                          // 不撑破 Column；内容短时仍按自然高度。
                          Flexible(child: panel),
                          Expanded(child: display),
                        ],
                      );
              },
            ),
          ),
        );
      },
    );
  }
}

/// 显示区：根据连接状态给空态 / 转圈 / 真实频谱。
class _DisplayArea extends StatelessWidget {
  final RadioApi controller;
  final String rtlHost;
  final int rtlPort;
  final SpectrumPersistence persistence;
  final int persistenceClearTick;
  final List<double> fixedMarksHz;
  final void Function(double oldHz, double newHz)? onMarkChanged;
  final ValueChanged<double>? onRemoveFixedMark;
  final VoidCallback? onOpenSettings;

  /// 只读测频差游标 A/B（Hz），透传到画布叠加；为空则不画。
  final double? cursorAHz;
  final double? cursorBHz;

  const _DisplayArea({
    required this.controller,
    required this.rtlHost,
    required this.rtlPort,
    required this.persistence,
    required this.persistenceClearTick,
    required this.fixedMarksHz,
    required this.onMarkChanged,
    required this.onRemoveFixedMark,
    required this.onOpenSettings,
    this.cursorAHz,
    this.cursorBHz,
  });

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SpectrumStrings t = l10n == null
        ? SpectrumStrings.zh
        : SpectrumStrings.of(l10n);
    switch (controller.status) {
      case ConnectionStatus.disconnected:
      case ConnectionStatus.error:
        final hasHost = rtlHost.trim().isNotEmpty;
        return EmptyState(
          icon: Icons.waterfall_chart_outlined,
          title: controller.status == ConnectionStatus.error
              ? t.connectError
              : t.notConnectedTitle,
          message: controller.status == ConnectionStatus.error
              ? '${controller.errorMessage ?? t.unknownError}\n${t.noRealtimeIq}'
              : t.noRealtimeIq,
          // 有主机时始终给可点的「连接 / 重试连接」；没主机才引导去设置。
          actionLabel: hasHost
              ? (controller.status == ConnectionStatus.error
                    ? t.retryConnect
                    : (l10n?.emptyConnect ?? '连接'))
              : t.setRtlTcpAddress,
          onAction: hasHost
              ? () => unawaited(controller.connect(rtlHost.trim(), rtlPort))
              : onOpenSettings,
        );
      case ConnectionStatus.connecting:
      case ConnectionStatus.reconnecting:
        final bool isReconnect =
            controller.status == ConnectionStatus.reconnecting;
        final String? localizedDetail =
            localizedReconnectDetail(l10n, controller);
        final String? detail =
            localizedDetail ?? controller.errorMessage?.trim();
        final bool initialFailure =
            isReconnect &&
            (localizedDetail != null
                ? controller is ReconnectStatusSource &&
                      (controller as ReconnectStatusSource).reconnectCause ==
                          ReconnectCause.connectFailed
                : (detail?.startsWith('连接失败') ?? false));
        final bool canRetryNow = controller is ReconnectRetrySource;
        return Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(AppTokens.spacingL),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                const CircularProgressIndicator(),
                const SizedBox(height: AppTokens.spacingM),
                Text(
                  isReconnect
                      ? (initialFailure ? t.connectError : t.reconnecting)
                      : t.connecting,
                  style: AppTokens.auxiliary,
                  textAlign: TextAlign.center,
                ),
                // 重连原因与尝试次数不能藏着：用户要知道是网络断了还是地址不对。
                if (detail != null && detail.isNotEmpty) ...[
                  const SizedBox(height: AppTokens.spacingS),
                  Text(
                    detail,
                    style: AppTokens.auxiliary,
                    textAlign: TextAlign.center,
                    maxLines: 4,
                    overflow: TextOverflow.ellipsis,
                  ),
                ],
                if (isReconnect) ...[
                  const SizedBox(height: AppTokens.spacingM),
                  Wrap(
                    spacing: AppTokens.spacingM,
                    alignment: WrapAlignment.center,
                    children: [
                      if (canRetryNow)
                        OutlinedButton(
                          onPressed: () => unawaited(
                            (controller as ReconnectRetrySource)
                                .retryReconnectNow(),
                          ),
                          child: Text(t.retryConnect),
                        ),
                      TextButton(
                        onPressed: () => unawaited(controller.disconnect()),
                        child: Text(t.disconnect),
                      ),
                    ],
                  ),
                ],
              ],
            ),
          ),
        );
      case ConnectionStatus.connected:
        return _ConnectedBody(
          controller: controller,
          persistence: persistence,
          persistenceClearTick: persistenceClearTick,
          fixedMarksHz: fixedMarksHz,
          onMarkChanged: onMarkChanged,
          onRemoveFixedMark: onRemoveFixedMark,
          cursorAHz: cursorAHz,
          cursorBHz: cursorBHz,
        );
    }
  }
}

/// 已连接：持有最新一帧，同时喂给状态栏（RSSI）与频谱显示。
class _ConnectedBody extends StatefulWidget {
  final RadioApi controller;
  final SpectrumPersistence persistence;
  final int persistenceClearTick;
  final List<double> fixedMarksHz;
  final void Function(double oldHz, double newHz)? onMarkChanged;
  final ValueChanged<double>? onRemoveFixedMark;
  final double? cursorAHz;
  final double? cursorBHz;
  const _ConnectedBody({
    required this.controller,
    required this.persistence,
    required this.persistenceClearTick,
    required this.fixedMarksHz,
    required this.onMarkChanged,
    required this.onRemoveFixedMark,
    this.cursorAHz,
    this.cursorBHz,
  });

  @override
  State<_ConnectedBody> createState() => _ConnectedBodyState();
}

class _ConnectedBodyState extends State<_ConnectedBody> {
  StreamSubscription<SpectrumFrame>? _sub;
  SpectrumFrame? _frame;

  @override
  void initState() {
    super.initState();
    _sub = widget.controller.spectrumStream.listen((f) {
      if (mounted) setState(() => _frame = f);
    });
  }

  @override
  void dispose() {
    _sub?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final lvl = _frame == null ? null : spectrumLevelFromFrame(_frame!);
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SpectrumStrings t = l10n == null
        ? SpectrumStrings.zh
        : SpectrumStrings.of(l10n);
    return Column(
      children: [
        _StatusBar(controller: widget.controller, frame: _frame),
        SMeter(
          signalDbfs: lvl?.signalDbfs,
          noiseFloorDbfs: lvl?.noiseFloorDbfs,
        ),
        Expanded(
          child: _frame == null
              ? Center(
                  child: Padding(
                    padding: const EdgeInsets.all(AppTokens.spacingL),
                    child: Text(
                      AppLocalizations.of(context)?.spectrumWaitingFrames ??
                          '已连接，正在等待第一帧频谱数据…若长时间无数据，请检查 rtl_tcp 是否在推流或点断开后重连。',
                      textAlign: TextAlign.center,
                      style: AppTokens.auxiliary,
                    ),
                  ),
                )
              : SpectrumDisplay(
                  frame: _frame,
                  channelBandwidthHz: bandwidthForMode(
                    widget.controller.mode,
                  ).toDouble(),
                  onTapFrequency: (hz) => unawaited(
                    _setFrequencyOrReport(context, widget.controller, hz.round()),
                  ),
                  persistence: widget.persistence,
                  persistenceClearTick: widget.persistenceClearTick,
                  fixedMarksHz: widget.fixedMarksHz,
                  onMarkChanged: widget.onMarkChanged,
                  onDeleteMark: widget.onRemoveFixedMark,
                  cursorAHz: widget.cursorAHz,
                  cursorBHz: widget.cursorBHz,
                  semanticLabel: t.plotSemanticsLabel,
                  semanticHint: t.plotSemanticsHint,
                ),
        ),
      ],
    );
  }
}

/// 紧凑仪器状态栏：频率(mono) / 模式 / RSSI / 静噪 / 采样率 / 增益。
/// 信息诚实：无帧时 RSSI 显示 --；静噪未实现显示 —。
class _StatusBar extends StatelessWidget {
  final RadioApi controller;
  final SpectrumFrame? frame;
  const _StatusBar({required this.controller, required this.frame});

  /// RSSI = 最新帧峰值 dBFS（真实测量）。
  double? get _rssiDb {
    final f = frame;
    if (f == null) return null;
    var m = AppTokens.dbLowerDefault;
    for (final v in f.db) {
      if (v > m) m = v;
    }
    return m;
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SpectrumStrings t = l10n == null
        ? SpectrumStrings.zh
        : SpectrumStrings.of(l10n);
    final rssi = _rssiDb;
    return Container(
      width: double.infinity,
      color: AppTokens.bgBar,
      padding: const EdgeInsets.symmetric(
        horizontal: AppTokens.spacingM,
        vertical: AppTokens.spacingS,
      ),
      child: Wrap(
        spacing: AppTokens.spacingM,
        runSpacing: AppTokens.spacingS,
        crossAxisAlignment: WrapCrossAlignment.center,
        children: [
          _StatusChip(
            withSource(
              '${(controller.freqHz / 1e6).toStringAsFixed(6)} MHz',
              readoutSetpoint(l10n),
            ),
            primary: true,
          ),
          _StatusChip(controller.mode.label),
          _StatusChip(
            rssi == null
                ? 'RSSI —'
                : withSource(
                    'RSSI ${rssi.toStringAsFixed(1)} dBFS',
                    readoutMeasuredPeak(l10n),
                  ),
          ),
          // 静噪：基于解调音频真实 RMS 电平的门控开合，克制小字。
          _StatusChip(
            controller.squelchEnabled
                ? (controller.squelchOpen ? t.squelchOpen : t.squelchClosed)
                : t.squelchOff,
          ),
          _StatusChip(
            withSource(
              '${(controller.sampleRateHz / 1e6).toStringAsFixed(3)} MS/s',
              readoutDeviceReport(l10n),
            ),
          ),
          _StatusChip(
            controller.autoGain
                ? t.autoGain
                : withSource(
                    t.gainValue(controller.gainDb.toStringAsFixed(1)),
                    readoutDeviceReport(l10n),
                  ),
          ),
        ],
      ),
    );
  }
}

class _StatusChip extends StatelessWidget {
  final String text;
  final bool primary;
  const _StatusChip(this.text, {this.primary = false});

  @override
  Widget build(BuildContext context) {
    return Text(
      text,
      style: AppTokens.mono.copyWith(
        color: primary ? AppTokens.textPrimary : AppTokens.textSecondary,
        // 主读数（频率）用 medium 500，其余安静小字；不通篇 600。
        fontWeight: primary ? AppTokens.weightMedium : AppTokens.weightRegular,
      ),
    );
  }
}

/// 头部控制区。
class _ControlPanel extends StatelessWidget {
  final RadioApi controller;
  final String rtlHost;
  final int rtlPort;
  final List<Bookmark> bookmarks;
  final void Function(
    String name,
    int frequencyHz,
    String mode,
    int bandwidthHz,
  )?
  onAddBookmark;
  final ValueChanged<int>? onRemoveBookmark;
  final SpectrumPersistence persistence;
  final ValueChanged<SpectrumPersistence> onPersistenceChanged;
  final VoidCallback onClearPersistence;
  final List<double> fixedMarksHz;
  final VoidCallback? onAddFixedMark;
  final ValueChanged<double>? onRemoveFixedMark;

  // 只读测频差游标 A/B：放置（落在当前视窗中心）/ 清除。未连接时禁用。
  final double? cursorAHz;
  final double? cursorBHz;
  final VoidCallback? onPlaceCursorA;
  final VoidCallback? onPlaceCursorB;
  final VoidCallback? onClearCursors;

  /// 桌面 ControlHub HTTP 主机（空串 = 不启用远程解码查看）。
  final String controlHubHost;
  final int controlHubPort;
  final VoidCallback? onOpenSettings;

  /// 竖屏（窄屏）时把「连接/断开」主操作提到面板顶部。
  ///
  /// 竖屏里控制面板只分到一半屏高，主操作原本压在整列滑杆最底部；
  /// 未连接时用户要先滚过一屏禁用控件才能点到「连接」。宽屏保持原位置。
  final bool primaryActionFirst;

  const _ControlPanel({
    required this.controller,
    required this.rtlHost,
    required this.rtlPort,
    required this.bookmarks,
    required this.onAddBookmark,
    required this.onRemoveBookmark,
    required this.persistence,
    required this.onPersistenceChanged,
    required this.onClearPersistence,
    required this.fixedMarksHz,
    required this.onAddFixedMark,
    required this.onRemoveFixedMark,
    this.cursorAHz,
    this.cursorBHz,
    this.onPlaceCursorA,
    this.onPlaceCursorB,
    this.onClearCursors,
    this.controlHubHost = '',
    this.controlHubPort = 8080,
    this.onOpenSettings,
    this.primaryActionFirst = false,
  });

  bool get _hasHost => rtlHost.trim().isNotEmpty;

  /// 录音开关动作（图标与文字标签共用同一入口）：录制中始终可停；否则仅已连接
  /// 可开始。未连接且未在录制时返回 null（禁用态）。
  Future<void> Function()? _recordAction(
    BuildContext context,
    bool connected,
    SpectrumStrings t,
  ) {
    if (!connected && !controller.recording) return null;
    return () async {
      try {
        if (controller.recording) {
          await controller.stopRecording();
        } else {
          await controller.startRecording();
        }
        unawaited(AppHaptics.recordToggle());
      } catch (e) {
        if (!context.mounted) return;
        debugPrint('SpectrumPage: recording action failed: $e');
        AppToast.show(
          context,
          t.recordingFailed(shortSpectrumError(e)),
          error: true,
        );
      }
    };
  }

  /// 「连接/断开」主操作：未配置 host 时退化为去设置页。
  Widget _primaryAction(BuildContext context, bool connected) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SpectrumStrings t = l10n == null
        ? SpectrumStrings.zh
        : SpectrumStrings.of(l10n);
    return FilledButton.icon(
      style: FilledButton.styleFrom(
        // 主操作胶囊化，与 Chip/步进按钮同圆角层级。
        shape: const StadiumBorder(),
        padding: const EdgeInsets.symmetric(
          horizontal: AppTokens.spacingL,
          vertical: AppTokens.spacingM,
        ),
      ),
      onPressed: _hasHost
          ? () => _connectOrDisconnect(context)
          : onOpenSettings,
      icon: Icon(connected ? Icons.link_off : Icons.rss_feed),
      label: Text(
        !_hasHost
            ? t.setRtlTcpAddress
            : connected
            ? t.disconnect
            : t.connectTo(rtlHost.trim(), '$rtlPort'),
      ),
    );
  }

  Future<void> _connectOrDisconnect(BuildContext context) async {
    if (controller.status == ConnectionStatus.connected ||
        controller.status == ConnectionStatus.connecting) {
      await controller.disconnect();
    } else {
      await controller.connect(rtlHost.trim(), rtlPort);
      if (controller.status == ConnectionStatus.connected) {
        unawaited(AppHaptics.success());
      }
    }
  }

  Future<void> _promptFrequency(BuildContext context) async {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SpectrumStrings t = l10n == null
        ? SpectrumStrings.zh
        : SpectrumStrings.of(l10n);
    final ctrl = TextEditingController(
      text: (controller.freqHz / 1e6).toStringAsFixed(4),
    );
    String? error;
    final result = await showDialog<String>(
      context: context,
      builder: (outerCtx) => StatefulBuilder(
        builder: (ctx, setDialog) => AlertDialog(
          backgroundColor: AppTokens.bgBar,
          title: Text(t.frequencyDialogTitle, style: AppTokens.sectionTitle),
          content: TextField(
            controller: ctrl,
            keyboardType: const TextInputType.numberWithOptions(decimal: true),
            style: AppTokens.mono,
            decoration: InputDecoration(errorText: error),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(ctx),
              child: Text(t.cancel),
            ),
            TextButton(
              onPressed: () {
                final double? mhz = double.tryParse(ctrl.text.trim());
                if (mhz == null || !mhz.isFinite || mhz <= 0) {
                  setDialog(() => error = t.frequencyInvalid);
                  return;
                }
                Navigator.pop(ctx, ctrl.text);
              },
              child: Text(t.confirm),
            ),
          ],
        ),
      ),
    );
    if (result == null || !context.mounted) return;
    final mhz = double.tryParse(result.trim());
    if (mhz != null) {
      await _setFrequencyOrReport(context, controller, (mhz * 1e6).round());
    }
  }

  /// 范围扫描对话框：默认以当前频率为中心 ±0.5 MHz，步进 25 kHz。
  /// 命中门限取当前静噪门限（真实电平阈值），走真实调谐+真实量测。
  /// 方向（上行/下行）与命中停留时长在弹窗内配置，均取自 AppTokens 具名常量。
  Future<void> _promptScan(BuildContext context) async {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SpectrumStrings t = l10n == null
        ? SpectrumStrings.zh
        : SpectrumStrings.of(l10n);
    final center = controller.freqHz / 1e6;
    final startCtrl = TextEditingController(
      text: (center - 0.5).clamp(24.0, 1700.0).toStringAsFixed(4),
    );
    final endCtrl = TextEditingController(
      text: (center + 0.5).clamp(24.0, 1700.0).toStringAsFixed(4),
    );
    // 弹窗内本地选择：方向默认上行（对齐桌面 ScanDirection::Up）；
    // 命中停留默认 AppTokens.scanHitHoldMsDefault（对齐桌面 FixedMs holdMs=2000）。
    ScanDirection dir = ScanDirection.up;
    int holdMs = AppTokens.scanHitHoldMsDefault;
    String? error;
    final result = await showDialog<bool>(
      context: context,
      builder: (outerCtx) => StatefulBuilder(
        builder: (ctx, setDialog) => AlertDialog(
          backgroundColor: AppTokens.bgBar,
          title: Text(t.scanTitle, style: AppTokens.sectionTitle),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              TextField(
                controller: startCtrl,
                decoration: InputDecoration(labelText: t.scanStartLabel),
                keyboardType: const TextInputType.numberWithOptions(
                  decimal: true,
                ),
                style: AppTokens.mono,
              ),
              TextField(
                controller: endCtrl,
                decoration: InputDecoration(labelText: t.scanEndLabel),
                keyboardType: const TextInputType.numberWithOptions(
                  decimal: true,
                ),
                style: AppTokens.mono,
              ),
              const SizedBox(height: AppTokens.spacingS),
              // 扫描方向：上行（start→end 递增）/ 下行（end→start 递减）。
              Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(t.scanDirection, style: AppTokens.auxiliary),
                  const SizedBox(height: AppTokens.spacingS),
                  SegmentedButton<ScanDirection>(
                    style: ButtonStyle(
                      backgroundColor: WidgetStateProperty.resolveWith(
                        (s) => s.contains(WidgetState.selected)
                            ? AppTokens.selectedFill
                            : Colors.transparent,
                      ),
                      foregroundColor: WidgetStateProperty.all(
                        AppTokens.textPrimary,
                      ),
                      side: WidgetStateProperty.all(
                        const BorderSide(color: AppTokens.divider),
                      ),
                    ),
                    segments: [
                      for (final d in ScanDirection.values)
                        ButtonSegment(
                          value: d,
                          label: Text(
                            d == ScanDirection.up ? t.scanUp : t.scanDown,
                          ),
                        ),
                    ],
                    selected: {dir},
                    onSelectionChanged: (s) => setDialog(() => dir = s.first),
                  ),
                ],
              ),
              const SizedBox(height: AppTokens.spacingS),
              // 命中停留：命中频点额外驻留时长（0=立即继续）。选项来自 AppTokens。
              Row(
                children: [
                  Text(t.scanHitHold, style: AppTokens.auxiliary),
                  const SizedBox(width: AppTokens.spacingM),
                  Expanded(
                    child: DropdownButton<int>(
                      value: AppTokens.scanHitHoldMsOptions.contains(holdMs)
                          ? holdMs
                          : AppTokens.scanHitHoldMsDefault,
                      isExpanded: true,
                      dropdownColor: AppTokens.bgBar,
                      style: AppTokens.mono,
                      items: [
                        for (final ms in AppTokens.scanHitHoldMsOptions)
                          DropdownMenuItem(
                            value: ms,
                            child: Text(
                              ms == 0 ? t.scanContinueNow : '${ms ~/ 1000} s',
                            ),
                          ),
                      ],
                      onChanged: (v) => setDialog(
                        () => holdMs = v ?? AppTokens.scanHitHoldMsDefault,
                      ),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: AppTokens.spacingS),
              Text(
                t.scanSummary(controller.squelchThresholdDb.toStringAsFixed(0)),
                style: AppTokens.auxiliary,
              ),
              if (error != null) ...[
                const SizedBox(height: AppTokens.spacingS),
                Text(
                  error!,
                  style: AppTokens.auxiliary.copyWith(color: AppTokens.danger),
                ),
              ],
            ],
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(ctx, false),
              child: Text(t.cancel),
            ),
            TextButton(
              onPressed: () {
                final double? start = double.tryParse(startCtrl.text.trim());
                final double? end = double.tryParse(endCtrl.text.trim());
                if (start == null ||
                    !start.isFinite ||
                    end == null ||
                    !end.isFinite) {
                  setDialog(() => error = t.scanInvalidNumbers);
                  return;
                }
                if (end <= start) {
                  setDialog(() => error = t.scanEndAfterStart);
                  return;
                }
                if (start <= 0) {
                  setDialog(() => error = t.scanFreqPositive);
                  return;
                }
                Navigator.pop(ctx, true);
              },
              child: Text(t.start),
            ),
          ],
        ),
      ),
    );
    if (result != true) return;
    final start = double.tryParse(startCtrl.text.trim());
    final end = double.tryParse(endCtrl.text.trim());
    if (start == null || end == null || end <= start) return;
    unawaited(
      controller.startScan(
        startHz: (start * 1e6).round(),
        endHz: (end * 1e6).round(),
        stepHz: 25000,
        thresholdDbfs: controller.squelchThresholdDb,
        dwellMs: AppTokens.scanDwellMsDefault,
        direction: dir,
        hitHoldMs: holdMs,
      ),
    );
  }

  /// 收藏当前频点：弹窗让用户命名（默认用频率占位，可改；不留空则存无名书签）。
  /// 自动带入真实当前频率 / 模式 / 带宽。绝不预存假台名。
  Future<void> _promptAddBookmark(BuildContext context) async {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SpectrumStrings t = l10n == null
        ? SpectrumStrings.zh
        : SpectrumStrings.of(l10n);
    final preset = (controller.freqHz / 1e6).toStringAsFixed(4);
    final nameCtrl = TextEditingController(text: preset);
    final result = await showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: AppTokens.bgBar,
        title: Text(t.bookmarkTitle, style: AppTokens.sectionTitle),
        content: TextField(
          controller: nameCtrl,
          style: AppTokens.body,
          decoration: InputDecoration(hintText: t.bookmarkNameHint),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: Text(t.cancel),
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx, nameCtrl.text),
            child: Text(t.bookmarkSave),
          ),
        ],
      ),
    );
    if (result == null) return;
    onAddBookmark?.call(
      result.trim() == preset ? '' : result.trim(),
      controller.freqHz,
      controller.mode.name,
      bandwidthForMode(controller.mode),
    );
  }

  @override
  Widget build(BuildContext context) {
    final AppLocalizations? l10n = AppLocalizations.of(context);
    final SpectrumStrings t = l10n == null
        ? SpectrumStrings.zh
        : SpectrumStrings.of(l10n);
    final connected = controller.status == ConnectionStatus.connected;
    final recordAction = _recordAction(context, connected, t);
    return SingleChildScrollView(
      child: Container(
        // 卡片内 padding 16（内容不贴边），外边距 8（屏边节奏）。
        margin: const EdgeInsets.all(AppTokens.spacingM),
        padding: const EdgeInsets.all(AppTokens.spacingL),
        decoration: AppTokens.cardDecoration(),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            // 竖屏：主操作置顶（面板高度只有半屏，先给连接/断开）；无 host 时下方空态已给入口。
            if (primaryActionFirst && _hasHost) ...[
              _primaryAction(context, connected),
              const SizedBox(height: AppTokens.spacingL),
            ],
            // ---- 组 A：调谐（hero 读数 + 模式 + 步进）----
            Center(
              // Hero 频率读数：触控热区补足到 ≥ touchMin(44)，文字在热区内
              // 居中；opaque 让整块 44 高都可点，不只有文字自身包围盒。
              // Semantics 让读屏把整块读成「输入频率」按钮，而非孤立数字。
              child: Semantics(
                button: true,
                label: t.frequencyDialogTitle,
                child: GestureDetector(
                  behavior: HitTestBehavior.opaque,
                  onTap: () => _promptFrequency(context),
                  child: ConstrainedBox(
                    constraints: const BoxConstraints(
                      minHeight: AppTokens.touchMin,
                    ),
                    child: Center(
                      widthFactor: 1.0,
                      child: Text(
                        '${(controller.freqHz / 1e6).toStringAsFixed(6)} MHz',
                        style: AppTokens.freqReadout,
                      ),
                    ),
                  ),
                ),
              ),
            ),
            const SizedBox(height: AppTokens.spacingM),
            // NFM/WFM 分段：选中块用低饱和蓝灰底（selectedFill），不用亮 accent 铺满。
            SegmentedButton<DemodMode>(
              style: ButtonStyle(
                backgroundColor: WidgetStateProperty.resolveWith(
                  (states) => states.contains(WidgetState.selected)
                      ? AppTokens.selectedFill
                      : Colors.transparent,
                ),
                foregroundColor: WidgetStateProperty.all(AppTokens.textPrimary),
                side: WidgetStateProperty.all(
                  const BorderSide(color: AppTokens.divider),
                ),
              ),
              segments: const [
                ButtonSegment(value: DemodMode.nfm, label: Text('NFM')),
                ButtonSegment(value: DemodMode.wfm, label: Text('WFM')),
              ],
              selected: {controller.mode},
              onSelectionChanged: (s) => controller.setMode(s.first),
            ),
            const SizedBox(height: AppTokens.spacingM),
            // 频率步进。
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceEvenly,
              children: [
                for (final b in [
                  ('-1M', controller.freqHz - 1000000),
                  ('-100k', controller.freqHz - 100000),
                  ('+100k', controller.freqHz + 100000),
                  ('+1M', controller.freqHz + 1000000),
                ])
                  Flexible(
                    child: _StepButton(
                      label: b.$1,
                      onTap: () => unawaited(
                        _setFrequencyOrReport(context, controller, b.$2),
                      ),
                    ),
                  ),
              ],
            ),
            // ---- 组间分段：接收链（采样率/AGC/增益/音量）----
            const SizedBox(height: AppTokens.spacingL),
            // 采样率下拉。
            Row(
              children: [
                Text(t.sampleRateLabel, style: AppTokens.auxiliary),
                const SizedBox(width: AppTokens.spacingM),
                Expanded(
                  child: Builder(
                    builder: (context) {
                      // 档位由后端能力决定：后端没报告（null/空）就只显示「未知」并禁用，
                      // 绝不用 AppTokens.sampleRatesHz 之类的本地常量兜底。
                      final options = controller.sampleRateOptionsHz;
                      if (options == null || options.isEmpty) {
                        return DropdownButton<double>(
                          items: <DropdownMenuItem<double>>[],
                          hint: Text(t.sampleRateUnknownUnsupported),
                          isExpanded: true,
                          onChanged: null,
                        );
                      }
                      final value = options.contains(controller.sampleRateHz)
                          ? controller.sampleRateHz
                          : null;
                      return DropdownButton<double>(
                        value: value,
                        hint: Text(t.sampleRateUnknownOutOfRange),
                        isExpanded: true,
                        dropdownColor: AppTokens.bgBar,
                        style: AppTokens.mono,
                        items: options
                            .map(
                              (r) => DropdownMenuItem(
                                value: r,
                                child: Text(
                                  '${(r / 1e6).toStringAsFixed(3)} MS/s',
                                ),
                              ),
                            )
                            .toList(),
                        onChanged: (v) =>
                            v == null ? null : controller.setSampleRateHz(v),
                      );
                    },
                  ),
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingM),
            // 自动增益开关：未连接时禁用（后端不可达，诚实置灰；连接成功后回读真实
            // autoGain，并经 setGainMode(0x03)+setAgcMode(0x08) 真实下发）。
            Row(
              children: [
                Text(t.autoGain, style: AppTokens.auxiliary),
                const Spacer(),
                Switch(
                  value: controller.autoGain,
                  onChanged: connected
                      ? (v) => controller.setAutoGain(v)
                      : null,
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingM),
            // 增益滑杆。
            Row(
              children: [
                Text(t.gain, style: AppTokens.auxiliary),
                Expanded(
                  child: Slider(
                    min: AppTokens.gainMinDb,
                    max: AppTokens.gainMaxDb,
                    value: controller.gainDb.clamp(
                      AppTokens.gainMinDb,
                      AppTokens.gainMaxDb,
                    ),
                    onChanged: (!connected || controller.autoGain)
                        ? null
                        : (v) => controller.setGainDb(v),
                  ),
                ),
                Text(
                  '${controller.gainDb.toStringAsFixed(1)} dB',
                  style: AppTokens.mono,
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingM),
            // 音频快捷控制：静音 toggle + 紧凑音量滑块（未连接时置灰）。
            Row(
              children: [
                IconButton(
                  tooltip: controller.muted ? t.unmute : t.mute,
                  icon: Icon(
                    controller.muted ? Icons.volume_off : Icons.volume_up,
                  ),
                  onPressed: connected
                      ? () => controller.setMuted(!controller.muted)
                      : null,
                ),
                Expanded(
                  child: Slider(
                    min: 0,
                    max: 1,
                    value: controller.volume.clamp(0.0, 1.0),
                    onChanged: connected
                        ? (v) => controller.setVolume(v)
                        : null,
                  ),
                ),
                Text(
                  '${(controller.volume.clamp(0.0, 1.0) * 100).round()}',
                  style: AppTokens.mono,
                ),
              ],
            ),
            // ---- 组间分段：静噪门控 ----
            const SizedBox(height: AppTokens.spacingL),
            // 静噪门控：开关 + 真实电平门限滑杆（走 AppTokens 区间）。
            // 门限越高（越接近 0）越严；未连接时置灰。
            Row(
              children: [
                Text(t.squelch, style: AppTokens.auxiliary),
                const Spacer(),
                Switch(
                  value: controller.squelchEnabled,
                  onChanged: connected ? controller.setSquelchEnabled : null,
                ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingM),
            // 窄栏/长语言（en Threshold / ja しきい値）下不挤爆：标签可省略，
            // 滑杆独占下一行全宽。
            Row(
              children: [
                Expanded(
                  child: Text(
                    t.threshold,
                    style: AppTokens.auxiliary,
                    overflow: TextOverflow.ellipsis,
                  ),
                ),
                // 自动门限：门限 = 实测同域噪声底 + 裕量，自动跟随。开启时滑杆
                // 只读（手动拖滑杆会经 controller 退出自动）。对齐桌面「自动门限」。
                FilterChip(
                  label: Text(t.auto, style: AppTokens.auxiliary),
                  selected: controller.squelchAuto,
                  visualDensity: VisualDensity.compact,
                  onSelected: (connected && controller.squelchEnabled)
                      ? (v) => controller.setSquelchAuto(v)
                      : null,
                ),
                const SizedBox(width: AppTokens.spacingS),
                Text(
                  '${controller.squelchThresholdDb.toStringAsFixed(0)} dBFS',
                  style: AppTokens.mono,
                ),
              ],
            ),
            Slider(
              min: AppTokens.squelchThresholdMinDb,
              max: AppTokens.squelchThresholdMaxDb,
              value: controller.squelchThresholdDb.clamp(
                AppTokens.squelchThresholdMinDb,
                AppTokens.squelchThresholdMaxDb,
              ),
              onChanged:
                  (connected &&
                      controller.squelchEnabled &&
                      !controller.squelchAuto)
                  ? controller.setSquelchThresholdDb
                  : null,
            ),
            // ---- 组间分段：余晖（历史帧渐隐叠加）----
            const SizedBox(height: AppTokens.spacingL),
            Row(
              children: [
                Text(t.persistence, style: AppTokens.auxiliary),
                const Spacer(),
                if (persistence.isOn)
                  TextButton.icon(
                    onPressed: onClearPersistence,
                    icon: const Icon(
                      Icons.layers_clear,
                      size: AppTokens.iconSizeInline,
                    ),
                    label: Text(t.clear, style: AppTokens.auxiliary),
                  ),
              ],
            ),
            const SizedBox(height: AppTokens.spacingS),
            SegmentedButton<SpectrumPersistence>(
              style: ButtonStyle(
                backgroundColor: WidgetStateProperty.resolveWith(
                  (states) => states.contains(WidgetState.selected)
                      ? AppTokens.selectedFill
                      : Colors.transparent,
                ),
                foregroundColor: WidgetStateProperty.all(AppTokens.textPrimary),
                side: WidgetStateProperty.all(
                  const BorderSide(color: AppTokens.divider),
                ),
              ),
              segments: [
                ButtonSegment(
                  value: SpectrumPersistence.off,
                  label: Text(t.persistenceOff),
                ),
                ButtonSegment(
                  value: SpectrumPersistence.low,
                  label: Text(t.persistenceLow),
                ),
                ButtonSegment(
                  value: SpectrumPersistence.high,
                  label: Text(t.persistenceHigh),
                ),
              ],
              selected: {persistence},
              onSelectionChanged: (s) => onPersistenceChanged(s.first),
            ),
            // ---- 组间分段：主操作（宽屏留在底部；竖屏已提前到面板顶部）----
            if (!primaryActionFirst && _hasHost) ...[
              const SizedBox(height: AppTokens.spacingL),
              // 连接 / 断开。
              _primaryAction(context, connected),
            ],
            // ---- 录音开关：真实落盘 16-bit WAV + sidecar。仅在已连接（有真实解调
            // 音频）时可开始；未连接/重连中诚实禁用并说明原因；录制中亮红点、可停。
            const SizedBox(height: AppTokens.spacingM),
            // 整行可点：图标与文字「录制/录制中…」都是同一入口（真机实测只点文字无响应）。
            InkWell(
              borderRadius: BorderRadius.circular(AppTokens.radiusCard),
              onTap: recordAction,
              child: Row(
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  IconButton(
                    tooltip: controller.recording
                        ? t.recordingStopTooltip
                        : (connected
                              ? t.recordingStartTooltip
                              : t.recordingNotConnectedTooltip),
                    color: controller.recording
                        ? AppTokens.danger
                        : AppTokens.textAt(AppTokens.textAlphaFaint),
                    icon: Icon(
                      controller.recording
                          ? Icons.fiber_manual_record
                          : Icons.fiber_manual_record_outlined,
                    ),
                    onPressed: recordAction,
                  ),
                  // 文字标签同样可点：热区补足到 ≥ touchMin(44)；对称水平
                  // padding 让文字视觉位置与原先居中排版一致。
                  GestureDetector(
                    behavior: HitTestBehavior.opaque,
                    onTap: recordAction,
                    child: ConstrainedBox(
                      constraints: const BoxConstraints(
                        minHeight: AppTokens.touchMin,
                      ),
                      child: Padding(
                        padding: const EdgeInsets.symmetric(
                          horizontal: AppTokens.spacingM,
                        ),
                        child: Center(
                          widthFactor: 1.0,
                          child: Text(
                            controller.recording
                                ? t.recordingActive
                                : t.record,
                            style: AppTokens.auxiliary,
                          ),
                        ),
                      ),
                    ),
                  ),
                ],
              ),
            ),
            // ---- 范围扫描：真实调谐+真实电平量测，命中写活动日志。未连接诚实禁用。
            const SizedBox(height: AppTokens.spacingM),
            if (controller.scanning) ...[
              LinearProgressIndicator(
                value: controller.scanProgress <= 0
                    ? null
                    : controller.scanProgress,
                color: AppTokens.accent,
                backgroundColor: AppTokens.card2,
              ),
              const SizedBox(height: AppTokens.spacingS),
              Row(
                children: [
                  Flexible(
                    child: Text(
                      '${controller.scanPaused ? t.scanPaused : t.scanning} '
                      '${controller.scanHz != null ? '${(controller.scanHz! / 1e6).toStringAsFixed(3)} MHz' : '—'} · '
                      '${(controller.scanProgress * 100).round()}%',
                      style: AppTokens.mono,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                    ),
                  ),
                  const Spacer(),
                  // 暂停/恢复：冻结当前频点调谐与驻留计时（对齐桌面 scanPauseBtn_）。
                  TextButton.icon(
                    onPressed: controller.scanPaused
                        ? () => controller.resumeScan()
                        : () => controller.pauseScan(),
                    icon: Icon(
                      controller.scanPaused ? Icons.play_arrow : Icons.pause,
                      size: AppTokens.iconSizeInlineLg,
                    ),
                    label: Text(controller.scanPaused ? t.resume : t.pause),
                  ),
                  TextButton.icon(
                    onPressed: () => controller.stopScan(),
                    icon: const Icon(
                      Icons.stop_circle_outlined,
                      size: AppTokens.iconSizeInlineLg,
                    ),
                    label: Text(t.stop),
                  ),
                ],
              ),
            ] else
              // 整行可点：图标与文字「范围扫描」都是同一入口（真机实测只点文字无响应）。
              InkWell(
                borderRadius: BorderRadius.circular(AppTokens.radiusCard),
                onTap: connected ? () => _promptScan(context) : null,
                child: Row(
                  mainAxisAlignment: MainAxisAlignment.center,
                  children: [
                    IconButton(
                      tooltip: connected
                          ? t.scanNearbyTooltip
                          : t.scanNeedsDevice,
                      icon: const Icon(Icons.tune),
                      onPressed: connected ? () => _promptScan(context) : null,
                      color: connected
                          ? AppTokens.accent
                          : AppTokens.textAt(AppTokens.textAlphaFaint),
                    ),
                    Flexible(
                      child: Text(
                        connected ? t.scanTitle : t.scanNeedsConnection,
                        style: AppTokens.auxiliary,
                        textAlign: TextAlign.center,
                      ),
                    ),
                  ],
                ),
              ),
            // 收藏当前频点（命名弹窗）+ 已收藏列表：点击真实跳频并应用模式/带宽。
            // 书签默认空，不内置台名/位置。
            if (onAddBookmark != null) ...[
              const SizedBox(height: AppTokens.spacingL),
              InkWell(
                borderRadius: BorderRadius.circular(AppTokens.radiusCard),
                onTap: () => _promptAddBookmark(context),
                child: Row(
                  children: [
                    IconButton(
                      tooltip: t.bookmarkTitle,
                      icon: const Icon(Icons.bookmark_add_outlined),
                      onPressed: () => _promptAddBookmark(context),
                    ),
                    const SizedBox(width: AppTokens.spacingS),
                    Expanded(
                      child: Text(
                        bookmarks.any((b) => b.frequencyHz == controller.freqHz)
                            ? t.bookmarkedCurrent
                            : t.bookmarkCurrent,
                        style: AppTokens.auxiliary,
                      ),
                    ),
                  ],
                ),
              ),
              if (bookmarks.isNotEmpty)
                Wrap(
                  spacing: AppTokens.spacingS,
                  runSpacing: AppTokens.spacingS,
                  children: [
                    for (final bm in bookmarks)
                      InputChip(
                        label: Text(bm.displayLabel, style: AppTokens.mono),
                        // 跳频 + 模式可用时一并应用（移动端带宽随模式派生）。
                        onPressed: connected
                            ? () {
                                unawaited(
                                  _setFrequencyOrReport(
                                    context,
                                    controller,
                                    bm.frequencyHz,
                                  ),
                                );
                                final m = bm.modeEnum;
                                if (m != null) controller.setMode(m);
                              }
                            : null,
                        onDeleted: onRemoveBookmark == null
                            ? null
                            : () => onRemoveBookmark!(bm.frequencyHz),
                      ),
                  ],
                ),
            ],
            // 固定频率标记：钉住当前频点为琥珀虚线参考线（持久化，默认空）。
            // 与书签（跳频）区分：标记只在画布画竖线，不改频率。
            if (onAddFixedMark != null) ...[
              const SizedBox(height: AppTokens.spacingL),
              InkWell(
                borderRadius: BorderRadius.circular(AppTokens.radiusCard),
                onTap: onAddFixedMark,
                child: Row(
                  children: [
                    IconButton(
                      tooltip: t.pinTooltip,
                      icon: const Icon(Icons.push_pin_outlined),
                      onPressed: onAddFixedMark,
                    ),
                    const SizedBox(width: AppTokens.spacingS),
                    Expanded(
                      child: Text(
                        fixedMarksHz.any(
                              (f) => (f - controller.freqHz).abs() < 1.0,
                            )
                            ? t.markedCurrent
                            : t.pinCurrentHint,
                        style: AppTokens.auxiliary,
                      ),
                    ),
                  ],
                ),
              ),
              if (fixedMarksHz.isNotEmpty)
                Wrap(
                  spacing: AppTokens.spacingS,
                  runSpacing: AppTokens.spacingS,
                  children: [
                    for (final f in fixedMarksHz)
                      InputChip(
                        label: Text(
                          '${(f / 1e6).toStringAsFixed(4)} MHz',
                          style: AppTokens.mono,
                        ),
                        onPressed: connected
                            ? () => unawaited(
                                _setFrequencyOrReport(
                                  context,
                                  controller,
                                  f.round(),
                                ),
                              )
                            : null,
                        onDeleted: onRemoveFixedMark == null
                            ? null
                            : () => onRemoveFixedMark!(f),
                      ),
                  ],
                ),
            ],
            // ---- 只读测频差游标 A/B（对齐桌面 spectrum_widget:123）----
            // 纯画布叠加：点「游标A/B」落在当前视窗中心，两线同框即画 Δf；
            // 不调谐、不改 DSP、不持久化。未连接时禁用（无帧可测）。
            const SizedBox(height: AppTokens.spacingL),
            Text(t.calipersTitle, style: AppTokens.auxiliary),
            const SizedBox(height: AppTokens.spacingS),
            Row(
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                IconButton(
                  tooltip: connected
                      ? t.placeCursorA
                      : t.placeCursorNeedsConnection,
                  icon: const Text('A', style: AppTokens.mono),
                  color: AppTokens.success,
                  onPressed: onPlaceCursorA,
                ),
                IconButton(
                  tooltip: connected
                      ? t.placeCursorB
                      : t.placeCursorNeedsConnection,
                  icon: const Text('B', style: AppTokens.mono),
                  color: AppTokens.traceColor,
                  onPressed: onPlaceCursorB,
                ),
                IconButton(
                  tooltip: t.clearCursors,
                  icon: const Icon(
                    Icons.close,
                    size: AppTokens.iconSizeInlineLg,
                  ),
                  onPressed: onClearCursors,
                ),
              ],
            ),
            // 授时（系统钟 + GNSS 三态）属底层机制，已移至设置页「时间与授时」，
            // 默认折叠、展开才建面板（不展开就不跑 1 Hz 计时器）。
            // ---- 远程解码面板：只读查看桌面 ControlHub 的 POCSAG/M17/VOR 结果。
            // 与本机 rtl_tcp IQ 链路相互独立；host 为空 -> 面板内部退化为「去设置」空态。
            const SizedBox(height: AppTokens.spacingL),
            Builder(
              builder: (context) {
                final String host = controlHubHost.trim();
                final ControlHubClient? client = host.isEmpty
                    ? null
                    : ControlHubClient(host: host, port: controlHubPort);
                return RemoteDecoderPanel(
                  client: client,
                  onOpenSettings: onOpenSettings,
                );
              },
            ),
          ],
        ),
      ),
    );
  }
}

class _StepButton extends StatelessWidget {
  final String label;
  final VoidCallback onTap;
  const _StepButton({required this.label, required this.onTap});

  @override
  Widget build(BuildContext context) {
    return TextButton(
      onPressed: onTap,
      child: Text(label, style: AppTokens.mono),
    );
  }
}
