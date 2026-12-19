// SpectrumDisplay / SpectrumPage 桌面级质感打磨的 widget 测试。
//
// 本文件内构造【合成但形状真实】的 SpectrumFrame 用于离屏截图——
// 这是测试专用数据，不污染任何产品代码（产品路径只吃真实 rtl_tcp IQ 流）。
import 'dart:async';
import 'dart:io';
import 'dart:math' as math;
import 'dart:typed_data';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/app/tokens.dart';
import 'package:mbdsdr_mobile/dsp/fft_processor.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/radio_state.dart';
import 'package:mbdsdr_mobile/models/recording.dart';
import 'package:mbdsdr_mobile/pages/spectrum_page.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/widgets/spectrum_display.dart';

// ---------------------------------------------------------------------------
// 测试专用合成数据：噪声底 + 中央载波 + 漂移峰 + 固定侧峰。
// 明确标注：仅用于离屏渲染截图，不进入产品代码。
// ---------------------------------------------------------------------------
double _gauss(double x, double centerHz, double sigmaHz) =>
    math.exp(-(x - centerHz) * (x - centerHz) / (2 * sigmaHz * sigmaHz));

SpectrumFrame _synthFrame(int t) {
  const n = 1024;
  const center = 145e6;
  const fs = 2.048e6;
  final db = Float64List(n);
  final drift = math.sin(t / 6.0) * 350000; // 漂移峰 → 瀑布拉出斜条纹
  for (var i = 0; i < n; i++) {
    final fOff = (i - n / 2) / n * fs; // 相对中心频率的 Hz 偏移
    var v = -86.0 + 4.0 * math.sin(i * 0.15 + t * 0.7); // 噪声底
    v += 58.0 * _gauss(fOff, 0, 6000); // 中央强载波
    v += 42.0 * _gauss(fOff, drift, 22000); // 漂移峰
    v += 30.0 * _gauss(fOff, -420000, 14000); // 左侧固定峰
    db[i] = v.clamp(-100.0, 0.0);
  }
  return SpectrumFrame(
    db: db,
    centerFreqHz: center,
    sampleRateHz: fs,
    fftSize: n,
  );
}

Widget _wrapPage(_FakeConnectedRadio radio) {
  return MaterialApp(
    debugShowCheckedModeBanner: false,
    home: Scaffold(
      backgroundColor: AppTokens.bgMain,
      body: RepaintBoundary(
        key: const Key('spectrum-root'),
        child: SpectrumPage(
          controller: radio,
          rtlHost: '127.0.0.1',
          rtlPort: 1234,
          onOpenSettings: () {},
        ),
      ),
    ),
  );
}

