// RadioController：音频 sink 接线、音量/静音转发、会话恢复、自动重连状态机。
//
// 用一个可脚本化的 [FakeRtlTcpClient]（继承真实客户端、覆写网络方法）注入控制器，
// 不触碰真实 Socket；重连退避用 FakeAsync 虚拟时间推进。
library;

import 'dart:async';
import 'dart:typed_data';

import 'package:fake_async/fake_async.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/audio/pcm_sink.dart';
import 'package:mbdsdr_mobile/audio/platform_pcm_sink.dart';
import 'package:mbdsdr_mobile/audio/recording_pcm_sink.dart';
import 'package:mbdsdr_mobile/dsp/iq.dart';
import 'package:mbdsdr_mobile/models/radio_state.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/services/rtl_tcp_client.dart';

const _audioChannel = MethodChannel('mbdsdr/audio');
const _audioStreamChannel = MethodChannel('mbdsdr/audio_stream');

Future<void> _emitAudioStreamFailure(String reason, {required int generation}) {
  return TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
      .handlePlatformMessage(
        _audioStreamChannel.name,
        const StandardMethodCodec().encodeMethodCall(
          MethodCall('onStreamFailed', {
            'streamGeneration': generation,
            'reason': reason,
          }),
        ),
        (_) {},
      );
}

/// 脚本化假客户端：覆写网络相关方法，用内存 StreamController 分发 IQ。
class FakeRtlTcpClient extends RtlTcpClient {
  FakeRtlTcpClient({bool Function()? onConnect}) : _onConnect = onConnect;

  final bool Function()? _onConnect;
  final StreamController<IqBlock> _iq = StreamController<IqBlock>.broadcast();

  ConnectionStatus _status = ConnectionStatus.disconnected;
  String? _lastError;

  /// 成功 connect 的次数（含自动重连）。
  int connectCalls = 0;

  /// disconnect 次数：用于确认迟到的握手客户端已被收掉。
  int disconnectCalls = 0;

  /// 调谐命令尝试与成功记录；失败不得记入成功列表。
  final frequencyAttempts = <int>[];
  final tunedHz = <int>[];
  Object? frequencyError;
  bool failNextFrequency = false;
  Completer<void>? frequencyGate;

  @override
  Stream<IqBlock> get iqStream => _iq.stream;

  @override
  ConnectionStatus get status => _status;

  @override
  String? get lastError => _lastError;

  @override
  Future<void> connect(String host, int port) async {
    connectCalls++;
    final ok = _onConnect?.call() ?? true;
    if (ok) {
      _status = ConnectionStatus.connected;
    } else {
      _status = ConnectionStatus.error;
      _lastError = 'refused';
    }
  }

  /// 成功下发的控制命令顺序，用于验证跨命令事务不会交错。
  final controlOrder = <String>[];

  final sampleRateAttempts = <int>[];
  int? appliedSampleRateHz;
  Object? sampleRateError;
  Completer<void>? sampleRateGate;

  @override
  Future<void> setSampleRateHz(int hz) async {
    sampleRateAttempts.add(hz);
    await sampleRateGate?.future;
    final error = sampleRateError;
    if (error != null) throw error;
    appliedSampleRateHz = hz;
    controlOrder.add('sampleRate:$hz');
  }

  final gainModeAttempts = <bool>[];
  bool? appliedGainMode;

  /// 每次调用消费一项；null 表示该次成功，用于脚本化第二步失败。
  final gainModeErrors = <Object?>[];
  Completer<void>? gainModeGate;

  @override
  Future<void> setGainMode({required bool automatic}) async {
    gainModeAttempts.add(automatic);
    await gainModeGate?.future;
    if (gainModeErrors.isNotEmpty) {
      final error = gainModeErrors.removeAt(0);
      if (error != null) throw error;
    }
    appliedGainMode = automatic;
    controlOrder.add('gainMode:$automatic');
  }

  final gainAttempts = <double>[];
  double? appliedGainDb;
  Object? gainError;
  Completer<void>? gainGate;

  @override
  Future<void> setGainDb(double db) async {
    gainAttempts.add(db);
    await gainGate?.future;
    final error = gainError;
    if (error != null) throw error;
    appliedGainDb = db;
    controlOrder.add('gain:$db');
  }

  final agcAttempts = <bool>[];
  bool? appliedAgcMode;
  final agcErrors = <Object>[];
  Completer<void>? agcGate;

  @override
  Future<void> setAgcMode({required bool on}) async {
    agcAttempts.add(on);
    await agcGate?.future;
    if (agcErrors.isNotEmpty) throw agcErrors.removeAt(0);
    appliedAgcMode = on;
    controlOrder.add('agc:$on');
  }

  @override
  Future<void> setFrequencyHz(int hz) async {
    frequencyAttempts.add(hz);
    await frequencyGate?.future;
    final error = frequencyError;
    if (error != null) throw error;
    if (failNextFrequency) {
      failNextFrequency = false;
      throw StateError('write failed');
    }
    tunedHz.add(hz);
    controlOrder.add('frequency:$hz');
  }

  @override
  Future<void> disconnect() async {
    disconnectCalls++;
    _status = ConnectionStatus.disconnected;
  }

  /// 模拟服务端推来一段 IQ。
  void emit(IqBlock block) => _iq.add(block);

  /// 模拟传输中断：向 IQ 流发一个 error。
  void fail(Object e) => _iq.addError(e);
}

/// 造一段简单 IQ（I 交替、Q=0），喂给解调器产出非空音频。
IqBlock makeIqBlock(int n) {
  final i = Float32List(n);
  final q = Float32List(n);
  for (var k = 0; k < n; k++) {
    i[k] = (k % 2 == 0) ? 0.3 : -0.3;
  }
  return IqBlock(i: i, q: q, timestamp: DateTime.now());
}

/// 过期控制必须明确失败，不能把未提交的结果伪装成成功。
Matcher throwsCancelledControl() => throwsA(
  isA<StateError>().having(
    (StateError e) => e.message,
    'message',
    contains('已取消'),
  ),
);

/// 可控制 dispose 完成时刻的 sink，用来钉扎共享 sink 的跨代生命周期。
class GatedDisposePcmSink implements PcmSink {
  final disposeEntered = Completer<void>();
  final disposeRelease = Completer<void>();
  final events = <String>[];
  int startCalls = 0;
  int disposeCalls = 0;
  bool started = false;
  bool overlapDetected = false;
  Object? disposeError;
  bool _disposing = false;

  @override
  Future<void> start({int sampleRateHz = 48000, int channels = 1}) async {
    startCalls++;
    events.add('start:$startCalls');
    overlapDetected |= _disposing;
    started = true;
  }

  @override
  Future<void> dispose() async {
    disposeCalls++;
    _disposing = true;
    events.add('dispose:$disposeCalls:enter');
    if (disposeCalls == 1) disposeEntered.complete();
    await disposeRelease.future;
    started = false;
    _disposing = false;
    events.add('dispose:$disposeCalls:exit');
    final error = disposeError;
    if (error != null) throw error;
  }

