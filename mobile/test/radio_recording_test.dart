// 生产录制接线端到端：假 IQ → 真实解调 → startRecording 落 16-bit WAV + sidecar →
// stopRecording 经 onRecordingFinalized 进索引；门控诚实（未连接/未配目录抛 StateError）；
// 断连自动收尾；回放经 mbdsdr/audio 通道（mock）。全部离线、云内可跑。
library;

import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/audio/file_player.dart';
import 'package:mbdsdr_mobile/audio/file_recording_sink.dart';
import 'package:mbdsdr_mobile/audio/null_pcm_sink.dart';
import 'package:mbdsdr_mobile/dsp/fft_processor.dart';
import 'package:mbdsdr_mobile/dsp/iq.dart';
import 'package:mbdsdr_mobile/models/radio_state.dart';
import 'package:mbdsdr_mobile/models/recording.dart';
import 'package:mbdsdr_mobile/pages/spectrum_page.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/services/recording_store.dart';
import 'package:mbdsdr_mobile/services/rtl_tcp_client.dart';

/// 脚本化假 rtl_tcp 客户端（与 radio_controller_test 同款）：不建真实 Socket。
class _FakeClient extends RtlTcpClient {
  final _iq = StreamController<IqBlock>.broadcast();
  ConnectionStatus _status = ConnectionStatus.disconnected;

  @override
  Stream<IqBlock> get iqStream => _iq.stream;
  @override
  ConnectionStatus get status => _status;
  @override
  String? get lastError;
  @override
  Future<void> connect(String host, int port) async =>
      _status = ConnectionStatus.connected;
  @override
  Future<void> disconnect() async => _status = ConnectionStatus.disconnected;
  @override
  Future<void> setSampleRateHz(int hz) async {}
  @override
  Future<void> setGainMode({required bool automatic}) async {}
  @override
  Future<void> setAgcMode({required bool on}) async {}
  @override
  Future<void> setGainDb(double db) async {}
  @override
  Future<void> setFrequencyHz(int hz) async {}

  void emit(IqBlock b) => _iq.add(b);

  void fail(Object error) => _iq.addError(error, StackTrace.current);
}

IqBlock _iq(int n) {
  final i = Float32List(n);
  final q = Float32List(n);
  for (var k = 0; k < n; k++) {
    i[k] = (k % 2 == 0) ? 0.3 : -0.3;
  }
  return IqBlock(i: i, q: q, timestamp: DateTime.now());
}

/// 只门控目录创建，其余 FileSystemEntity 接口均不需要。
class _GatedDirectory implements Directory {
  _GatedDirectory(this.path);

  @override
  final String path;
  final createStarted = Completer<void>();
  final createGate = Completer<Directory>();

  @override
  bool existsSync() => false;