/// 整段（喂帧 + 截图 + 落盘 + 排空解码回调）放进 runAsync，
/// 因为瀑布的 decodeImageFromPixels / toImage 都走引擎真实异步回调。
Future<void> _pumpAndCapture(
  WidgetTester tester,
  Size size,
  int from,
  int to,
  String path,
) async {
  tester.view.physicalSize = size;
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.reset);

  final radio = _FakeConnectedRadio();
  await tester.pumpWidget(_wrapPage(radio));
  await tester.pump();
  await tester.runAsync(() async {
    for (var t = from; t < to; t++) {
      radio.addFrame();
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 16));
    }
    await Future<void>.delayed(const Duration(milliseconds: 500));
    // 解码回调已异步 setState(_image)，再 pump 一次让其重绘进图层。
    await tester.pump();
    expect(find.byType(SpectrumDisplay), findsOneWidget);
    expect(tester.takeException(), isNull);
    final boundary =
        tester.renderObject(find.byKey(const Key('spectrum-root')))
            as RenderRepaintBoundary;
    final image = await boundary.toImage(pixelRatio: 2.0);
    final bytes = await image.toByteData(format: ui.ImageByteFormat.png);
    // scratch/ 为本地演示产物目录（.gitignore 排除，不入库）——先建目录再写，
    // 否则全新环境 File 打开即失败（CI 首跑实测截图用例挂在此）。
    File(path).parent.createSync(recursive: true);
    File(path).writeAsBytesSync(bytes!.buffer.asUint8List());
    // 卸载 widget 并等待挂起的解码回调跑完，避免收尾时 channel 报错。
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
    await Future<void>.delayed(const Duration(milliseconds: 300));
  });
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('竖屏手机：渲染不溢出不抛异常，并出 PNG', (tester) async {
    await _pumpAndCapture(
      tester,
      const Size(390, 844),
      0,
      200,
      'scratch/spectrum_portrait.png',
    );
  });

  testWidgets('横屏：渲染不溢出不抛异常，并出 PNG', (tester) async {
    await _pumpAndCapture(
      tester,
      const Size(844, 390),
      30,
      260,
      'scratch/spectrum_landscape.png',
    );
  });

  testWidgets('SpectrumDisplay: 空 frame 不崩溃、不画假数据', (tester) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SpectrumDisplay(
            frame: null,
            channelBandwidthHz: 12500,
            onTapFrequency: (_) {},
          ),
        ),
      ),
    );
    expect(tester.takeException(), isNull);
    // null frame → shrink，不绘制轨迹。
    expect(find.byType(SpectrumDisplay), findsOneWidget);
  });

  testWidgets('SpectrumPage: 未连接时显示诚实空态（复用 EmptyState）', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final radio = _FakeRadio();
    await tester.pumpWidget(
      MaterialApp(
        home: SpectrumPage(
          controller: radio,
          rtlHost: '',
          rtlPort: 1234,
          onOpenSettings: () {},
        ),
      ),
    );
    await tester.pump();
    expect(tester.takeException(), isNull);
    expect(find.text('未连接 rtl_tcp'), findsOneWidget);
    // 空态与控制面板都引导去设置（无 host 时）。
    expect(find.text('设置 rtl_tcp 地址'), findsWidgets);
  });
  testWidgets('SpectrumPage: 断线调谐失败显示错误且不抛未捕获异常', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final radio = _FakeRadio()..frequencyError = StateError('未连接 rtl_tcp');
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SpectrumPage(
            controller: radio,
            rtlHost: '127.0.0.1',
            rtlPort: 1234,
          ),
        ),
      ),
    );
    await tester.tap(find.text('+100k'));
    await tester.pump();

    expect(tester.takeException(), isNull);
    expect(find.textContaining('调谐失败'), findsOneWidget);
    expect(radio.freqHz, 144000000);
  });

  testWidgets('SpectrumPage: 重连中显示原因与次数，可立即重试或停止重连', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final radio = _FakeReconnectRadio()
      ..status = ConnectionStatus.reconnecting
      ..errorMessage = '传输中断: socket closed；4s 后第 3 次自动重连';
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SpectrumPage(
            controller: radio,
            rtlHost: '127.0.0.1',
            rtlPort: 1234,
          ),
        ),
      ),
    );
    await tester.pump();
    expect(tester.takeException(), isNull);
    expect(find.text('连接中断，自动重连中'), findsOneWidget);
    // 失败原因与重连次数必须看得见，不再只有一个转圈。
    expect(find.textContaining('传输中断: socket closed'), findsOneWidget);
    expect(find.textContaining('第 3 次自动重连'), findsOneWidget);

    await tester.tap(find.text('重试连接'));
    await tester.pump();
    expect(radio.retryCalls, 1);
    await tester.tap(find.text('断开'));
    await tester.pump();
    expect(radio.disconnectCalls, 1);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('SpectrumPage: 首次连接失败进入重试时标题写连接错误而非连接中断', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final radio = _FakeReconnectRadio()
      ..status = ConnectionStatus.reconnecting
      ..errorMessage = '连接失败: 无法连接 127.0.0.1:1234；1s 后第 1 次自动重连';
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SpectrumPage(
            controller: radio,
            rtlHost: '127.0.0.1',
            rtlPort: 1234,
          ),
        ),
      ),
    );
    await tester.pump();
    expect(find.text('连接错误'), findsOneWidget);
    expect(find.text('连接中断，自动重连中'), findsNothing);
    expect(find.textContaining('连接失败: 无法连接'), findsOneWidget);
    expect(find.textContaining('第 1 次自动重连'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('SpectrumPage: 英文界面重连原因/次数为英文，不显示中文 errorMessage', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final radio = _FakeLocalizedReconnectRadio()
      ..status = ConnectionStatus.reconnecting
      ..errorMessage = '传输中断: socket closed；4s 后第 3 次自动重连';
    Widget pageFor(_FakeRadio r) => MaterialApp(
      locale: const Locale('en'),
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      home: Scaffold(
        body: SpectrumPage(
          controller: r,
          rtlHost: '127.0.0.1',
          rtlPort: 1234,
        ),
      ),
    );
    await tester.pumpWidget(pageFor(radio));
    await tester.pump();
    expect(
      find.textContaining('Transport interrupted; automatic retry #3 in 4s'),
      findsOneWidget,
    );
    expect(find.textContaining('传输中断'), findsNothing);

    final initial = _FakeLocalizedReconnectRadio()
      ..status = ConnectionStatus.reconnecting
      ..reconnectCause = ReconnectCause.connectFailed
      ..reconnectAttempt = 1
      ..reconnectDelaySeconds = 1
      ..errorMessage = '连接失败: raw；1s 后第 1 次自动重连';
    await tester.pumpWidget(pageFor(initial));
    await tester.pump();
    expect(find.text('Connection error'), findsOneWidget);
    expect(
      find.textContaining('Connection failed; automatic retry #1 in 1s'),
      findsOneWidget,
    );
    expect(find.textContaining('连接失败'), findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('SpectrumPage: 录音收尾失败显示明确错误', (tester) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final radio = _FakeConnectedRadio()
      ..recordingError = StateError('sidecar write failed');
    await tester.pumpWidget(_wrapPage(radio));
    await tester.pump();

    await tester.ensureVisible(find.byIcon(Icons.fiber_manual_record_outlined));
    await tester.pump();
    await tester.tap(find.byIcon(Icons.fiber_manual_record_outlined));
    await tester.pump();

    expect(tester.takeException(), isNull);
    expect(find.textContaining('录音操作失败'), findsOneWidget);
    expect(find.textContaining('sidecar write failed'), findsOneWidget);
    // 异常类名前缀不进用户 toast（详情留日志）。
    expect(find.textContaining('Bad state'), findsNothing);
    await tester.pumpWidget(const SizedBox.shrink());
  });

  testWidgets('SpectrumPage: 已连接但尚未收到帧时显示等待首帧提示，收帧后提示消失', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 844);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final radio = _FakeConnectedRadio();
    await tester.pumpWidget(_wrapPage(radio));
    await tester.pump();
    expect(tester.takeException(), isNull);
    expect(find.textContaining('等待第一帧频谱数据'), findsOneWidget);
    expect(find.byType(SpectrumDisplay), findsNothing);

    await tester.runAsync(() async {
      radio.addFrame();
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));
    });
    expect(find.textContaining('等待第一帧频谱数据'), findsNothing);
    expect(find.byType(SpectrumDisplay), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
  });
}