  @override
  void write(Float32List frame) {}

  @override
  void setVolume(double v) {}

  @override
  void setMuted(bool m) {}
}

class ErrorReportingPcmSink extends RecordingPcmSink
    implements LiveAudioErrorSource {
  late final StreamController<Object> _errors =
      StreamController<Object>.broadcast(
        onListen: () => listenerCount++,
        onCancel: () => listenerCount--,
      );
  int listenerCount = 0;

  @override
  Object? latestError;

  @override
  Stream<Object> get errors => _errors.stream;

  void fail(Object error) {
    latestError = error;
    _errors.add(error);
  }

  @override
  Future<void> start({int sampleRateHz = 48000, int channels = 1}) async {
    latestError = null;
    await super.start(sampleRateHz: sampleRateHz, channels: channels);
  }
}

class StartFailingPcmSink extends RecordingPcmSink {
  Object? startError;

  @override
  Future<void> start({int sampleRateHz = 48000, int channels = 1}) async {
    final error = startError;
    if (error != null) throw error;
    await super.start(sampleRateHz: sampleRateHz, channels: channels);
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('音频 sink 接线', () {
    test('无实时错误接口的 PcmSink 仍完成 connect 与音频转发', () async {
      final sink = RecordingPcmSink();
      final client = FakeRtlTcpClient();
      final ctl = RadioController(sink: sink, clientFactory: () => client);

      await ctl.connect('host', 1234);
      expect(ctl.status, ConnectionStatus.connected);
      expect(sink.sampleRateHz, 48000);
      expect(sink.started, isTrue);

      client.emit(makeIqBlock(8192));
      // 让「IQ→解调→audioStream→sink」的微任务链跑完。
      await Future<void>.delayed(const Duration(milliseconds: 20));

      expect(sink.recorded, isNotEmpty);
      ctl.dispose();
      expect(sink.started, isFalse);
    });
  });

  group('实时音频失败', () {
    test('audio_stream onStreamFailed 进入独立音频错误态并通知', () async {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_audioChannel, (_) async => null);
      addTearDown(() {
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
            .setMockMethodCallHandler(_audioChannel, null);
      });
      final sink = PlatformPcmSink();
      final client = FakeRtlTcpClient();
      final ctl = RadioController(sink: sink, clientFactory: () => client);
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      var notifications = 0;
      ctl.addListener(() => notifications++);

      await _emitAudioStreamFailure(
        'AudioTrack write failed: -3',
        generation: 1,
      );
      await Future<void>.delayed(Duration.zero);

      expect(ctl.errorMessage, isNull);
      expect(sink.latestError, contains('AudioTrack write failed: -3'));
      expect(
        ctl.liveAudioErrorMessage,
        contains('AudioTrack write failed: -3'),
      );
      expect(notifications, 1);
      expect(ctl.status, ConnectionStatus.connected);
      expect(client.disconnectCalls, 0);

      client.fail(StateError('eof'));
      await Future<void>.delayed(Duration.zero);
      expect(ctl.errorMessage, contains('eof'));
      expect(ctl.liveAudioErrorMessage, isNull);
      expect(ctl.status, ConnectionStatus.reconnecting);
    });

    test('注入已失败 sink 时保留最近实时音频错误', () async {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_audioChannel, (_) async => null);
      addTearDown(() {
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
            .setMockMethodCallHandler(_audioChannel, null);
      });
      final sink = PlatformPcmSink();
      await sink.start();
      await _emitAudioStreamFailure('earlier stream failure', generation: 1);
      await Future<void>.delayed(Duration.zero);

      final ctl = RadioController(
        sink: sink,
        clientFactory: () => FakeRtlTcpClient(),
      );
      addTearDown(ctl.dispose);

      expect(ctl.errorMessage, isNull);
      expect(ctl.liveAudioErrorMessage, contains('earlier stream failure'));
    });

    test('sink.start 失败显示音频原因且保持 rtl_tcp 已连接', () async {
      final sink = StartFailingPcmSink()
        ..startError = StateError('AudioTrack init failed');
      final client = FakeRtlTcpClient();
      final ctl = RadioController(sink: sink, clientFactory: () => client);
      addTearDown(ctl.dispose);

      await ctl.connect('host', 1234);

      expect(ctl.status, ConnectionStatus.connected);
      expect(ctl.errorMessage, isNull);
      expect(ctl.liveAudioErrorMessage, contains('AudioTrack init failed'));
      expect(client.disconnectCalls, 0);
    });

    test('成功重连重新启动 sink 后清除实时音频错误', () {
      FakeAsync().run((async) {
        final sink = ErrorReportingPcmSink();
        final client = FakeRtlTcpClient();
        final ctl = RadioController(sink: sink, clientFactory: () => client);

        ctl.connect('host', 1234);
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.connected);

        sink.fail(StateError('AudioTrack write failed'));
        async.elapse(Duration.zero);
        expect(ctl.liveAudioErrorMessage, contains('AudioTrack write failed'));

        client.fail(StateError('eof'));
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.reconnecting);
        expect(ctl.errorMessage, contains('eof'));
        expect(ctl.liveAudioErrorMessage, isNull);

        sink.fail(StateError('late stream failure'));
        async.elapse(Duration.zero);
        expect(ctl.liveAudioErrorMessage, isNull);

        async.elapse(const Duration(seconds: 1));
        expect(ctl.status, ConnectionStatus.connected);
        expect(client.connectCalls, 2);
        expect(sink.started, isTrue);
        expect(ctl.liveAudioErrorMessage, isNull);
        expect(ctl.errorMessage, isNull);

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });

    test('disconnect 清除实时音频错误且忽略迟到 sink 错误', () async {
      final sink = ErrorReportingPcmSink();
      final ctl = RadioController(
        sink: sink,
        clientFactory: () => FakeRtlTcpClient(),
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);

      sink.fail(StateError('AudioTrack write failed'));
      await Future<void>.delayed(Duration.zero);
      expect(ctl.liveAudioErrorMessage, contains('AudioTrack write failed'));

      await ctl.disconnect();
      expect(ctl.status, ConnectionStatus.disconnected);
      expect(ctl.errorMessage, isNull);
      expect(ctl.liveAudioErrorMessage, isNull);

      sink.fail(StateError('late stream failure'));
      await Future<void>.delayed(Duration.zero);
      expect(ctl.liveAudioErrorMessage, isNull);
    });

    test('失败后成功重试启动清除实时音频错误', () async {
      final sink = StartFailingPcmSink()
        ..startError = StateError('AudioTrack init failed');
      final ctl = RadioController(
        sink: sink,
        clientFactory: () => FakeRtlTcpClient(),
      );
      addTearDown(ctl.dispose);

      await ctl.connect('host', 1234);
      expect(ctl.liveAudioErrorMessage, contains('AudioTrack init failed'));

      await ctl.disconnect();
      sink.startError = null;
      await ctl.connect('host', 1234);

      expect(ctl.status, ConnectionStatus.connected);
      expect(ctl.errorMessage, isNull);
      expect(ctl.liveAudioErrorMessage, isNull);
    });

    test('dispose 取消 sink 错误订阅且迟到事件不再改状态', () async {
      final sink = ErrorReportingPcmSink();
      final ctl = RadioController(
        sink: sink,
        clientFactory: () => FakeRtlTcpClient(),
      );
      expect(sink.listenerCount, 1);
      await ctl.connect('host', 1234);
      sink.fail(StateError('existing stream failure'));
      await Future<void>.delayed(Duration.zero);
      expect(ctl.liveAudioErrorMessage, contains('existing stream failure'));

      ctl.dispose();
      expect(ctl.liveAudioErrorMessage, isNull);
      await Future<void>.delayed(Duration.zero);
      expect(sink.listenerCount, 0);

      sink.fail(StateError('late stream failure'));
      await Future<void>.delayed(Duration.zero);
      expect(ctl.errorMessage, isNull);
      expect(ctl.liveAudioErrorMessage, isNull);
    });
  });

  group('音量 / 静音转发', () {
    test('setVolume/setMuted 同时更新控制器字段并转发 sink', () {
      final sink = RecordingPcmSink();
      final ctl = RadioController(
        sink: sink,
        clientFactory: () => FakeRtlTcpClient(),
      );

      ctl.setVolume(0.5);
      expect(ctl.volume, closeTo(0.5, 1e-9));
      expect(sink.volume, closeTo(0.5, 1e-9));

      ctl.setMuted(true);
      expect(ctl.muted, isTrue);
      expect(sink.muted, isTrue);

      // 越界 clamp 到 [0,1]。
      ctl.setVolume(2.0);
      expect(ctl.volume, 1.0);
      expect(sink.volume, 1.0);

      ctl.dispose();
    });
  });

  group('applySession 会话恢复', () {
    test('connect 前恢复 freq/mode/volume/muted', () async {
      final sink = RecordingPcmSink();
      final ctl = RadioController(
        sink: sink,
        clientFactory: () => FakeRtlTcpClient(),
      );

      await ctl.applySession(
        freqHz: 98_500_000,
        mode: DemodMode.wfm,
        volume: 0.3,
        muted: true,
      );

      expect(ctl.freqHz, 98_500_000);
      expect(ctl.mode, DemodMode.wfm);
      expect(ctl.volume, closeTo(0.3, 1e-9));
      expect(ctl.muted, isTrue);
      // 音量/静音也已转发 sink。
      expect(sink.volume, closeTo(0.3, 1e-9));
      expect(sink.muted, isTrue);

      ctl.dispose();
    });
  });

  group('增益写入真值', () {
    test('手动增益写入成功后才更新并通知', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      await ctl.setAutoGain(false);
      var notifications = 0;
      ctl.addListener(() => notifications++);

      final gate = Completer<void>();
      client.gainGate = gate;
      final writing = ctl.setGainDb(26.5);
      await Future<void>.delayed(Duration.zero);
      expect(ctl.gainDb, 20);
      expect(notifications, 0);
      expect(client.gainAttempts, [26.5]);

      gate.complete();
      await writing;
      expect(ctl.gainDb, 26.5);
      expect(client.appliedGainDb, 26.5);
      expect(notifications, 1);
    });

    test('手动增益写入失败保持旧值且不发出成功通知', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      await ctl.setAutoGain(false);
      final failure = StateError('gain write failed');
      client.gainError = failure;
      var notifications = 0;
      ctl.addListener(() => notifications++);

      await expectLater(ctl.setGainDb(26.5), throwsA(same(failure)));
      expect(ctl.gainDb, 20);
      expect(client.appliedGainDb, isNull);
      expect(notifications, 0);
    });

    test('自动增益下设置偏好手动增益不写硬件', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      var notifications = 0;
      ctl.addListener(() => notifications++);

      await ctl.setGainDb(18.5);
      expect(ctl.gainDb, 18.5);
      expect(client.gainAttempts, isEmpty);
      expect(notifications, 1);
    });

    test('重叠手动增益写入按请求顺序串行，较新值最终生效', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      await ctl.setAutoGain(false);
      client.gainAttempts.clear();
      client.controlOrder.clear();

      final gate = Completer<void>();
      client.gainGate = gate;
      final older = ctl.setGainDb(26);
      await Future<void>.delayed(Duration.zero);
      final newer = ctl.setGainDb(27);
      await Future<void>.delayed(Duration.zero);
      final attemptsWhileOlderGated = List<double>.of(client.gainAttempts);

      gate.complete();
      await Future.wait<void>([older, newer]);

      expect(attemptsWhileOlderGated, [26]);
      expect(client.gainAttempts, [26, 27]);
      expect(client.controlOrder, ['gain:26.0', 'gain:27.0']);
      expect(client.appliedGainDb, 27);
      expect(ctl.gainDb, 27);
    });

    test('断线后迟到的旧增益写入不得覆盖新会话', () async {
      final first = FakeRtlTcpClient();
      final newer = FakeRtlTcpClient();
      final clients = [first, newer];
      var nextClient = 0;
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => clients[nextClient++],
      );
      addTearDown(ctl.dispose);
      await ctl.connect('old-host', 1);
      await ctl.setAutoGain(false);

      final gate = Completer<void>();
      first.gainGate = gate;
      final staleWriting = ctl.setGainDb(30);
      await Future<void>.delayed(Duration.zero);
      await ctl.disconnect();
      await ctl.connect('new-host', 2);
      await ctl.setGainDb(25);
      var notifications = 0;
      ctl.addListener(() => notifications++);

      gate.complete();
      await expectLater(staleWriting, throwsCancelledControl());
      expect(ctl.gainDb, 25);
      expect(newer.appliedGainDb, 25);
      expect(notifications, 0);
    });
  });

  group('自动增益写入真值', () {
    test('自动增益两级事务与采样率变更串行且不交错', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
        sampleRateOptionsHz: const [2.048e6, 1.024e6],
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      client.gainModeAttempts.clear();
      client.agcAttempts.clear();
      client.sampleRateAttempts.clear();
      client.controlOrder.clear();

      final gate = Completer<void>();
      client.agcGate = gate;
      final toggling = ctl.setAutoGain(false);
      await Future<void>.delayed(Duration.zero);
      final changingRate = ctl.setSampleRateHz(1.024e6);
      await Future<void>.delayed(Duration.zero);
      final rateAttemptsWhileAgcGated = List<int>.of(client.sampleRateAttempts);

      gate.complete();
      await Future.wait<void>([toggling, changingRate]);

      expect(rateAttemptsWhileAgcGated, isEmpty);
      expect(client.controlOrder, [
        'gainMode:false',
        'agc:false',
        'sampleRate:1024000',
      ]);
      expect(client.appliedGainMode, isFalse);
      expect(client.appliedAgcMode, isFalse);
      expect(client.appliedSampleRateHz, 1024000);
      expect(ctl.autoGain, isFalse);
      expect(ctl.sampleRateHz, 1.024e6);
    });

    test('调谐器与芯片 AGC 均成功后才更新并通知', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      client.gainModeAttempts.clear();
      client.agcAttempts.clear();
      var notifications = 0;
      ctl.addListener(() => notifications++);

      final gate = Completer<void>();
      client.agcGate = gate;
      final writing = ctl.setAutoGain(false);
      await Future<void>.delayed(Duration.zero);
      expect(ctl.autoGain, isTrue);
      expect(notifications, 0);
      expect(client.gainModeAttempts, [false]);
      expect(client.agcAttempts, [false]);
      expect(client.appliedGainMode, isFalse);
      expect(client.appliedAgcMode, isTrue);

      gate.complete();
      await writing;
      expect(ctl.autoGain, isFalse);
      expect(client.appliedAgcMode, isFalse);
      expect(notifications, 1);
    });

    test('芯片 AGC 第二步失败时回滚两级并保持旧自动增益', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      client.gainModeAttempts.clear();
      client.agcAttempts.clear();
      client.agcErrors.add(StateError('agc write failed'));
      var notifications = 0;
      ctl.addListener(() => notifications++);

      await expectLater(
        ctl.setAutoGain(false),
        throwsA(
          isA<StateError>().having(
            (StateError e) => e.message,
            'message',
            allOf(
              contains('芯片 AGC'),
              contains('agc write failed'),
              contains('已回滚'),
            ),
          ),
        ),
      );
      expect(ctl.autoGain, isTrue);
      expect(notifications, 0);
      expect(client.gainModeAttempts, [false, true]);
      expect(client.agcAttempts, [false, true]);
      expect(client.appliedGainMode, isTrue);
      expect(client.appliedAgcMode, isTrue);
    });

    test('芯片 AGC 与回滚均失败时错误包含所有失败', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      client.gainModeAttempts.clear();
      client.agcAttempts.clear();
      client.agcErrors.addAll([
        StateError('agc write failed'),
        StateError('agc rollback failed'),
      ]);
      client.gainModeErrors.addAll([
        null,
        StateError('gain-mode rollback failed'),
      ]);
      var notifications = 0;
      ctl.addListener(() => notifications++);

      await expectLater(
        ctl.setAutoGain(false),
        throwsA(
          isA<StateError>().having(
            (StateError e) => e.message,
            'message',
            allOf(
              contains('agc write failed'),
              contains('gain-mode rollback failed'),
              contains('agc rollback failed'),
            ),
          ),
        ),
      );
      expect(ctl.autoGain, isTrue);
      expect(notifications, 0);
      expect(client.gainModeAttempts, [false, true]);
      expect(client.agcAttempts, [false, true]);
      expect(client.appliedGainMode, isFalse);
      expect(client.appliedAgcMode, isTrue);
    });

    test('调谐器模式第一步失败时不写芯片 AGC 或通知成功', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      client.gainModeAttempts.clear();
      client.agcAttempts.clear();
      final failure = StateError('gain-mode write failed');
      client.gainModeErrors.add(failure);
      var notifications = 0;
      ctl.addListener(() => notifications++);

      await expectLater(ctl.setAutoGain(false), throwsA(same(failure)));
      expect(ctl.autoGain, isTrue);
      expect(notifications, 0);
      expect(client.gainModeAttempts, [false]);
      expect(client.agcAttempts, isEmpty);
      expect(client.appliedGainMode, isTrue);
      expect(client.appliedAgcMode, isTrue);
    });

    test('旧自动增益事务失败后不得在新会话上执行回滚', () async {
      final first = FakeRtlTcpClient();
      final newer = FakeRtlTcpClient();
      final clients = [first, newer];
      var nextClient = 0;
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => clients[nextClient++],
      );
      addTearDown(ctl.dispose);
      await ctl.connect('old-host', 1);
      first.gainModeAttempts.clear();
      first.agcAttempts.clear();

      final gate = Completer<void>();
      first.agcGate = gate;
      first.agcErrors.add(StateError('late agc failure'));
      final staleWriting = ctl.setAutoGain(false);
      await Future<void>.delayed(Duration.zero);
      await ctl.disconnect();
      await ctl.connect('new-host', 2);
      await ctl.setAutoGain(true);

      gate.complete();
      await expectLater(staleWriting, throwsCancelledControl());
      expect(first.gainModeAttempts, [false]);
      expect(first.agcAttempts, [false]);
      expect(newer.appliedGainMode, isTrue);
      expect(newer.appliedAgcMode, isTrue);
      expect(ctl.autoGain, isTrue);
    });

    test('断线后迟到的旧自动增益写入不得覆盖新会话', () async {
      final first = FakeRtlTcpClient();
      final newer = FakeRtlTcpClient();
      final clients = [first, newer];
      var nextClient = 0;
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => clients[nextClient++],
      );
      addTearDown(ctl.dispose);
      await ctl.connect('old-host', 1);

      final gate = Completer<void>();
      first.agcGate = gate;
      final staleWriting = ctl.setAutoGain(false);
      await Future<void>.delayed(Duration.zero);
      await ctl.disconnect();
      await ctl.connect('new-host', 2);
      await ctl.setAutoGain(true);
      var notifications = 0;
      ctl.addListener(() => notifications++);

      gate.complete();
      await expectLater(staleWriting, throwsCancelledControl());
      expect(ctl.autoGain, isTrue);
      expect(first.appliedAgcMode, isFalse);
      expect(newer.appliedAgcMode, isTrue);
      expect(notifications, 0);
    });
  });

  group('采样率写入真值', () {
    test('采样率写入成功后才更新、重建解调并通知', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
        sampleRateOptionsHz: const [2.048e6, 1.024e6],
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      client.sampleRateAttempts.clear();
      final frames = <Float32List>[];
      final audioSub = ctl.audioStream.listen(frames.add);
      addTearDown(audioSub.cancel);
      client.emit(makeIqBlock(8192));
      await Future<void>.delayed(Duration.zero);
      expect(frames, hasLength(1));
      final oldAudioLength = frames.single.length;
      expect(oldAudioLength, 205);
      var notifications = 0;
      ctl.addListener(() => notifications++);

      final gate = Completer<void>();
      client.sampleRateGate = gate;
      final writing = ctl.setSampleRateHz(1.024e6);
      await Future<void>.delayed(Duration.zero);
      expect(ctl.sampleRateHz, 2.048e6);
      expect(notifications, 0);
      expect(client.sampleRateAttempts, [1024000]);

      frames.clear();
      client.emit(makeIqBlock(8192));
      await Future<void>.delayed(Duration.zero);
      expect(frames.single.length, oldAudioLength);

      gate.complete();
      await writing;
      expect(ctl.sampleRateHz, 1.024e6);
      expect(client.appliedSampleRateHz, 1024000);
      expect(notifications, 1);

      frames.clear();
      client.emit(makeIqBlock(8192));
      await Future<void>.delayed(Duration.zero);
      expect(frames.single.length, oldAudioLength * 2);
    });

    test('采样率写入失败保持旧采样率与解调状态', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
        sampleRateOptionsHz: const [2.048e6, 1.024e6],
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      client.sampleRateAttempts.clear();
      final frames = <Float32List>[];
      final audioSub = ctl.audioStream.listen(frames.add);
      addTearDown(audioSub.cancel);
      client.emit(makeIqBlock(8192));
      await Future<void>.delayed(Duration.zero);
      final oldAudioLength = frames.single.length;
      final failure = StateError('sample-rate write failed');
      client.sampleRateError = failure;
      var notifications = 0;
      ctl.addListener(() => notifications++);

      await expectLater(ctl.setSampleRateHz(1.024e6), throwsA(same(failure)));
      expect(ctl.sampleRateHz, 2.048e6);
      expect(client.appliedSampleRateHz, 2048000);
      expect(notifications, 0);

      frames.clear();
      client.emit(makeIqBlock(8192));
      await Future<void>.delayed(Duration.zero);
      expect(frames.single.length, oldAudioLength);
    });

    test('断连使在途和排队采样率失效且不得覆盖新会话解调', () async {
      final first = FakeRtlTcpClient();
      final newer = FakeRtlTcpClient();
      final clients = [first, newer];
      var nextClient = 0;
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => clients[nextClient++],
        sampleRateOptionsHz: const [2.048e6, 1.024e6],
      );
      addTearDown(ctl.dispose);
      final frames = <Float32List>[];
      final audioSub = ctl.audioStream.listen(frames.add);
      addTearDown(audioSub.cancel);
      await ctl.connect('old-host', 1);
      first.emit(makeIqBlock(8192));
      await Future<void>.delayed(Duration.zero);
      final oldAudioLength = frames.single.length;
      first.sampleRateAttempts.clear();

      final gate = Completer<void>();
      first.sampleRateGate = gate;
      final staleWriting = ctl.setSampleRateHz(1.024e6);
      final staleQueued = ctl.setSampleRateHz(2.048e6);
      final staleQueuedResult = expectLater(
        staleQueued,
        throwsCancelledControl(),
      );
      await Future<void>.delayed(Duration.zero);
      await ctl.disconnect();
      await ctl.connect('new-host', 2);
      // 新会话不得等待旧客户端那个永不释放的写入门。
      await ctl.setSampleRateHz(2.048e6);
      var notifications = 0;
      ctl.addListener(() => notifications++);

      gate.complete();
      await Future.wait<void>([
        expectLater(staleWriting, throwsCancelledControl()),
        staleQueuedResult,
      ]);
      expect(ctl.sampleRateHz, 2.048e6);
      expect(first.sampleRateAttempts, [1024000]);
      expect(newer.appliedSampleRateHz, 2048000);
      expect(notifications, 0);

      frames.clear();
      newer.emit(makeIqBlock(8192));
      await Future<void>.delayed(Duration.zero);
      expect(frames.single.length, oldAudioLength);
    });

    test('后端未报告采样率档位时仍拒绝设置', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      client.sampleRateAttempts.clear();

      await expectLater(
        ctl.setSampleRateHz(1.024e6),
        throwsA(isA<StateError>()),
      );
      expect(ctl.sampleRateHz, 2.048e6);
      expect(client.sampleRateAttempts, isEmpty);
    });
  });

  group('调谐真值', () {
    test('发送成功后才更新显示频率', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      client.frequencyAttempts.clear();
      client.tunedHz.clear();

      final gate = Completer<void>();
      client.frequencyGate = gate;
      final tuning = ctl.setFrequencyHz(145000000);
      await Future<void>.delayed(Duration.zero);
      expect(ctl.freqHz, 144000000);

      gate.complete();
      await tuning;
      expect(ctl.freqHz, 145000000);
      expect(client.tunedHz, [145000000]);
    });

    test('调谐与增益/自动增益共享串行链且不交错', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      await ctl.setAutoGain(false);
      client.frequencyAttempts.clear();
      client.gainAttempts.clear();
      client.gainModeAttempts.clear();
      client.agcAttempts.clear();
      client.controlOrder.clear();

      final gainGate = Completer<void>();
      client.gainGate = gainGate;
      final changingGain = ctl.setGainDb(26);
      await Future<void>.delayed(Duration.zero);
      expect(client.gainAttempts, [26]);

      final frequencyGate = Completer<void>();
      client.frequencyGate = frequencyGate;
      final tuning = ctl.setFrequencyHz(145000000);
      await Future<void>.delayed(Duration.zero);
      expect(client.frequencyAttempts, isEmpty);

      gainGate.complete();
      await changingGain;
      await Future<void>.delayed(Duration.zero);
      expect(client.frequencyAttempts, [145000000]);
      expect(ctl.freqHz, 144000000);

      final togglingAgc = ctl.setAutoGain(true);
      await Future<void>.delayed(Duration.zero);
      expect(client.gainModeAttempts, isEmpty);
      expect(client.agcAttempts, isEmpty);

      frequencyGate.complete();
      await Future.wait<void>([tuning, togglingAgc]);

      expect(client.controlOrder, [
        'gain:26.0',
        'frequency:145000000',
        'gainMode:true',
        'agc:true',
      ]);
      expect(client.appliedGainDb, 26);
      expect(client.tunedHz.last, 145000000);
      expect(ctl.freqHz, 145000000);
      expect(ctl.autoGain, isTrue);
    });

    test('重连后迟到的旧调谐成功不得覆盖新会话频率', () async {
      final first = FakeRtlTcpClient();
      final newer = FakeRtlTcpClient();
      final clients = [first, newer];
      var nextClient = 0;
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => clients[nextClient++],
      );
      addTearDown(ctl.dispose);
      await ctl.connect('old-host', 1);
      first.frequencyAttempts.clear();
      first.tunedHz.clear();

      final gate = Completer<void>();
      first.frequencyGate = gate;
      final staleTuning = ctl.setFrequencyHz(145000000);
      final staleResult = expectLater(staleTuning, throwsCancelledControl());
      await Future<void>.delayed(Duration.zero);
      expect(first.frequencyAttempts, [145000000]);
      expect(ctl.freqHz, 144000000);

      await ctl.disconnect();
      await ctl.connect('new-host', 2);
      await ctl.setFrequencyHz(146000000);
      expect(ctl.freqHz, 146000000);
      var notifications = 0;
      ctl.addListener(() => notifications++);

      gate.complete();
      await staleResult;
      expect(first.tunedHz, [145000000]);
      expect(newer.tunedHz.last, 146000000);
      expect(ctl.freqHz, 146000000);
      expect(notifications, 0);
    });

    test('发送失败时 freqHz 保持旧值并传播异常', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      client.frequencyAttempts.clear();
      client.tunedHz.clear();
      client.failNextFrequency = true;

      await expectLater(ctl.setFrequencyHz(145000000), throwsStateError);
      expect(ctl.freqHz, 144000000);
      expect(client.tunedHz, isEmpty);
    });

    test('未连接或断开后调谐不假成功', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);

      await expectLater(ctl.setFrequencyHz(145000000), throwsStateError);
      expect(ctl.freqHz, 144000000);

      await ctl.connect('host', 1234);
      await ctl.disconnect();
      await expectLater(ctl.setFrequencyHz(145500000), throwsStateError);
      expect(ctl.freqHz, 144000000);
    });

    test('扫描调谐失败即中止，不把失败频点写成显示真值', () async {
      final client = FakeRtlTcpClient();
      final ctl = RadioController(
        sink: RecordingPcmSink(),
        clientFactory: () => client,
      );
      addTearDown(ctl.dispose);
      await ctl.connect('host', 1234);
      client.frequencyAttempts.clear();
      client.tunedHz.clear();
      client.frequencyError = StateError('write failed');

      await expectLater(
        ctl.startScan(
          startHz: 145000000,
          endHz: 145200000,
          stepHz: 100000,
          thresholdDbfs: -80,
          dwellMs: 0,
        ),
        throwsStateError,
      );
      expect(client.frequencyAttempts, [145000000]);
      expect(client.tunedHz, isEmpty);
      expect(ctl.freqHz, 144000000);
      expect(ctl.scanning, isFalse);
      expect(ctl.scanHz, isNull);
    });
  });

  group('自动重连状态机', () {
    test('connected → 断流 → reconnecting → 退避后自动回 connected', () {
      FakeAsync().run((async) {
        final sink = RecordingPcmSink();
        final client = FakeRtlTcpClient();
        final ctl = RadioController(sink: sink, clientFactory: () => client);
        final statuses = <ConnectionStatus>[];
        ctl.addListener(() => statuses.add(ctl.status));

        // 首次连接成功。
        ctl.connect('host', 1234);
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.connected);
        expect(client.connectCalls, 1);

        // 喂一段 IQ，解调产出音频并喂入 sink。
        client.emit(makeIqBlock(4096));
        async.elapse(Duration.zero);
        expect(sink.recorded, isNotEmpty);

        // 传输中断 → 进入重连。
        client.fail(StateError('eof'));
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.reconnecting);
        expect(ctl.errorMessage, contains('eof'));

        // 退避 1s 未到：保持重连，不发起新 connect。
        async.elapse(const Duration(milliseconds: 900));
        expect(ctl.status, ConnectionStatus.reconnecting);
        expect(client.connectCalls, 1);

        // 跨过 1s 退避：自动重连并回到 connected。
        async.elapse(const Duration(milliseconds: 200));
        expect(ctl.status, ConnectionStatus.connected);
        expect(client.connectCalls, 2);

        expect(
          statuses,
          containsAllInOrder(<ConnectionStatus>[
            ConnectionStatus.connected,
            ConnectionStatus.reconnecting,
            ConnectionStatus.connected,
          ]),
        );

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });

    test('指数退避：1s→2s→4s，封顶 15s', () {
      FakeAsync().run((async) {
        // 让每次 connect 都失败，观测退避间隔。
        final client = FakeRtlTcpClient(onConnect: () => false);
        final ctl = RadioController(
          sink: RecordingPcmSink(),
          clientFactory: () => client,
        );

        ctl.connect('host', 1234); // 首次失败 → 第 1 次退避 1s。
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.reconnecting);
        expect(client.connectCalls, 1); // 仅首次尝试。

        // 1s 后第 2 次 connect（仍失败）→ 退避 2s。
        async.elapse(const Duration(seconds: 1));
        expect(client.connectCalls, 2);
        expect(ctl.status, ConnectionStatus.reconnecting);

        // 2s 未到（再走 1s 仍不够 2s）：不发起第 3 次。
        async.elapse(const Duration(seconds: 1));
        expect(client.connectCalls, 2);

        // 走完 2s：第 3 次 connect → 退避 4s。
        async.elapse(const Duration(seconds: 1));
        expect(client.connectCalls, 3);

        // 4s 内不发起第 4 次。
        async.elapse(const Duration(seconds: 3));
        expect(client.connectCalls, 3);

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });

    test('重连调谐期间 disconnect：迟到的成功不得覆盖 disconnected', () {
      FakeAsync().run((async) {
        final first = FakeRtlTcpClient();
        final reconnecting = FakeRtlTcpClient();
        final clients = [first, reconnecting];
        var nextClient = 0;
        final ctl = RadioController(
          sink: RecordingPcmSink(),
          clientFactory: () => clients[nextClient++],
        );
        final statuses = <ConnectionStatus>[];
        ctl.addListener(() => statuses.add(ctl.status));

        ctl.connect('host', 1234);
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.connected);

        first.fail(StateError('eof'));
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.reconnecting);

        final frequencyGate = Completer<void>();
        reconnecting.frequencyGate = frequencyGate;
        async.elapse(const Duration(seconds: 1));
        expect(reconnecting.frequencyAttempts, [144000000]);
        expect(ctl.status, ConnectionStatus.connecting);

        ctl.disconnect();
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.disconnected);
        final statusCountAfterDisconnect = statuses.length;

        frequencyGate.complete();
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.disconnected);
        expect(statuses.length, statusCountAfterDisconnect);
        expect(reconnecting.disconnectCalls, 1);

        // 迟到的看门狗也不得在断开后重新发起重连。
        async.elapse(const Duration(seconds: 30));
        expect(ctl.status, ConnectionStatus.disconnected);
        expect(reconnecting.connectCalls, 1);

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });

    test('重连调谐期间 disconnect：迟到的失败不得重新进入 reconnecting', () {
      FakeAsync().run((async) {
        final first = FakeRtlTcpClient();
        final reconnecting = FakeRtlTcpClient();
        final clients = [first, reconnecting];
        var nextClient = 0;
        final ctl = RadioController(
          sink: RecordingPcmSink(),
          clientFactory: () => clients[nextClient++],
        );
        final statuses = <ConnectionStatus>[];
        ctl.addListener(() => statuses.add(ctl.status));

        ctl.connect('host', 1234);
        async.elapse(Duration.zero);
        first.fail(StateError('eof'));
        async.elapse(Duration.zero);

        final frequencyGate = Completer<void>();
        reconnecting.frequencyGate = frequencyGate;
        async.elapse(const Duration(seconds: 1));
        expect(ctl.status, ConnectionStatus.connecting);

        ctl.disconnect();
        async.elapse(Duration.zero);
        final statusCountAfterDisconnect = statuses.length;
        reconnecting.frequencyError = StateError('late write failed');
        frequencyGate.complete();
        async.elapse(Duration.zero);

        expect(ctl.status, ConnectionStatus.disconnected);
        expect(statuses.length, statusCountAfterDisconnect);
        expect(reconnecting.disconnectCalls, 1);
        async.elapse(const Duration(seconds: 30));
        expect(ctl.status, ConnectionStatus.disconnected);
        expect(reconnecting.connectCalls, 1);

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });

    test('旧重连迟到不得覆盖已建立的新用户会话', () {
      FakeAsync().run((async) {
        final first = FakeRtlTcpClient();
        final stale = FakeRtlTcpClient();
        final newer = FakeRtlTcpClient();
        final clients = [first, stale, newer];
        var nextClient = 0;
        final ctl = RadioController(
          sink: RecordingPcmSink(),
          clientFactory: () => clients[nextClient++],
        );
        final statuses = <ConnectionStatus>[];
        ctl.addListener(() => statuses.add(ctl.status));

        ctl.connect('old-host', 1);
        async.elapse(Duration.zero);
        first.fail(StateError('eof'));
        async.elapse(Duration.zero);
        final frequencyGate = Completer<void>();
        stale.frequencyGate = frequencyGate;
        async.elapse(const Duration(seconds: 1));
        expect(ctl.status, ConnectionStatus.connecting);

        ctl.disconnect();
        async.elapse(Duration.zero);
        ctl.connect('new-host', 2);
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.connected);
        final statusCountAfterNewConnect = statuses.length;

        frequencyGate.complete();
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.connected);
        expect(statuses.length, statusCountAfterNewConnect);
        expect(stale.disconnectCalls, 1);
        expect(newer.disconnectCalls, 0);
        expect(newer.connectCalls, 1);
        // 新会话仍由真实 token 接管，旧客户端迟到 IQ 不得写入。
        newer.emit(makeIqBlock(4096));
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.connected);

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });

    test('主动 disconnect() 后不再自动重连', () {
      FakeAsync().run((async) {
        final client = FakeRtlTcpClient();
        final ctl = RadioController(
          sink: RecordingPcmSink(),
          clientFactory: () => client,
        );

        ctl.connect('host', 1234);
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.connected);
        expect(client.connectCalls, 1);

        // 断流 → 已挂好 1s 重连定时器。
        client.fail(StateError('eof'));
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.reconnecting);

        // 用户主动断开。
        ctl.disconnect();
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.disconnected);

        // 时间大幅流逝，不再重连。
        async.elapse(const Duration(seconds: 30));
        expect(ctl.status, ConnectionStatus.disconnected);
        expect(client.connectCalls, 1);

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });
  });

  group('自动重连状态机', () {
    test('回前台 retryReconnectNow：取消退避等待立即重试；已连接时为空操作', () {
      FakeAsync().run((async) {
        var allowConnect = false;
        final client = FakeRtlTcpClient(onConnect: () => allowConnect);
        final ctl = RadioController(sink: RecordingPcmSink(), clientFactory: () => client);

        ctl.connect('host', 1234); // 失败 → 退避 1s
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.reconnecting);
        expect(client.connectCalls, 1);

        // 不等 1s 退避，立即重试成功。
        allowConnect = true;
        ctl.retryReconnectNow();
        async.elapse(Duration.zero);
        expect(client.connectCalls, 2);
        expect(ctl.status, ConnectionStatus.connected);

        // 已连接时调用是空操作。
        ctl.retryReconnectNow();
        async.elapse(Duration.zero);
        expect(client.connectCalls, 2);

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });

    test('retryReconnectNow：用户主动断开后不重试', () {
      FakeAsync().run((async) {
        final client = FakeRtlTcpClient(onConnect: () => false);
        final ctl = RadioController(sink: RecordingPcmSink(), clientFactory: () => client);
        ctl.connect('host', 1234);
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.reconnecting);
        ctl.disconnect();
        async.elapse(Duration.zero);
        final int calls = client.connectCalls;
        ctl.retryReconnectNow();
        async.elapse(const Duration(seconds: 30));
        expect(client.connectCalls, calls);
        expect(ctl.status, ConnectionStatus.disconnected);
        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });
  });

  group('disconnect/connect sink 生命周期', () {
    test(
      'connected reconnect during gated sink dispose is not dropped',
      () async {
        final sink = GatedDisposePcmSink();
        final first = FakeRtlTcpClient();
        final newer = FakeRtlTcpClient();
        final clients = [first, newer];
        var nextClient = 0;
        final ctl = RadioController(
          sink: sink,
          clientFactory: () => clients[nextClient++],
        );

        await ctl.connect('old-host', 1);
        expect(ctl.status, ConnectionStatus.connected);

        final disconnecting = ctl.disconnect();
        await sink.disposeEntered.future;
        final reconnecting = ctl.connect('new-host', 2);
        sink.disposeRelease.complete();
        await disconnecting;
        await reconnecting;

        expect(ctl.status, ConnectionStatus.connected);
        expect(newer.connectCalls, 1);
        expect(newer.status, ConnectionStatus.connected);
        expect(newer.disconnectCalls, 0);
        expect(first.disconnectCalls, 1);
        expect(sink.overlapDetected, isFalse);
        expect(sink.started, isTrue);
        expect(sink.events, <String>[
          'start:1',
          'dispose:1:enter',
          'dispose:1:exit',
          'start:2',
        ]);

        ctl.dispose();
      },
    );

    test('dispose 等待期间的新连接在 dispose 后启动且不被旧清理拆除', () {
      FakeAsync().run((async) {
        final sink = GatedDisposePcmSink();
        final first = FakeRtlTcpClient();
        final newer = FakeRtlTcpClient();
        final clients = [first, newer];
        var nextClient = 0;
        final ctl = RadioController(
          sink: sink,
          clientFactory: () => clients[nextClient++],
        );
        final statuses = <ConnectionStatus>[];
        ctl.addListener(() => statuses.add(ctl.status));

        ctl.connect('old-host', 1);
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.connected);
        expect(sink.started, isTrue);

        first.fail(StateError('eof'));
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.reconnecting);

        ctl.disconnect();
        async.elapse(Duration.zero);
        expect(sink.disposeCalls, 1);
        expect(sink.disposeEntered.isCompleted, isTrue);

        ctl.connect('new-host', 2);
        async.elapse(Duration.zero);
        // 新会话已完成网络握手与调谐，正在排队等待共享 sink.start。
        expect(newer.connectCalls, 1);
        expect(newer.tunedHz, [144000000]);
        expect(sink.startCalls, 1);
        expect(ctl.status, ConnectionStatus.connecting);

        sink.disposeRelease.complete();
        async.elapse(Duration.zero);

        expect(ctl.status, ConnectionStatus.connected);
        expect(newer.disconnectCalls, 0);
        expect(newer.status, ConnectionStatus.connected);
        expect(first.disconnectCalls, 1);
        expect(sink.overlapDetected, isFalse);
        expect(sink.started, isTrue);
        expect(sink.events, <String>[
          'start:1',
          'dispose:1:enter',
          'dispose:1:exit',
          'start:2',
        ]);
        final statusCountAfterConnect = statuses.length;
        newer.emit(makeIqBlock(4096));
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.connected);
        expect(
          statuses.skip(statusCountAfterConnect),
          everyElement(ConnectionStatus.connected),
        );

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });

    test('无重叠 disconnect 仍释放 sink、客户端并保持 disconnected', () {
      FakeAsync().run((async) {
        final sink = GatedDisposePcmSink();
        sink.disposeRelease.complete();
        final client = FakeRtlTcpClient();
        final ctl = RadioController(sink: sink, clientFactory: () => client);

        ctl.connect('host', 1234);
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.connected);

        ctl.disconnect();
        async.elapse(Duration.zero);

        expect(ctl.status, ConnectionStatus.disconnected);
        expect(client.disconnectCalls, 1);
        expect(client.status, ConnectionStatus.disconnected);
        expect(sink.disposeCalls, 1);
        expect(sink.started, isFalse);
        expect(sink.events, <String>[
          'start:1',
          'dispose:1:enter',
          'dispose:1:exit',
        ]);

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });

    test('无重叠 disconnect 的 sink dispose 失败仍清理并传播错误', () async {
      final sink = GatedDisposePcmSink();
      sink.disposeRelease.complete();
      final failure = StateError('dispose failed');
      sink.disposeError = failure;
      final first = FakeRtlTcpClient();
      final recovered = FakeRtlTcpClient();
      final clients = [first, recovered];
      var nextClient = 0;
      final ctl = RadioController(
        sink: sink,
        clientFactory: () => clients[nextClient++],
      );

      await ctl.connect('host', 1234);
      await expectLater(ctl.disconnect(), throwsA(same(failure)));

      expect(ctl.status, ConnectionStatus.disconnected);
      expect(first.disconnectCalls, 1);
      expect(first.status, ConnectionStatus.disconnected);
      expect(sink.started, isFalse);

      sink.disposeError = null;
      await ctl.connect('host-again', 1234);
      expect(ctl.status, ConnectionStatus.connected);
      expect(recovered.status, ConnectionStatus.connected);

      ctl.dispose();
    });

    test('dispose 抛错不阻塞已排队的新连接 sink.start', () {
      FakeAsync().run((async) {
        final sink = GatedDisposePcmSink();
        final first = FakeRtlTcpClient();
        final newer = FakeRtlTcpClient();
        final clients = [first, newer];
        var nextClient = 0;
        final ctl = RadioController(
          sink: sink,
          clientFactory: () => clients[nextClient++],
        );

        ctl.connect('old-host', 1);
        async.elapse(Duration.zero);
        first.fail(StateError('eof'));
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.reconnecting);
        final failure = StateError('dispose failed');
        sink.disposeError = failure;
        Object? disconnectError;
        final disconnecting = ctl.disconnect();
        unawaited(
          disconnecting.catchError((Object error) {
            disconnectError = error;
          }),
        );
        async.elapse(Duration.zero);
        expect(sink.disposeEntered.isCompleted, isTrue);

        ctl.connect('new-host', 2);
        async.elapse(Duration.zero);
        expect(newer.tunedHz, [144000000]);
        expect(sink.startCalls, 1);

        sink.disposeRelease.complete();
        async.elapse(Duration.zero);

        expect(disconnectError, same(failure));
        expect(ctl.status, ConnectionStatus.connected);
        expect(sink.startCalls, 2);
        expect(sink.started, isTrue);
        expect(newer.disconnectCalls, 0);
        expect(sink.events, <String>[
          'start:1',
          'dispose:1:enter',
          'dispose:1:exit',
          'start:2',
        ]);

        sink.disposeError = null;
        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });
  });

  group('IQ 看门狗', () {
    test('无 IQ 时 10 秒内仍 connected，到期重连并按退避恢复', () {
      FakeAsync().run((async) {
        final client = FakeRtlTcpClient();
        final ctl = RadioController(
          sink: RecordingPcmSink(),
          clientFactory: () => client,
        );

        ctl.connect('host', 1234);
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.connected);

        async.elapse(const Duration(milliseconds: 9999));
        expect(ctl.status, ConnectionStatus.connected);
        expect(client.connectCalls, 1);

        async.elapse(const Duration(milliseconds: 1));
        expect(ctl.status, ConnectionStatus.reconnecting);
        expect(ctl.errorMessage, contains('10 秒未收到 IQ 数据'));
        expect(client.connectCalls, 1);

        async.elapse(const Duration(milliseconds: 999));
        expect(ctl.status, ConnectionStatus.reconnecting);
        expect(client.connectCalls, 1);

        async.elapse(const Duration(milliseconds: 1));
        expect(ctl.status, ConnectionStatus.connected);
        expect(client.connectCalls, 2);

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });

    test('收到一段 IQ 后从该帧重新计时，静默 10 秒仍会重连', () {
      FakeAsync().run((async) {
        final client = FakeRtlTcpClient();
        final ctl = RadioController(
          sink: RecordingPcmSink(),
          clientFactory: () => client,
        );

        ctl.connect('host', 1234);
        async.elapse(Duration.zero);
        async.elapse(const Duration(seconds: 5));
        client.emit(makeIqBlock(4096));
        async.elapse(Duration.zero);

        async.elapse(const Duration(milliseconds: 9999));
        expect(ctl.status, ConnectionStatus.connected);

        async.elapse(const Duration(milliseconds: 1));
        expect(ctl.status, ConnectionStatus.reconnecting);
        expect(ctl.errorMessage, contains('10 秒未收到 IQ 数据'));

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });

    test('持续收到 IQ 时超过 10 秒仍保持 connected', () {
      FakeAsync().run((async) {
        final client = FakeRtlTcpClient();
        final ctl = RadioController(
          sink: RecordingPcmSink(),
          clientFactory: () => client,
        );

        ctl.connect('host', 1234);
        async.elapse(Duration.zero);
        for (var n = 0; n < 6; n++) {
          client.emit(makeIqBlock(4096));
          async.elapse(const Duration(seconds: 2));
        }

        expect(ctl.status, ConnectionStatus.connected);
        expect(ctl.errorMessage, isNull);
        expect(client.connectCalls, 1);

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });

    test('用户 disconnect 取消 IQ 看门狗，不再自动重连', () {
      FakeAsync().run((async) {
        final client = FakeRtlTcpClient();
        final ctl = RadioController(
          sink: RecordingPcmSink(),
          clientFactory: () => client,
        );

        ctl.connect('host', 1234);
        async.elapse(Duration.zero);
        async.elapse(const Duration(seconds: 5));
        ctl.disconnect();
        async.elapse(Duration.zero);
        expect(ctl.status, ConnectionStatus.disconnected);

        async.elapse(const Duration(seconds: 30));
        expect(ctl.status, ConnectionStatus.disconnected);
        expect(client.connectCalls, 1);

        ctl.dispose();
        async.elapse(Duration.zero);
      });
    });
  });
}