  @override
  Future<Directory> create({bool recursive = false}) {
    if (!createStarted.isCompleted) createStarted.complete();
    return createGate.future;
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

RadioController _ctl(Directory dir, _FakeClient client) => RadioController(
  sink: NoOpSink(),
  clientFactory: () => client,
  recordingsDirProvider: () => RecordingStore(dir: dir).recordingsDir(),
);

void main() {
  buttonTests();

  group('录制端到端（假 IQ → 真 WAV → sidecar → 索引回调）', () {
    test('连接→startRecording→喂IQ→stopRecording 落盘并回调 meta', () async {
      final dir = await Directory.systemTemp.createTemp('rec-e2e');
      final client = _FakeClient();
      final ctl = _ctl(dir, client);
      RecordingMeta? finalized;
      ctl.onRecordingFinalized = (m) => finalized = m;

      // 未连接：startRecording 诚实抛 StateError（按钮同时被禁用）。
      await expectLater(ctl.startRecording(), throwsStateError);

      await ctl.connect('host', 1);
      expect(ctl.status, ConnectionStatus.connected);
      expect(ctl.recording, isFalse);

      await ctl.startRecording();
      expect(ctl.recording, isTrue);

      client.emit(_iq(8192));
      await Future<void>.delayed(const Duration(milliseconds: 20));

      final meta = await ctl.stopRecording();
      expect(ctl.recording, isFalse);
      expect(meta, isNotNull);
      expect(finalized, same(meta)); // 进索引
      expect(meta!.deviceSource, RecordingSource.connected);
      expect(meta.wavFileName, endsWith('.wav'));
      expect(meta.frequencyHz, ctl.freqHz);
      expect(meta.complete, isTrue);
      expect(meta.abortedReason, isNull);

      // 真 WAV 落盘且含 PCM 数据（>44 字节头）。
      final wav = File('${dir.path}/${meta.wavFileName}');
      expect(wav.existsSync(), isTrue);
      final bytes = await wav.readAsBytes();
      expect(bytes.length, greaterThan(44));

      // sidecar JSON 落盘，deviceSource=connected。
      final jsonName = meta.wavFileName!.replaceAll('.wav', '.json');
      expect(File('${dir.path}/$jsonName').existsSync(), isTrue);

      ctl.dispose();
      await dir.delete(recursive: true);
    });

    test('已连接但零 IQ：立即停止标为 no_samples，绝不作为完整录音发布', () async {
      final dir = await Directory.systemTemp.createTemp('rec-no-samples');
      addTearDown(() => dir.delete(recursive: true));
      final client = _FakeClient();
      final ctl = _ctl(dir, client);
      addTearDown(ctl.dispose);
      final finalized = <RecordingMeta>[];
      ctl.onRecordingFinalized = finalized.add;

      await ctl.connect('host', 1);
      await ctl.startRecording();
      final meta = await ctl.stopRecording();

      expect(meta, isNotNull);
      expect(meta!.sampleCount, 0);
      expect(meta.complete, isFalse);
      expect(meta.abortedReason, contains('no_samples'));
      expect(finalized, [same(meta)]);
      final wav = File('${dir.path}/${meta.wavFileName}');
      expect((await wav.readAsBytes()).length, 44);

      final stored = await RecordingStore(dir: dir).list();
      expect(stored, hasLength(1));
      expect(stored.single.complete, isFalse);
      expect(stored.single.abortedReason, contains('no_samples'));
      expect(stored.where((m) => m.complete == true), isEmpty);
    });

    test('目录等待期间断连：迟到的启动不得录音或产出完整 metadata', () async {
      final dir = await Directory.systemTemp.createTemp('rec-start-disc');
      addTearDown(() => dir.delete(recursive: true));
      final client = _FakeClient();
      final directoryGate = Completer<Directory>();
      var providerCalls = 0;
      final ctl = RadioController(
        sink: NoOpSink(),
        clientFactory: () => client,
        recordingsDirProvider: () {
          providerCalls++;
          return directoryGate.future;
        },
      );
      addTearDown(ctl.dispose);
      final finalized = <RecordingMeta>[];
      ctl.onRecordingFinalized = finalized.add;

      await ctl.connect('h', 1);
      final starting = ctl.startRecording();
      final duplicateStart = ctl.startRecording();
      expect(providerCalls, 1);
      expect(ctl.recording, isFalse);

      await ctl.disconnect();
      expect(ctl.status, ConnectionStatus.disconnected);
      expect(ctl.recording, isFalse);

      directoryGate.complete(dir);
      await starting;
      await duplicateStart;
      expect(ctl.recording, isFalse);
      expect(finalized, isEmpty);
      expect(await ctl.stopRecording(), isNull);
      final stored = await RecordingStore(dir: dir).list();
      expect(stored.where((m) => m.complete == true), isEmpty);
    });

    test('sink.start 跨过断连：旧 sink 以 abortedReason 收尾且不发布', () async {
      final dir = await Directory.systemTemp.createTemp('rec-start-sink-disc');
      addTearDown(() => dir.delete(recursive: true));
      final gatedDir = _GatedDirectory(dir.path);
      final ctl = RadioController(
        sink: NoOpSink(),
        clientFactory: _FakeClient.new,
        recordingsDirProvider: () async => gatedDir,
      );
      addTearDown(ctl.dispose);
      final finalized = <RecordingMeta>[];
      ctl.onRecordingFinalized = finalized.add;

      await ctl.connect('h', 1);
      final starting = ctl.startRecording();
      await gatedDir.createStarted.future;

      // 先放行 sink.start 的目录 await，再同步断连，使 start 完成后才检测过期。
      gatedDir.createGate.complete(dir);
      final disconnecting = ctl.disconnect();
      await Future.wait([starting, disconnecting]);

      expect(ctl.status, ConnectionStatus.disconnected);
      expect(ctl.recording, isFalse);
      expect(finalized, isEmpty);
      final stored = await RecordingStore(dir: dir).list();
      expect(stored, hasLength(1));
      expect(stored.single.complete, isFalse);
      expect(stored.single.abortedReason, contains('录制启动已取消'));
      expect(stored.single.sampleCount, 0);
    });

    for (final interruption in ['传输中断', 'stopRecording']) {
      test('目录等待期间 $interruption：迟到启动保持未录制', () async {
        final dir = await Directory.systemTemp.createTemp(
          'rec-start-invalidate',
        );
        addTearDown(() => dir.delete(recursive: true));
        final client = _FakeClient();
        final directoryGate = Completer<Directory>();
        final ctl = RadioController(
          sink: NoOpSink(),
          clientFactory: () => client,
          recordingsDirProvider: () => directoryGate.future,
        );
        addTearDown(ctl.dispose);
        final finalized = <RecordingMeta>[];
        ctl.onRecordingFinalized = finalized.add;

        await ctl.connect('h', 1);
        final starting = ctl.startRecording();
        if (interruption == '传输中断') {
          final reconnecting = Completer<void>();
          ctl.addListener(() {
            if (ctl.status == ConnectionStatus.reconnecting &&
                !reconnecting.isCompleted) {
              reconnecting.complete();
            }
          });
          client.fail(StateError('链路消失'));
          await reconnecting.future;
          expect(ctl.status, ConnectionStatus.reconnecting);
        } else {
          expect(await ctl.stopRecording(), isNull);
          expect(ctl.status, ConnectionStatus.connected);
        }

        directoryGate.complete(dir);
        await starting;
        expect(ctl.recording, isFalse);
        expect(finalized, isEmpty);
        final stored = await RecordingStore(dir: dir).list();
        expect(stored.where((m) => m.complete == true), isEmpty);
      });
    }

    test('已连接但未配录音目录 → StateError（不假录）', () async {
      final ctl = RadioController(
        sink: NoOpSink(),
        clientFactory: () => _FakeClient(),
      );
      await ctl.connect('h', 1);
      await expectLater(ctl.startRecording(), throwsStateError);
      ctl.dispose();
    });

    test('重复 startRecording 不建第二个文件；未在录时 stop 返回 null', () async {
      final dir = await Directory.systemTemp.createTemp('rec-dbl');
      final store = RecordingStore(dir: dir);
      final client = _FakeClient();
      final ctl = RadioController(
        sink: NoOpSink(),
        clientFactory: () => client,
        recordingsDirProvider: () => store.recordingsDir(),
      );
      await ctl.connect('h', 1);
      await ctl.startRecording();
      await ctl.startRecording(); // 忽略
      client.emit(_iq(4096));
      await Future<void>.delayed(const Duration(milliseconds: 20));
      await ctl.stopRecording();
      // 未在录再 stop → null。
      expect(await ctl.stopRecording(), isNull);

      expect((await store.list()).length, 1);
      ctl.dispose();
      await dir.delete(recursive: true);
    });

    test('录制中断连：自动收尾落盘并回调，不留半写文件', () async {
      final dir = await Directory.systemTemp.createTemp('rec-disc');
      final client = _FakeClient();
      final ctl = _ctl(dir, client);
      RecordingMeta? finalized;
      ctl.onRecordingFinalized = (m) => finalized = m;

      await ctl.connect('h', 1);
      await ctl.startRecording();
      client.emit(_iq(4096));
      await Future<void>.delayed(const Duration(milliseconds: 20));

      await ctl.disconnect(); // 断连应自动 stopRecording
      expect(ctl.recording, isFalse);
      expect(finalized, isNotNull);
      expect(finalized!.complete, isTrue);
      expect(finalized!.abortedReason, isNull);
      expect((await RecordingStore(dir: dir).list()).length, 1);

      ctl.dispose();
      await dir.delete(recursive: true);
    });

    test('传输中断自动收尾一次：部分 WAV 标为不完整，重连不等写盘', () async {
      final dir = await Directory.systemTemp.createTemp('rec-abort');
      final client = _FakeClient();
      final ctl = _ctl(dir, client);
      final finalized = <RecordingMeta>[];
      final completion = Completer<void>();
      ctl.onRecordingFinalized = (m) {
        finalized.add(m);
        completion.complete();
      };

      await ctl.connect('h', 1);
      await ctl.startRecording();
      client.emit(_iq(4096));
      await Future<void>.delayed(Duration.zero);

      final reconnectStarted = Completer<void>();
      ctl.addListener(() {
        if (ctl.status == ConnectionStatus.reconnecting &&
            !reconnectStarted.isCompleted) {
          reconnectStarted.complete();
        }
      });
      client.fail(StateError('链路消失'));
      // 传输错误经流事件派发；重连通知时录制 UI 已复位，且尚未等待文件 IO。
      await reconnectStarted.future;
      expect(ctl.recording, isFalse);
      expect(ctl.status, ConnectionStatus.reconnecting);

      await completion.future;
      expect(finalized, hasLength(1));
      final meta = finalized.single;
      expect(meta.complete, isFalse);
      expect(meta.abortedReason, contains('传输中断'));
      expect(meta.abortedReason, contains('链路消失'));
      expect(meta.sampleCount, greaterThan(0));
      final wav = File('${dir.path}/${meta.wavFileName}');
      expect((await wav.readAsBytes()).length, greaterThan(44));
      final stored = await RecordingStore(dir: dir).list();
      expect(stored, hasLength(1));
      expect(stored.single.complete, isFalse);
      expect(stored.single.abortedReason, meta.abortedReason);

      expect(await ctl.stopRecording(), isNull);
      expect(finalized, hasLength(1));
      ctl.dispose();
      await dir.delete(recursive: true);
    });

    test('自动收尾失败通过控制器错误态可见，不留假完整记录', () async {
      final dir = await Directory.systemTemp.createTemp('rec-abort-error');
      final client = _FakeClient();
      final ctl = _ctl(dir, client);
      final callbackAttempt = Completer<void>();
      final cleanupError = Completer<void>();
      var callbacks = 0;
      final finalized = <RecordingMeta>[];
      ctl.onRecordingFinalized = (m) {
        callbacks++;
        finalized.add(m);
        expect(m.complete, isFalse);
        if (!callbackAttempt.isCompleted) callbackAttempt.complete();
        if (callbacks == 1) throw StateError('索引写入失败');
      };
      ctl.addListener(() {
        if (ctl.errorMessage?.contains('录音收尾失败') == true &&
            !cleanupError.isCompleted) {
          cleanupError.complete();
        }
      });

      await ctl.connect('h', 1);
      await ctl.startRecording();
      client.emit(_iq(4096));
      await Future<void>.delayed(Duration.zero);
      client.fail(StateError('链路消失'));

      await callbackAttempt.future;
      await cleanupError.future;
      expect(ctl.recording, isFalse);
      expect(ctl.status, ConnectionStatus.reconnecting);
      expect(ctl.errorMessage, contains('录音收尾失败'));
      expect(ctl.errorMessage, contains('索引写入失败'));
      expect(callbacks, 1);
      expect(ctl.recordingFinalizationError, isA<StateError>());
      final stored = await RecordingStore(dir: dir).list();
      expect(stored, hasLength(1));
      expect(stored.single.complete, isFalse);
      expect(stored.single.abortedReason, contains('传输中断'));

      final retried = await ctl.stopRecording();
      expect(callbacks, 2);
      expect(finalized, hasLength(2));
      expect(retried, same(finalized.last));
      expect(retried!.wavFileName, stored.single.wavFileName);
      expect(retried.abortedReason, stored.single.abortedReason);
      expect(ctl.recordingFinalizationError, isNull);

      ctl.dispose();
      await dir.delete(recursive: true);
    });

    test('sidecar 收尾失败后第二次 stop 保留所有权并补写结果', () async {
      final dir = await Directory.systemTemp.createTemp('rec-sidecar-retry');
      addTearDown(() => dir.delete(recursive: true));
      final ctl = _ctl(dir, _FakeClient());
      addTearDown(ctl.dispose);
      final finalized = <RecordingMeta>[];
      ctl.onRecordingFinalized = finalized.add;

      await ctl.connect('h', 1);
      await ctl.startRecording();
      final wav = dir.listSync().whereType<File>().singleWhere(
        (file) => file.path.endsWith('.wav'),
      );
      final sidecar = File(wav.path.replaceAll('.wav', '.json'));
      await sidecar.delete();
      await Directory(sidecar.path).create();

      await expectLater(
        ctl.stopRecording(abortedReason: 'sidecar blocked'),
        throwsA(isA<FileSystemException>()),
      );
      expect(ctl.recording, isFalse);
      expect(finalized, isEmpty);
      expect(ctl.recordingFinalizationError, isA<FileSystemException>());

      await Directory(sidecar.path).delete();
      final meta = await ctl.stopRecording();
      expect(meta, isNotNull);
      expect(finalized, [same(meta)]);
      expect(meta!.abortedReason, 'sidecar blocked');
      expect(meta.complete, isFalse);
      expect(await sidecar.readAsString(), isNotEmpty);
      expect(ctl.recordingFinalizationError, isNull);
      expect(await ctl.stopRecording(), isNull);
    });

    test('控制器 dispose 发起的第二次收尾重试结果回调', () async {
      final dir = await Directory.systemTemp.createTemp('rec-dispose-retry');
      addTearDown(() => dir.delete(recursive: true));
      final ctl = _ctl(dir, _FakeClient());
      final finalized = <RecordingMeta>[];
      var callbacks = 0;
      ctl.onRecordingFinalized = (m) {
        callbacks++;
        if (callbacks == 1) throw StateError('index failed once');
        finalized.add(m);
      };

      await ctl.connect('h', 1);
      await ctl.startRecording();
      await expectLater(ctl.stopRecording(), throwsA(isA<StateError>()));
      expect(finalized, isEmpty);

      ctl.dispose();
      final meta = await ctl.stopRecording();
      expect(callbacks, 2);
      expect(meta, isNotNull);
      expect(finalized, [same(meta)]);
      expect(ctl.recordingFinalizationError, isNull);
    });
  });

  group('回放通道集成（store 解析 wav → mbdsdr/audio）', () {
    test('onPlay 复现：dir + wavFileName → startFile 打到 mbdsdr/audio', () async {
      TestWidgetsFlutterBinding.ensureInitialized();
      const channel = MethodChannel('mbdsdr/audio');
      final calls = <MethodCall>[];
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(channel, (call) async {
            calls.add(call);
            return null;
          });

      final dir = await Directory.systemTemp.createTemp('rec-play');
      final store = RecordingStore(dir: dir);
      // 真实落一段 wav。
      final sink = FileRecordingSink(
        dir: dir,
        metaFactory: () => const RecordingMeta(
          startedAtEpochMs: 1,
          frequencyHz: 145800000,
          mode: 'wfm',
          sampleRateHz: 48000,
        ),
      );
      await sink.start();
      sink.write(Float32List.fromList([0.5]));
      await sink.dispose();
      final meta = sink.result!;

      // 复现 home_shell onPlay：录音目录 + wavFileName 拼绝对路径。
      final player = FilePlayer(channel: channel);
      final d = await store.recordingsDir();
      await player.startFile(
        path: '${d.path}/${meta.wavFileName}',
        sampleRate: meta.sampleRateHz ?? 48000,
      );
      expect(calls.first.method, 'startFile');
      final args = calls.first.arguments as Map;
      expect(args['path'], endsWith(meta.wavFileName!));
      expect(args['sampleRate'], 48000);

      await player.stopFile();
      await player.dispose();
      await dir.delete(recursive: true);
    });
  });
}

/// 完整渲染 fake：控制面板需要的字段全给，recording 可翻转以测按钮态。
class _PanelRadio extends ChangeNotifier implements RadioApi {
  @override
  ConnectionStatus status = ConnectionStatus.disconnected;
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
  double volume = 1.0;
  @override
  bool muted = false;
  @override
  bool squelchEnabled = false;
  @override
  double squelchThresholdDb = -50;
  @override
  bool squelchOpen = false;
  @override
  double squelchLevelDb = -120;
  @override
  void setVolume(double v) {}
  @override
  void setMuted(bool m) {}
  @override
  void setSquelchEnabled(bool on) {}
  @override
  void setSquelchThresholdDb(double db) {}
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
  void setMode(DemodMode m) {}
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

  // 可翻转的录制态。
  @override
  bool recording = false;
  @override
  Future<void> startRecording() async {
    recording = true;
    notifyListeners();
  }

  @override
  Future<RecordingMeta?> stopRecording() async {
    recording = false;
    notifyListeners();
    return null;
  }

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

Widget _wrap(_PanelRadio r) => MaterialApp(
  home: Scaffold(
    body: SpectrumPage(controller: r, rtlHost: '127.0.0.1', rtlPort: 1),
  ),
);

void buttonTests() {
  testWidgets('未连接：录音按钮禁用（onPressed==null）并说明原因', (tester) async {
    tester.view.physicalSize = const Size(800, 1600);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final r = _PanelRadio()..status = ConnectionStatus.disconnected;
    await tester.pumpWidget(_wrap(r));
    await tester.pump();

    final btn = find.widgetWithIcon(
      IconButton,
      Icons.fiber_manual_record_outlined,
    );
    expect(btn, findsOneWidget);
    expect(tester.widget<IconButton>(btn).onPressed, isNull);
  });

  testWidgets('已连接：录音按钮可点，点击后进入录制中态', (tester) async {
    tester.view.physicalSize = const Size(800, 1600);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final r = _PanelRadio()..status = ConnectionStatus.connected;
    await tester.pumpWidget(_wrap(r));
    await tester.pump();

    final btn = find.widgetWithIcon(
      IconButton,
      Icons.fiber_manual_record_outlined,
    );
    expect(btn, findsOneWidget);
    expect(tester.widget<IconButton>(btn).onPressed, isNotNull);

    await tester.tap(btn);
    await tester.pump();
    expect(r.recording, isTrue);
    // 录制中图标变为实心红点。
    expect(find.byIcon(Icons.fiber_manual_record), findsOneWidget);
  });

  testWidgets('已连接：点击文字标签「录制」同样开始录制，再点「录制中…」停止', (tester) async {
    tester.view.physicalSize = const Size(800, 1600);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final r = _PanelRadio()..status = ConnectionStatus.connected;
    await tester.pumpWidget(_wrap(r));
    await tester.pump();

    // 只点文字标签（不点图标）也应触发同一录制动作。
    expect(find.text('录制'), findsOneWidget);
    await tester.tap(find.text('录制'));
    await tester.pump();
    expect(r.recording, isTrue);
    expect(find.byIcon(Icons.fiber_manual_record), findsOneWidget);
    expect(find.text('录制中…'), findsOneWidget);

    // 录制中再点文字标签即停止。
    await tester.tap(find.text('录制中…'));
    await tester.pump();
    expect(r.recording, isFalse);
    expect(find.byIcon(Icons.fiber_manual_record_outlined), findsOneWidget);
    expect(find.text('录制'), findsOneWidget);
  });

  testWidgets('未连接：点击文字标签「录制」不生效（与图标同一禁用态）', (tester) async {
    tester.view.physicalSize = const Size(800, 1600);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final r = _PanelRadio()..status = ConnectionStatus.disconnected;
    await tester.pumpWidget(_wrap(r));
    await tester.pump();

    expect(find.text('录制'), findsOneWidget);
    await tester.tap(find.text('录制'), warnIfMissed: false);
    await tester.pump();
    expect(r.recording, isFalse);
    expect(find.byIcon(Icons.fiber_manual_record_outlined), findsOneWidget);
    expect(find.text('录制中…'), findsNothing);
  });
}