/// 可立即重试 / 停止重连的可控 fake（仅实现可选能力，不产生假频谱流）。
class _FakeReconnectRadio extends _FakeRadio implements ReconnectRetrySource {
  int retryCalls = 0;
  int disconnectCalls = 0;

  @override
  Future<void> retryReconnectNow() async {
    retryCalls++;
  }

  @override
  Future<void> disconnect() async {
    disconnectCalls++;
  }
}

/// 带结构化重连信息的 fake：验证英文界面按接口渲染人话。
class _FakeLocalizedReconnectRadio extends _FakeReconnectRadio
    implements ReconnectStatusSource {
  @override
  ReconnectCause? reconnectCause = ReconnectCause.transportLost;
  @override
  int reconnectAttempt = 3;
  @override
  int reconnectDelaySeconds = 4;
}

/// 最小可控 fake：仅用于空态渲染，不产生任何假频谱流。
class _FakeRadio extends ChangeNotifier implements RadioApi {
  Object? recordingError;
  @override
  ConnectionStatus status = ConnectionStatus.disconnected;

  @override
  String? errorMessage;

  @override
  int freqHz = 144000000;

  Object? frequencyError;

  @override
  DemodMode mode = DemodMode.nfm;

  @override
  double gainDb = 20;

  @override
  bool autoGain = true;

  @override
  double sampleRateHz = 2.048e6;

  @override
  double volume = 1.0;

  @override
  bool muted = false;

  @override
  void setVolume(double v) => volume = v;

  @override
  void setMuted(bool m) => muted = m;

  @override
  bool squelchEnabled = false;

  @override
  double squelchThresholdDb = -50;

  @override
  bool squelchOpen = false;

  @override
  double squelchLevelDb = -120;

  @override
  void setSquelchEnabled(bool on) => squelchEnabled = on;

  @override
  void setSquelchThresholdDb(double db) => squelchThresholdDb = db;

