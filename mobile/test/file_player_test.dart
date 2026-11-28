// FilePlayer 通道契约测试：用 TestDefaultBinaryMessenger 拦截 mbdsdr/audio，
// 断言 startFile/filePosition/stopFile 参数，并模拟原生 onPosition/onComplete 事件。
import 'dart:async';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/audio/file_player.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const channel = MethodChannel('mbdsdr/audio');
  final calls = <MethodCall>[];

  setUp(() {
    calls.clear();
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          calls.add(call);
          if (call.method == 'filePosition') {
            return {
              'positionMs': 100,
              'durationMs': 2000,
              'playing': true,
              'generation': 0,
            };
          }
          return null;
        });
  });

  test('startFile 回复前的 onComplete 不会被随后的 playing 状态覆盖', () async {
    final player = FilePlayer(channel: channel);
    final events = <PlaybackState>[];
    final sub = player.onState.listen(events.add);
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method != 'startFile') return null;
          final args = call.arguments as Map;
          expect(player.state.playing, isTrue);
          await TestDefaultBinaryMessengerBinding
              .instance
              .defaultBinaryMessenger
              .handlePlatformMessage(
                'mbdsdr/audio',
                const StandardMethodCodec().encodeMethodCall(
                  MethodCall('onComplete', {
                    'generation': args['generation'],
                    'durationMs': 25,
                  }),
                ),
                (ByteData? data) {},
              );
          return null;
        });

    await player.startFile(path: '/docs/short.wav', sampleRate: 48000);
    await Future<void>.delayed(Duration.zero);

    expect(player.state.completed, isTrue);
    expect(player.state.playing, isFalse);
    expect(player.state.positionMs, 25);
    expect(player.state.durationMs, 25);
    expect(events.last.completed, isTrue);
    expect(events.last.playing, isFalse);
    await sub.cancel();
    await player.dispose();
  });

  test('startFile 发送 path/sampleRate/channels；stopFile 清空状态', () async {
    final player = FilePlayer(channel: channel);
    await player.startFile(path: '/docs/recordings/123.wav', sampleRate: 48000);
    expect(calls.first.method, 'startFile');
    final args = calls.first.arguments as Map;
    expect(args['path'], '/docs/recordings/123.wav');
    expect(args['sampleRate'], 48000);
    expect(args['channels'], 1);
    expect(args['generation'], isA<num>());
    expect(player.state.playing, isTrue);

    await player.stopFile();
    expect(calls.last.method, 'stopFile');
    expect(player.state, PlaybackState.idle);
    await player.dispose();
  });

  test('切换到 B 后忽略 A 代的位置与完成事件', () async {
    final player = FilePlayer(channel: channel);
    final events = <PlaybackState>[];
    final sub = player.onState.listen(events.add);
    await player.startFile(path: '/docs/a.wav', sampleRate: 48000);
    await player.startFile(path: '/docs/b.wav', sampleRate: 48000);
    final starts = calls.where((call) => call.method == 'startFile').toList();
    final generationA = (starts[0].arguments as Map)['generation'];
    final generationB = (starts[1].arguments as Map)['generation'];
    expect(generationA, isA<num>());
    expect(generationB, greaterThan(generationA as num));
    await Future<void>.delayed(Duration.zero);
    final stateBeforeStaleEvents = player.state;
    final eventCountBeforeStaleEvents = events.length;

    for (final event in [
      const MethodCall('onPosition', {
        'positionMs': 900,
        'durationMs': 1000,
        'playing': true,
      }),
      const MethodCall('onComplete', {'durationMs': 1000}),
      const MethodCall('onFailed', {
        'positionMs': 800,
        'durationMs': 1000,
        'playing': false,
        'reason': 'premature EOF',
      }),
    ]) {
      await TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .handlePlatformMessage(
            'mbdsdr/audio',
            const StandardMethodCodec().encodeMethodCall(
              MethodCall(event.method, {
                ...?event.arguments as Map?,
                'generation': generationA,
              }),
            ),
            (ByteData? data) {},
          );
    }
    await Future<void>.delayed(Duration.zero);

    expect(player.state, stateBeforeStaleEvents);
    expect(events.length, eventCountBeforeStaleEvents);
    expect(player.state.playing, isTrue);
    expect(player.state.completed, isFalse);
    await sub.cancel();
    await player.dispose();
  });

  test('同代低 revision 事件不能覆盖较新的播放状态', () async {
    final player = FilePlayer(channel: channel);
    final events = <PlaybackState>[];
    final sub = player.onState.listen(events.add);
    await player.startFile(path: '/docs/progress.wav', sampleRate: 48000);
    final generation = (calls.first.arguments as Map)['generation'];

    await sendNativeEvent('onPosition', {
      'generation': generation,
      'revision': 2,
      'positionMs': 200,
      'durationMs': 2000,
      'playing': true,
    });
    final newer = player.state;
    final eventCount = events.length;
    await sendNativeEvent('onPosition', {
      'generation': generation,
      'revision': 1,
      'positionMs': 900,
      'durationMs': 2000,
      'playing': true,
    });
    await sendNativeEvent('onComplete', {
      'generation': generation,
      'revision': 1,
      'positionMs': 2000,
      'durationMs': 2000,
    });

    expect(player.state, newer);
    expect(player.state.generation, generation);
    expect(player.state.revision, 2);
    expect(player.state.positionMs, 200);
    expect(player.state.completed, isFalse);
    expect(events.length, eventCount);
    await sub.cancel();
    await player.dispose();
  });

  test('完成或失败后同代旧快照与重复终态均被抑制', () async {
    for (final terminal in ['completed', 'failed']) {
      final player = FilePlayer(channel: channel);
      final events = <PlaybackState>[];
      final sub = player.onState.listen(events.add);
      var queryRevision = 4;
      var generation = 0;
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(channel, (call) async {
            if (call.method == 'startFile') {
              generation = (call.arguments as Map)['generation'] as int;
              return null;
            }
            if (call.method != 'filePosition') return null;
            return {
              'generation': generation,
              'revision': queryRevision,
              'positionMs': 10,
              'durationMs': 2000,
              'playing': true,
            };
          });
      await player.startFile(path: '/docs/terminal.wav', sampleRate: 48000);
      final terminalEvent = terminal == 'completed' ? 'onComplete' : 'onFailed';
      final terminalArguments = <String, Object?>{
        'generation': generation,
        'revision': 5,
        'positionMs': terminal == 'completed' ? 2000 : 400,
        'durationMs': 2000,
        if (terminal == 'failed') 'reason': 'write failed: returned 0 bytes',
      };
      await sendNativeEvent(terminalEvent, terminalArguments);
      final terminalState = player.state;
      final terminalEventCount = events.length;

      await sendNativeEvent('onPosition', {
        'generation': generation,
        'revision': 4,
        'positionMs': 900,
        'durationMs': 2000,
        'playing': true,
      });
      await sendNativeEvent(terminalEvent, terminalArguments);
      await sendNativeEvent(
        terminal == 'completed' ? 'onFailed' : 'onComplete',
        {
          'generation': generation,
          'revision': 5,
          'positionMs': 2000,
          'durationMs': 2000,
          'reason': 'late contradictory outcome',
        },
      );
      final staleQuery = await player.queryPosition();
      queryRevision = 5;
      final duplicateQuery = await player.queryPosition();

      expect(staleQuery, terminalState);
      expect(duplicateQuery, terminalState);
      expect(player.state, terminalState);
      expect(player.state.generation, generation);
      expect(player.state.revision, 5);
      expect(player.state.completed, terminal == 'completed');
      expect(
        player.state.terminalState,
        terminal == 'completed'
            ? PlaybackTerminalState.completed
            : PlaybackTerminalState.failed,
      );
      expect(player.state.playing, isFalse);
      expect(
        player.state.reason,
        terminal == 'failed' ? 'write failed: returned 0 bytes' : null,
      );
      expect(events.length, terminalEventCount);
      await sub.cancel();
      await player.dispose();
    }
  });

  test('自然播完后的资源 close 失败仍可见且保留完成事实', () async {
    final player = FilePlayer(channel: channel);
    final events = <PlaybackState>[];
    final sub = player.onState.listen(events.add);
    await player.startFile(path: '/docs/close-failure.wav', sampleRate: 48000);
    final generation = (calls.first.arguments as Map)['generation'];

    await sendNativeEvent('onComplete', {
      'generation': generation,
      'revision': 5,
      'positionMs': 2000,
      'durationMs': 2000,
    });
    await sendNativeEvent('onFailed', {
      'generation': generation,
      'revision': 6,
      'positionMs': 2000,
      'durationMs': 2000,
      'reason': 'resource close failed: java.io.IOException: device busy',
    });

    expect(player.state.completed, isTrue);
    expect(player.state.terminalState, PlaybackTerminalState.failed);
    expect(player.state.reason, contains('resource close failed'));
    expect(events.last.completed, isTrue);
    expect(events.last.terminalState, PlaybackTerminalState.failed);
    await sub.cancel();
    await player.dispose();
  });

  test('onFailed 保留实际进度与失败原因，绝不转换为完成', () async {
    final player = FilePlayer(channel: channel);
    final events = <PlaybackState>[];
    final sub = player.onState.listen(events.add);
    await player.startFile(path: '/docs/truncated.wav', sampleRate: 48000);
    final generation = (calls.first.arguments as Map)['generation'];

    await TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .handlePlatformMessage(
          'mbdsdr/audio',
          const StandardMethodCodec().encodeMethodCall(
            MethodCall('onFailed', {
              'generation': generation,
              'positionMs': 400,
              'durationMs': 2000,
              'playing': false,
              'reason': 'premature EOF: read -1 bytes',
            }),
          ),
          (ByteData? data) {},
        );
    await Future<void>.delayed(Duration.zero);

    expect(player.state.playing, isFalse);
    expect(player.state.completed, isFalse);
    expect(player.state.reason, 'premature EOF: read -1 bytes');
    expect(player.state.positionMs, 400);
    expect(player.state.durationMs, 2000);
    expect(events.last.reason, 'premature EOF: read -1 bytes');
    expect(events.last.completed, isFalse);
    await sub.cancel();
    await player.dispose();
  });

  test('queryPosition 解析原生返回的进度 map', () async {
    final player = FilePlayer(channel: channel);
    final s = await player.queryPosition();
    expect(s.positionMs, 100);
    expect(s.durationMs, 2000);
    expect(s.playing, isTrue);
    expect(s.progress, closeTo(0.05, 1e-6));
    await player.dispose();
  });

  test('filePosition 的旧代回复不会覆盖新文件状态', () async {
    final player = FilePlayer(channel: channel);
    final events = <PlaybackState>[];
    final sub = player.onState.listen(events.add);
    final reply = Completer<Map<String, Object?>>();
    var generationA = 0;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method == 'startFile') {
            generationA = (call.arguments as Map)['generation'] as int;
            return null;
          }
          if (call.method == 'filePosition') return reply.future;
          return null;
        });

    await player.startFile(path: '/docs/a.wav', sampleRate: 48000);
    final pendingQuery = player.queryPosition();
    await player.startFile(path: '/docs/b.wav', sampleRate: 48000);
    await Future<void>.delayed(Duration.zero);
    final stateBeforeStaleReply = player.state;
    final eventCountBeforeStaleReply = events.length;

    reply.complete({
      'generation': generationA,
      'positionMs': 800,
      'durationMs': 1000,
      'playing': true,
    });
    final result = await pendingQuery;

    expect(result, stateBeforeStaleReply);
    expect(player.state, stateBeforeStaleReply);
    expect(player.state.positionMs, 0);
    expect(events.length, eventCountBeforeStaleReply);
    await sub.cancel();
    await player.dispose();
  });

  test('当前代 startFile 调用失败时恢复 idle', () async {
    final player = FilePlayer(channel: channel);
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method == 'startFile') {
            throw PlatformException(code: 'start_failed');
          }
          return null;
        });

    await expectLater(
      player.startFile(path: '/docs/a.wav', sampleRate: 48000),
      throwsA(isA<PlatformException>()),
    );
    expect(player.state, PlaybackState.idle);
    await player.dispose();
  });

  test('startFile 失败仅恢复仍属当前代的状态', () async {
    final player = FilePlayer(channel: channel);
    final aReply = Completer<void>();
    var shouldFailA = false;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method != 'startFile') return null;
          final path = (call.arguments as Map)['path'] as String;
          if (path == '/docs/a.wav') {
            await aReply.future;
            if (shouldFailA) throw PlatformException(code: 'start_failed');
          }
          return null;
        });

    final pendingA = player.startFile(path: '/docs/a.wav', sampleRate: 48000);
    await player.startFile(path: '/docs/b.wav', sampleRate: 48000);
    final stateBeforeFailure = player.state;
    shouldFailA = true;
    aReply.complete();
    await expectLater(pendingA, throwsA(isA<PlatformException>()));

    expect(player.state, stateBeforeFailure);
    expect(player.state.playing, isTrue);
    await player.dispose();
  });

  test('stopFile 等待原生确认后复位并忽略当前播放代的迟到事件', () async {
    final player = FilePlayer(channel: channel);
    final stopReply = Completer<void>();
    var generation = 0;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method == 'startFile') {
            generation = (call.arguments as Map)['generation'] as int;
          }
          if (call.method == 'stopFile') await stopReply.future;
          return null;
        });
    await player.startFile(path: '/docs/a.wav', sampleRate: 48000);
    final playingState = player.state;

    final pendingStop = player.stopFile();
    expect(player.state, same(playingState));
    await sendNativeEvent('onPosition', <String, Object?>{
      'generation': generation,
      'revision': 1,
      'positionMs': 500,
      'durationMs': 1000,
      'playing': true,
    });
    await sendNativeEvent('onComplete', <String, Object?>{
      'generation': generation,
      'revision': 2,
      'durationMs': 1000,
    });
    expect(player.state, same(playingState));

    stopReply.complete();
    await pendingStop;
    await Future<void>.delayed(Duration.zero);
    expect(player.state, PlaybackState.idle);

    await sendNativeEvent('onFailed', <String, Object?>{
      'generation': generation,
      'revision': 3,
      'reason': 'late failure from stopped playback',
    });
    expect(player.state, PlaybackState.idle);
    await player.dispose();
  });

  test('stopFile 失败但原生 generation 0 时反映已停止', () async {
    final player = FilePlayer(channel: channel);
    var startCalls = 0;
    var stopCalls = 0;
    var firstGeneration = 0;
    var secondGeneration = 0;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method == 'startFile') {
            startCalls++;
            final generation = (call.arguments as Map)['generation'] as int;
            if (startCalls == 1) {
              firstGeneration = generation;
            } else {
              secondGeneration = generation;
            }
          }
          if (call.method == 'stopFile' && stopCalls++ == 0) {
            throw PlatformException(
              code: 'stop_failed',
              message: 'audio stop reply was lost',
            );
          }
          if (call.method == 'filePosition') {
            return <String, Object?>{
              'generation': 0,
              'revision': 0,
              'positionMs': 0,
              'durationMs': 0,
              'playing': false,
            };
          }
          return null;
        });
    await player.startFile(path: '/docs/a.wav', sampleRate: 48000);

    await expectLater(
      player.stopFile(),
      throwsA(
        isA<PlatformException>().having(
          (error) => error.code,
          'code',
          'stop_failed',
        ),
      ),
    );

    expect(player.state.generation, 0);
    expect(player.state.playing, isFalse);
    expect(player.state.terminalState, PlaybackTerminalState.stopped);

    await player.startFile(path: '/docs/b.wav', sampleRate: 48000);
    expect(secondGeneration, greaterThan(firstGeneration));
    await sendNativeEvent('onComplete', <String, Object?>{
      'generation': firstGeneration,
      'durationMs': 100,
    });
    expect(player.state.playing, isTrue);
    expect(player.state.completed, isFalse);
    await player.dispose();
  });

  test('stopFile 失败但原生已换代时反映原播放已替换', () async {
    final player = FilePlayer(channel: channel);
    var generation = 0;
    var stopCalls = 0;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method == 'startFile') {
            generation = (call.arguments as Map)['generation'] as int;
          }
          if (call.method == 'stopFile' && stopCalls++ == 0) {
            throw PlatformException(code: 'stop_failed');
          }
          if (call.method == 'filePosition') {
            return <String, Object?>{
              'generation': generation + 1,
              'revision': 1,
              'positionMs': 100,
              'durationMs': 3000,
              'playing': true,
            };
          }
          return null;
        });
    await player.startFile(path: '/docs/a.wav', sampleRate: 48000);

    await expectLater(player.stopFile(), throwsA(isA<PlatformException>()));

    expect(player.state.generation, 0);
    expect(player.state.playing, isFalse);
    expect(player.state.terminalState, PlaybackTerminalState.stopped);
    expect(player.state.reason, 'replaced');
    await player.dispose();
  });

  test('stopFile 失败但原生同代终态优先于请求前快照', () async {
    for (final terminal in ['completed', 'failed']) {
      final player = FilePlayer(channel: channel);
      var generation = 0;
      var stopCalls = 0;
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(channel, (call) async {
            if (call.method == 'startFile') {
              generation = (call.arguments as Map)['generation'] as int;
            }
            if (call.method == 'stopFile' && stopCalls++ == 0) {
              throw PlatformException(code: 'stop_failed');
            }
            if (call.method == 'filePosition') {
              return <String, Object?>{
                'generation': generation,
                'revision': 8,
                'positionMs': terminal == 'completed' ? 2000 : 400,
                'durationMs': 2000,
                'playing': false,
                'terminalState': terminal,
                if (terminal == 'failed') 'reason': 'premature EOF',
              };
            }
            return null;
          });
      await player.startFile(path: '/docs/a.wav', sampleRate: 48000);

      await expectLater(player.stopFile(), throwsA(isA<PlatformException>()));

      expect(player.state.generation, generation);
      expect(player.state.revision, 8);
      expect(player.state.playing, isFalse);
      expect(player.state.completed, terminal == 'completed');
      expect(
        player.state.terminalState,
        terminal == 'completed'
            ? PlaybackTerminalState.completed
            : PlaybackTerminalState.failed,
      );
      expect(
        player.state.reason,
        terminal == 'failed' ? 'premature EOF' : null,
      );
      await player.dispose();
    }
  });

  test('stopFile 失败且同代仍播放时恢复原生最新快照', () async {
    final player = FilePlayer(channel: channel);
    final events = <PlaybackState>[];
    final sub = player.onState.listen(events.add);
    var generation = 0;
    var stopCalls = 0;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method == 'startFile') {
            generation = (call.arguments as Map)['generation'] as int;
          }
          if (call.method == 'stopFile' && stopCalls++ == 0) {
            throw PlatformException(code: 'stop_failed');
          }
          if (call.method == 'filePosition') {
            return <String, Object?>{
              'generation': generation,
              'revision': 8,
              'positionMs': 1400,
              'durationMs': 2000,
              'playing': true,
            };
          }
          return null;
        });
    await player.startFile(path: '/docs/a.wav', sampleRate: 48000);
    await sendNativeEvent('onPosition', <String, Object?>{
      'generation': generation,
      'revision': 3,
      'positionMs': 600,
      'durationMs': 2000,
      'playing': true,
    });

    await expectLater(player.stopFile(), throwsA(isA<PlatformException>()));
    await Future<void>.delayed(Duration.zero);

    expect(player.state.generation, generation);
    expect(player.state.revision, 8);
    expect(player.state.positionMs, 1400);
    expect(player.state.durationMs, 2000);
    expect(player.state.playing, isTrue);
    expect(events.last, player.state);

    await sendNativeEvent('onPosition', <String, Object?>{
      'generation': generation,
      'revision': 7,
      'positionMs': 900,
      'durationMs': 2000,
      'playing': true,
    });
    expect(player.state.revision, 8);
    expect(player.state.positionMs, 1400);
    await sendNativeEvent('onPosition', <String, Object?>{
      'generation': generation,
      'revision': 9,
      'positionMs': 1500,
      'durationMs': 2000,
      'playing': true,
    });
    expect(player.state.revision, 9);
    expect(player.state.positionMs, 1500);
    await sub.cancel();
    await player.dispose();
  });

  test('stopFile 对账期间新播放不被旧停止结果覆盖', () async {
    final player = FilePlayer(channel: channel);
    final positionReply = Completer<Map<String, Object?>>();
    var generationA = 0;
    var startCount = 0;
    var stopCalls = 0;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method == 'startFile' && startCount++ == 0) {
            generationA = (call.arguments as Map)['generation'] as int;
          }
          if (call.method == 'stopFile' && stopCalls++ == 0) {
            throw PlatformException(code: 'stop_failed');
          }
          if (call.method == 'filePosition') return positionReply.future;
          return null;
        });
    await player.startFile(path: '/docs/a.wav', sampleRate: 48000);
    final pendingStop = player.stopFile();
    await Future<void>.delayed(Duration.zero);
    await player.startFile(path: '/docs/b.wav', sampleRate: 48000);
    final stateB = player.state;

    positionReply.complete(<String, Object?>{
      'generation': generationA,
      'revision': 9,
      'positionMs': 900,
      'durationMs': 2000,
      'playing': true,
    });
    await expectLater(pendingStop, throwsA(isA<PlatformException>()));

    expect(player.state, same(stateB));
    expect(player.state.generation, greaterThan(generationA));
    expect(player.state.playing, isTrue);
    await player.dispose();
  });

  test('stopFile 与原生对账均失败时暴露不确定停止态', () async {
    final player = FilePlayer(channel: channel);
    final events = <PlaybackState>[];
    final sub = player.onState.listen(events.add);
    final stopError = PlatformException(
      code: 'stop_failed',
      message: 'audio stop reply was lost',
    );
    var generation = 0;
    var stopCalls = 0;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method == 'startFile') {
            generation = (call.arguments as Map)['generation'] as int;
          }
          if (call.method == 'stopFile' && stopCalls++ == 0) throw stopError;
          if (call.method == 'filePosition') {
            throw PlatformException(code: 'position_failed');
          }
          return null;
        });
    await player.startFile(path: '/docs/a.wav', sampleRate: 48000);
    await sendNativeEvent('onPosition', <String, Object?>{
      'generation': generation,
      'revision': 3,
      'positionMs': 600,
      'durationMs': 2000,
      'playing': true,
    });

    await expectLater(
      player.stopFile(),
      throwsA(
        isA<PlatformException>()
            .having((error) => error.code, 'code', 'stop_failed')
            .having(
              (error) => error.message,
              'message',
              'audio stop reply was lost',
            ),
      ),
    );
    await Future<void>.delayed(Duration.zero);

    expect(player.state.generation, generation);
    expect(player.state.positionMs, 600);
    expect(player.state.playing, isFalse);
    expect(player.state.stopOutcomeUncertain, isTrue);
    expect(player.state.terminalState, isNull);
    expect(player.state.reason, contains('stop outcome uncertain'));
    expect(player.state.reason, contains('stop_failed'));
    expect(player.state.reason, contains('position_failed'));
    expect(events.last, same(player.state));
    await sub.cancel();
    await player.dispose();
  });

  test('stopFile 原生失败且同代仍播放时恢复原生状态与代', () async {
    final player = FilePlayer(channel: channel);
    var generation = 0;
    var stopCalls = 0;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method == 'startFile') {
            generation = (call.arguments as Map)['generation'] as int;
          }
          if (call.method == 'stopFile' && stopCalls++ == 0) {
            throw PlatformException(
              code: 'stop_failed',
              message: 'audio stop was rejected',
            );
          }
          if (call.method == 'filePosition') {
            return <String, Object?>{
              'generation': generation,
              'revision': 4,
              'positionMs': 700,
              'durationMs': 2000,
              'playing': true,
            };
          }
          return null;
        });
    await player.startFile(path: '/docs/a.wav', sampleRate: 48000);
    await sendNativeEvent('onPosition', <String, Object?>{
      'generation': generation,
      'revision': 3,
      'positionMs': 600,
      'durationMs': 2000,
      'playing': true,
    });

    await expectLater(
      player.stopFile(),
      throwsA(
        isA<PlatformException>().having(
          (error) => error.code,
          'code',
          'stop_failed',
        ),
      ),
    );

    expect(player.state.generation, generation);
    expect(player.state.revision, 4);
    expect(player.state.positionMs, 700);
    expect(player.state.playing, isTrue);
    await sendNativeEvent('onPosition', <String, Object?>{
      'generation': generation,
      'revision': 5,
      'positionMs': 800,
      'durationMs': 2000,
      'playing': true,
    });
    expect(player.state.generation, generation);
    expect(player.state.revision, 5);
    expect(player.state.positionMs, 800);
    expect(player.state.playing, isTrue);
    await player.dispose();
  });

  test('dispose 停止原生、失效旧代并移除 handler，迟到事件无效', () async {
    final player = FilePlayer(channel: channel);
    final events = <PlaybackState>[];
    final sub = player.onState.listen(events.add);
    final stopReply = Completer<void>();
    var generation = 0;
    var stopCalls = 0;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          calls.add(call);
          if (call.method == 'startFile') {
            generation = (call.arguments as Map)['generation'] as int;
          }
          if (call.method == 'stopFile') {
            stopCalls++;
            await stopReply.future;
          }
          return null;
        });
    await player.startFile(path: '/docs/dispose.wav', sampleRate: 48000);
    await sendNativeEvent('onPosition', {
      'generation': generation,
      'revision': 4,
      'positionMs': 600,
      'durationMs': 2000,
      'playing': true,
    });
    await Future<void>.delayed(Duration.zero);
    final stateBeforeDispose = player.state;
    final eventCount = events.length;

    final pendingDispose = player.dispose();
    expect(player.isDisposed, isTrue);
    expect(stopCalls, 1);
    expect(calls.last.method, 'stopFile');
    expect(identical(player.dispose(), pendingDispose), isTrue);

    final lateReply = await sendNativeEventRaw('onComplete', {
      'generation': generation,
      'revision': 5,
      'positionMs': 2000,
      'durationMs': 2000,
    });
    expect(lateReply, isNull); // channel handler 已移除。
    expect(player.state, same(stateBeforeDispose));
    expect(events.length, eventCount);

    stopReply.complete();
    await pendingDispose;
    await player.dispose();
    expect(stopCalls, 1); // 成功后的 dispose 幂等。
    await expectLater(
      player.startFile(path: '/docs/after.wav', sampleRate: 48000),
      throwsStateError,
    );
    await expectLater(player.pauseFile(), throwsStateError);
    await expectLater(player.resumeFile(), throwsStateError);
    await expectLater(player.stopFile(), throwsStateError);
    await expectLater(player.queryPosition(), throwsStateError);
    await sub.cancel();
  });

  test('dispose stopFile fail-once 暴露错误并允许第二次重试', () async {
    final player = FilePlayer(channel: channel);
    final events = <PlaybackState>[];
    final sub = player.onState.listen(events.add);
    final failure = PlatformException(code: 'stop_failed', message: 'once');
    var stopCalls = 0;
    var generation = 0;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async {
          if (call.method == 'startFile') {
            generation = (call.arguments as Map)['generation'] as int;
          }
          if (call.method == 'stopFile' && stopCalls++ == 0) throw failure;
          return null;
        });
    await player.startFile(path: '/docs/dispose-fail.wav', sampleRate: 48000);
    final stateBeforeDispose = player.state;
    final eventCount = events.length;

    await expectLater(
      player.dispose(),
      throwsA(
        isA<PlatformException>()
            .having((error) => error.code, 'code', 'stop_failed')
            .having((error) => error.message, 'message', 'once'),
      ),
    );
    expect(player.isDisposed, isTrue);
    expect(player.state, same(stateBeforeDispose));
    expect(events.length, eventCount);
    expect(
      await sendNativeEventRaw('onFailed', {
        'generation': generation,
        'revision': 9,
        'reason': 'late failure',
      }),
      isNull,
    );

    await player.dispose();
    expect(stopCalls, 2);
    expect(player.state, same(stateBeforeDispose));
    await sub.cancel();
  });

  test('原生 onPosition / onComplete 事件流入 onState 流', () async {
    final player = FilePlayer(channel: channel);
    final events = <PlaybackState>[];
    final sub = player.onState.listen(events.add);
    await player.startFile(path: '/docs/progress.wav', sampleRate: 48000);
    final generation = (calls.first.arguments as Map)['generation'];

    // 模拟原生主动推 onPosition。
    await TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .handlePlatformMessage(
          'mbdsdr/audio',
          const StandardMethodCodec().encodeMethodCall(
            MethodCall('onPosition', {
              'positionMs': 500,
              'durationMs': 2000,
              'playing': true,
              'generation': generation,
            }),
          ),
          (ByteData? data) {},
        );
    // 模拟原生推 onComplete，未提供 durationMs 时沿用最近进度时长。
    await TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .handlePlatformMessage(
          'mbdsdr/audio',
          const StandardMethodCodec().encodeMethodCall(
            MethodCall('onComplete', {'generation': generation}),
          ),
          (ByteData? data) {},
        );
    await Future<void>.delayed(Duration.zero);

    expect(events.any((e) => e.positionMs == 500 && e.playing), isTrue);
    expect(events.any((e) => e.completed && !e.playing), isTrue);
    expect(events.last.positionMs, 2000);
    expect(events.last.durationMs, 2000);
    await sub.cancel();
    await player.dispose();
  });
}

Future<void> sendNativeEvent(
  String method,
  Map<String, Object?> arguments,
) async {
  await sendNativeEventRaw(method, arguments);
}

Future<ByteData?> sendNativeEventRaw(
  String method,
  Map<String, Object?> arguments,
) {
  return TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
      .handlePlatformMessage(
        'mbdsdr/audio',
        const StandardMethodCodec().encodeMethodCall(
          MethodCall(method, arguments),
        ),
        (ByteData? data) {},
      );
}
