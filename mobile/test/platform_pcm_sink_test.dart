import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/audio/platform_pcm_sink.dart';

const _audioChannel = MethodChannel('mbdsdr/audio');
const _streamChannel = MethodChannel('mbdsdr/audio_stream');

Future<void> _emitNativeCall(MethodChannel channel, MethodCall call) {
  return TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
      .handlePlatformMessage(
        channel.name,
        const StandardMethodCodec().encodeMethodCall(call),
        (_) {},
      );
}

int _startGeneration(MethodCall call) {
  final arguments = call.arguments as Map<Object?, Object?>;
  return arguments['streamGeneration'] as int;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('onStreamFailed 当前代广播原因并保留最近一次错误', () async {
    final calls = <MethodCall>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_audioChannel, (call) async {
          calls.add(call);
          return null;
        });
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_audioChannel, null);
    });
    final sink = PlatformPcmSink();
    final firstErrors = <Object>[];
    final secondErrors = <Object>[];
    final firstSub = sink.errors.listen(firstErrors.add);
    final secondSub = sink.errors.listen(secondErrors.add);
    addTearDown(firstSub.cancel);
    addTearDown(secondSub.cancel);
    addTearDown(sink.dispose);

    expect(sink.errors.isBroadcast, isTrue);
    expect(sink.latestError, isNull);
    await sink.start();
    final generation = _startGeneration(calls.single);

    await _emitNativeCall(
      _streamChannel,
      MethodCall('onStreamFailed', {
        'streamGeneration': generation,
        'reason': 'AudioTrack write failed',
      }),
    );
    await Future<void>.delayed(Duration.zero);

    expect(firstErrors, ['AudioTrack write failed']);
    expect(secondErrors, ['AudioTrack write failed']);
    expect(sink.latestError, 'AudioTrack write failed');
    expect(sink.isStarted, isFalse);
    sink.write(Float32List.fromList([0.5]));
    await Future<void>.delayed(Duration.zero);
    expect(calls.map((call) => call.method), ['start']);

    await _emitNativeCall(
      _streamChannel,
      MethodCall('onStreamFailed', {
        'streamGeneration': generation,
        'reason': 'AudioTrack released',
      }),
    );
    await Future<void>.delayed(Duration.zero);

    expect(firstErrors, ['AudioTrack write failed', 'AudioTrack released']);
    expect(secondErrors, ['AudioTrack write failed', 'AudioTrack released']);
    expect(sink.latestError, 'AudioTrack released');
  });

  test('start 尚未应答时收到当前代失败，迟到成功不得复活运行标志', () async {
    final startRelease = Completer<void>();
    final calls = <MethodCall>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_audioChannel, (call) async {
          calls.add(call);
          if (call.method == 'start') await startRelease.future;
          return null;
        });
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_audioChannel, null);
    });
    final sink = PlatformPcmSink();
    addTearDown(sink.dispose);

    final starting = sink.start();
    await Future<void>.delayed(Duration.zero);
    await _emitNativeCall(
      _streamChannel,
      MethodCall('onStreamFailed', {
        'streamGeneration': _startGeneration(calls.single),
        'reason': 'failed before start acknowledgement',
      }),
    );
    await Future<void>.delayed(Duration.zero);
    expect(sink.isStarted, isFalse);

    startRelease.complete();
    await starting;
    expect(sink.isStarted, isFalse);
    sink.write(Float32List.fromList([0.5]));
    await Future<void>.delayed(Duration.zero);
    expect(calls.map((call) => call.method), ['start']);
  });

  test('旧代 onStreamFailed 不广播也不覆盖最近错误', () async {
    final generations = <int>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_audioChannel, (call) async {
          if (call.method == 'start') {
            generations.add(_startGeneration(call));
          }
          return null;
        });
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_audioChannel, null);
    });
    final sink = PlatformPcmSink();
    final errors = <Object>[];
    final sub = sink.errors.listen(errors.add);
    addTearDown(sub.cancel);
    addTearDown(sink.dispose);

    await sink.start();
    await sink.start();
    expect(generations, [1, 2]);

    await _emitNativeCall(
      _streamChannel,
      MethodCall('onStreamFailed', {
        'streamGeneration': generations.first,
        'reason': 'stale AudioTrack failure',
      }),
    );
    await Future<void>.delayed(Duration.zero);
    expect(errors, isEmpty);
    expect(sink.latestError, isNull);

    await _emitNativeCall(
      _streamChannel,
      MethodCall('onStreamFailed', {
        'streamGeneration': generations.last,
        'reason': 'current AudioTrack failure',
      }),
    );
    await Future<void>.delayed(Duration.zero);
    expect(errors, ['current AudioTrack failure']);
    expect(sink.latestError, 'current AudioTrack failure');

    await _emitNativeCall(
      _streamChannel,
      MethodCall('onStreamFailed', {
        'streamGeneration': generations.first,
        'reason': 'older failure must not replace current',
      }),
    );
    await Future<void>.delayed(Duration.zero);
    expect(errors, ['current AudioTrack failure']);
    expect(sink.latestError, 'current AudioTrack failure');
  });

  test('成功新启动清除旧错误，dispose 使旧代事件失效', () async {
    final generations = <int>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_audioChannel, (call) async {
          if (call.method == 'start') {
            generations.add(_startGeneration(call));
          }
          return null;
        });
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_audioChannel, null);
    });
    final sink = PlatformPcmSink();
    final errors = <Object>[];
    final sub = sink.errors.listen(errors.add);
    addTearDown(sub.cancel);
    addTearDown(sink.dispose);

    await sink.start();
    await _emitNativeCall(
      _streamChannel,
      MethodCall('onStreamFailed', {
        'streamGeneration': generations.single,
        'reason': 'first stream failed',
      }),
    );
    await Future<void>.delayed(Duration.zero);
    expect(sink.latestError, 'first stream failed');

    await sink.start();
    expect(sink.latestError, isNull);
    await _emitNativeCall(
      _streamChannel,
      MethodCall('onStreamFailed', {
        'streamGeneration': generations.first,
        'reason': 'late first stream failure',
      }),
    );
    await Future<void>.delayed(Duration.zero);
    expect(errors, ['first stream failed']);
    expect(sink.latestError, isNull);

    await sink.dispose();
    await _emitNativeCall(
      _streamChannel,
      MethodCall('onStreamFailed', {
        'streamGeneration': generations.last,
        'reason': 'failure after dispose',
      }),
    );
    await Future<void>.delayed(Duration.zero);
    expect(errors, ['first stream failed']);
    expect(sink.latestError, isNull);
  });

  test('启动失败也递增代次，成功重试清除旧错误', () async {
    final generations = <int>[];
    var failStart = false;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_audioChannel, (call) async {
          if (call.method == 'start') {
            generations.add(_startGeneration(call));
            if (failStart) throw PlatformException(code: 'audio_start_failed');
          }
          return null;
        });
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_audioChannel, null);
    });
    final sink = PlatformPcmSink();
    final errors = <Object>[];
    final sub = sink.errors.listen(errors.add);
    addTearDown(sub.cancel);
    addTearDown(sink.dispose);

    await sink.start();
    await _emitNativeCall(
      _streamChannel,
      MethodCall('onStreamFailed', {
        'streamGeneration': generations.single,
        'reason': 'failed start runtime error',
      }),
    );
    await Future<void>.delayed(Duration.zero);

    failStart = true;
    await expectLater(sink.start(), throwsA(isA<PlatformException>()));
    expect(sink.isStarted, isFalse);
    expect(sink.latestError, isNull);

    failStart = false;
    await sink.start();
    expect(generations, [1, 2, 3]);
    expect(sink.isStarted, isTrue);
    expect(sink.latestError, isNull);
  });

  test('文件回放 onFailed 不进入实时流错误流', () async {
    final sink = PlatformPcmSink();
    final errors = <Object>[];
    final sub = sink.errors.listen(errors.add);
    addTearDown(sub.cancel);
    addTearDown(sink.dispose);

    await _emitNativeCall(
      _audioChannel,
      const MethodCall('onFailed', {
        'generation': 1,
        'revision': 1,
        'terminalState': 'failed',
        'reason': 'file playback failed',
      }),
    );
    await Future<void>.delayed(Duration.zero);

    expect(errors, isEmpty);
    expect(sink.latestError, isNull);
  });

  test('当前代异步 write 异常停止运行并广播，不再发送后续帧', () async {
    final writeFailure = Completer<Object?>();
    final calls = <MethodCall>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_audioChannel, (call) async {
          calls.add(call);
          if (call.method == 'write') return writeFailure.future;
          return null;
        });
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_audioChannel, null);
    });
    final sink = PlatformPcmSink();
    final errors = <Object>[];
    final sub = sink.errors.listen(errors.add);
    addTearDown(sub.cancel);
    addTearDown(sink.dispose);

    await sink.start();
    sink.write(Float32List.fromList([0.5]));
    await Future<void>.delayed(Duration.zero);
    writeFailure.completeError(
      PlatformException(code: 'write_failed', message: 'device write failed'),
    );
    for (var turn = 0; turn < 10 && errors.isEmpty; turn++) {
      await Future<void>.delayed(Duration.zero);
    }
    expect(errors, hasLength(1));
    sink.write(Float32List.fromList([0.5]));
    await Future<void>.delayed(Duration.zero);

    expect(sink.isStarted, isFalse);
    expect(errors, hasLength(1));
    expect(errors.single.toString(), contains('device write failed'));
    expect(calls.where((call) => call.method == 'write'), hasLength(1));
  });

  test('旧代异步 write 失败不影响新启动的流', () async {
    final oldWrite = Completer<Object?>();
    final writes = <MethodCall>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_audioChannel, (call) async {
          if (call.method == 'write') {
            writes.add(call);
            if (writes.length == 1) return oldWrite.future;
          }
          return null;
        });
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_audioChannel, null);
    });
    final sink = PlatformPcmSink();
    final errors = <Object>[];
    final sub = sink.errors.listen(errors.add);
    addTearDown(sub.cancel);
    addTearDown(sink.dispose);

    await sink.start();
    sink.write(Float32List.fromList([0.5]));
    await Future<void>.delayed(Duration.zero);
    await sink.start();
    oldWrite.completeError(
      PlatformException(
        code: 'old_write_failed',
        message: 'retired stream failed',
      ),
    );
    for (var turn = 0; turn < 10; turn++) {
      await Future<void>.delayed(Duration.zero);
    }

    expect(sink.isStarted, isTrue);
    expect(sink.latestError, isNull);
    expect(errors, isEmpty);
    sink.write(Float32List.fromList([0.5]));
    await Future<void>.delayed(Duration.zero);
    expect(writes, hasLength(2));
  });

  test('异步写失败后 dispose 仍释放可能仍存在的原生流', () async {
    final writeFailure = Completer<Object?>();
    final calls = <MethodCall>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_audioChannel, (call) async {
          calls.add(call);
          if (call.method == 'write') return writeFailure.future;
          return null;
        });
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_audioChannel, null);
    });
    final sink = PlatformPcmSink();
    await sink.start();
    sink.write(Float32List.fromList([0.5]));
    await Future<void>.delayed(Duration.zero);
    writeFailure.completeError(
      PlatformException(code: 'write_failed', message: 'device write failed'),
    );
    for (var turn = 0; turn < 10 && sink.isStarted; turn++) {
      await Future<void>.delayed(Duration.zero);
    }
    expect(sink.isStarted, isFalse);

    await sink.dispose();

    expect(calls.map((call) => call.method), ['start', 'write', 'dispose']);
  });

  test('write 保持 fire-and-forget，不等待原生写完成', () async {
    final writeEntered = Completer<void>();
    final writeRelease = Completer<void>();
    final calls = <MethodCall>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_audioChannel, (call) async {
          calls.add(call);
          if (call.method == 'write') {
            writeEntered.complete();
            await writeRelease.future;
          }
          return null;
        });
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(_audioChannel, null);
    });

    final sink = PlatformPcmSink();
    addTearDown(sink.dispose);
    await sink.start();
    final frame = Float32List.fromList([0.0, 0.5, -0.5]);

    sink.write(frame);
    await writeEntered.future;
    expect(calls.map((call) => call.method), ['start', 'write']);
    expect(sink.isStarted, isTrue);

    writeRelease.complete();
    await Future<void>.delayed(Duration.zero);
  });
}