  @override
  bool get squelchAuto => false;

  @override
  void setSquelchAuto(bool on) {}

  @override
  Future<void> connect(String host, int port) async {}

  @override
  Future<void> disconnect() async {}

  @override
  Future<void> setFrequencyHz(int hz) async {
    final error = frequencyError;
    if (error != null) throw error;
  }

  @override
  void setMode(DemodMode mode) {}

  @override
  Future<void> setGainDb(double db) async {}

  @override
  Future<void> setAutoGain(bool on) async {}

  @override
  Future<void> setSampleRateHz(double hz) async {}

  @override
  Stream<SpectrumFrame> get spectrumStream => const Stream.empty();

  @override
  Stream<Float32List> get audioStream => const Stream.empty();

  // 只读渲染 fake：不支持真实录制。
  @override
  bool get recording => false;

  @override
  Future<void> startRecording() async {
    if (recordingError != null) throw recordingError!;
  }

  @override
  Future<RecordingMeta?> stopRecording() async => null;

  @override
  bool get scanning => false;

  @override
  int? get scanHz => null;

  @override
  double get scanProgress => 0;

  @override
  Future<void> startScan({
    required int startHz,
    required int endHz,
    required int stepHz,
    required double thresholdDbfs,
    int dwellMs = 300,
    ScanDirection direction = ScanDirection.up,
    int hitHoldMs = 0,
  }) async {}

  @override
  void stopScan() {}
  @override
  bool get scanPaused => false;
  @override
  void pauseScan() {}
  @override
  void resumeScan() {}
}

/// 已连接 fake：持续吐合成频谱帧（测试专用，不进产品代码）。
class _FakeConnectedRadio extends ChangeNotifier implements RadioApi {
  Object? recordingError;
  final StreamController<SpectrumFrame> _ctrl =
      StreamController<SpectrumFrame>.broadcast();
  int _t = 0;

  void addFrame() => _ctrl.add(_synthFrame(_t++));

  @override
  ConnectionStatus status = ConnectionStatus.connected;

  @override
  String? errorMessage;

  @override
  int freqHz = 145000000;

  @override
  DemodMode mode = DemodMode.nfm;

  @override
  double gainDb = 20;

  @override
  bool autoGain = true;

  @override
  double sampleRateHz = 2.048e6;

  @override
  double volume = 0.6;

  @override
  bool muted = false;

  @override
  void setVolume(double v) => volume = v;

  @override
  void setMuted(bool m) => muted = m;

  @override
  bool squelchEnabled = false;

  @override
  double squelchThresholdDb = -50;

  @override
  bool squelchOpen = false;

  @override
  double squelchLevelDb = -120;

  @override
  void setSquelchEnabled(bool on) => squelchEnabled = on;

  @override
  void setSquelchThresholdDb(double db) => squelchThresholdDb = db;

  @override
  bool get squelchAuto => false;

  @override
  void setSquelchAuto(bool on) {}

  @override
  Future<void> connect(String host, int port) async {}

  @override
  Future<void> disconnect() async {}

  @override
  Future<void> setFrequencyHz(int hz) async {}

  @override
  void setMode(DemodMode mode) {}

  @override
  Future<void> setGainDb(double db) async {}

  @override
  Future<void> setAutoGain(bool on) async {}

  @override
  Future<void> setSampleRateHz(double hz) async {}

  @override
  Stream<SpectrumFrame> get spectrumStream => _ctrl.stream;

  @override
  Stream<Float32List> get audioStream => const Stream.empty();

  // 只读渲染 fake：不支持真实录制。
  @override
  bool get recording => false;

  @override
  Future<void> startRecording() async {
    if (recordingError != null) throw recordingError!;
  }

  @override
  Future<RecordingMeta?> stopRecording() async => null;

  @override
  bool get scanning => false;

  @override
  int? get scanHz => null;

  @override
  double get scanProgress => 0;

  @override
  Future<void> startScan({
    required int startHz,
    required int endHz,
    required int stepHz,
    required double thresholdDbfs,
    int dwellMs = 300,
    ScanDirection direction = ScanDirection.up,
    int hitHoldMs = 0,
  }) async {}

  @override
  void stopScan() {}
  @override
  bool get scanPaused => false;
  @override
  void pauseScan() {}
  @override
  void resumeScan() {}

  @override
  void dispose() {
    _ctrl.close();
    super.dispose();
  }
}
