// HomeShell 回放终态：原生失败、启动异常与正常完成都必须退出选中态。
// 仅拦截 mbdsdr/audio 通道，不读取或播放真实音频。
import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/app/home_shell.dart';
import 'package:mbdsdr_mobile/audio/file_player.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/recording.dart';
import 'package:mbdsdr_mobile/pages/recordings_page.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/services/recording_store.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';
import 'package:provider/provider.dart';

class _MemKv implements KvStore {
  final Map<String, Object?> data = <String, Object?>{};

  @override
  String? getString(String key) => data[key] as String?;

  @override
  Future<void> setString(String key, String value) async => data[key] = value;

  @override
  double? getDouble(String key) => data[key] as double?;

  @override
  Future<void> setDouble(String key, double value) async => data[key] = value;

  @override
  int? getInt(String key) => data[key] as int?;

  @override
  Future<void> setInt(String key, int value) async => data[key] = value;

  @override
  bool? getBool(String key) => data[key] as bool?;

  @override
  Future<void> setBool(String key, bool value) async => data[key] = value;

  @override
  Future<void> remove(String key) async => data.remove(key);
}

class _MemSecure implements SecureStore {
  @override
  Future<String?> get(String key) async => null;

  @override
  Future<void> set(String key, String value) async {}

  @override
  Future<void> delete(String key) async {}
}

const MethodChannel _channel = MethodChannel('mbdsdr/audio');

Future<
  ({FilePlayer player, List<MethodCall> calls, List<RecordingMeta> recordings})
>
_pumpPlaybackShell(
  WidgetTester tester, {
  Future<void> Function(MethodCall call)? onCall,
  Map<Object?, Object?>? Function(MethodCall call)? onResult,
  List<RecordingMeta> additionalRecordings = const <RecordingMeta>[],
}) async {
  tester.view.physicalSize = const Size(800, 600);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.reset);

  final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
  await settings.load();
  settings.firstRunGuideSeen = true;
  final recording = RecordingMeta(
    startedAtEpochMs: DateTime.utc(2024, 6, 1, 10, 30).millisecondsSinceEpoch,
    frequencyHz: 145800000,
    mode: 'wfm',
    wavFileName: 'playback_error_test.wav',
  );
  settings.addRecording(recording);
  for (final additional in additionalRecordings) {
    settings.addRecording(additional);
  }

  final radio = RadioController();
  final player = FilePlayer(channel: _channel);
  final directory = Directory.systemTemp.createTempSync('mbdsdr_playback_ui_');
  final store = RecordingStore(dir: directory);
  final calls = <MethodCall>[];
  final messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
  messenger.setMockMethodCallHandler(_channel, (call) async {
    calls.add(call);
    await onCall?.call(call);
    return onResult?.call(call);
  });

  addTearDown(() async {
    // dispose 现在会真实发送 stopFile；测试结束时先恢复成功通道，避免把
    // 用例内验证过一次的停止错误误当成 teardown 失败。
    messenger.setMockMethodCallHandler(_channel, (call) async => null);
    await player.dispose();
    radio.dispose();
    settings.dispose();
    directory.deleteSync(recursive: true);
  });

  await tester.pumpWidget(
    MaterialApp(
      debugShowCheckedModeBanner: false,
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      locale: const Locale('zh'),
      home: MultiProvider(
        providers: [
          ChangeNotifierProvider<SettingsService>.value(value: settings),
          ChangeNotifierProvider<RadioController>.value(value: radio),
          Provider<FilePlayer>.value(value: player),
          Provider<RecordingStore>.value(value: store),
        ],
        child: HomeShell(
          skyPageBuilder: (_, _) => const Scaffold(body: SizedBox.shrink()),
          settingsPageBuilder: (_, _) =>
              const Scaffold(body: SizedBox.shrink()),
        ),
      ),
    ),
  );
  await tester.pump();
  await tester.tap(
    find.descendant(
      of: find.byType(NavigationRail),
      matching: find.byIcon(Icons.fiber_manual_record_outlined),
    ),
  );
  await tester.pump();
  await tester.pump(const Duration(milliseconds: 350));
  expect(find.byType(RecordingsPage), findsOneWidget);
  return (
    player: player,
    calls: calls,
    recordings: <RecordingMeta>[recording, ...additionalRecordings],
  );
}

Future<void> _sendNativeEvent(
  WidgetTester tester,
  String method,
  Map<String, Object?> arguments,
) async {
  await TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
      .handlePlatformMessage(
        'mbdsdr/audio',
        const StandardMethodCodec().encodeMethodCall(
          MethodCall(method, arguments),
        ),
        (ByteData? reply) {},
      );
  await tester.pump();
  await tester.pump();
}

RecordingMeta _laterRecording() => RecordingMeta(
  startedAtEpochMs: DateTime.utc(2024, 6, 1, 11, 30).millisecondsSinceEpoch,
  frequencyHz: 145900000,
  mode: 'nfm',
  wavFileName: 'playback_request_newer.wav',
);

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('原生回放失败清选中项、显示原因，主动停止清陈旧错误', (tester) async {
    final harness = await _pumpPlaybackShell(tester);
    await tester.tap(find.byIcon(Icons.play_arrow));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));
    expect(find.byIcon(Icons.stop_circle_outlined), findsOneWidget);
    final generation = (harness.calls.last.arguments as Map)['generation'];

    const reason = 'premature EOF: read -1 bytes';
    await _sendNativeEvent(tester, 'onFailed', <String, Object?>{
      'generation': generation,
      'positionMs': 400,
      'durationMs': 2000,
      'playing': false,
      'reason': reason,
    });

    var page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    expect(page.playing, isNull);
    expect(page.playbackError, reason);
    expect(find.byIcon(Icons.stop_circle_outlined), findsNothing);
    expect(find.byIcon(Icons.play_arrow), findsOneWidget);
    expect(find.text('回放失败：$reason'), findsOneWidget);

    page.onStop!();
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));
    page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    expect(page.playbackError, isNull);
    expect(find.textContaining('回放失败：'), findsNothing);
  });

  testWidgets('startFile 异常清选中项并显示异常原因', (tester) async {
    await _pumpPlaybackShell(
      tester,
      onCall: (call) async {
        if (call.method == 'startFile') {
          throw PlatformException(code: 'start_failed', message: '无法读取录音文件');
        }
      },
    );

    await tester.tap(find.byIcon(Icons.play_arrow));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));

    final page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    expect(page.playing, isNull);
    expect(page.playbackError, 'start_failed: 无法读取录音文件');
    expect(find.byIcon(Icons.stop_circle_outlined), findsNothing);
    expect(find.byIcon(Icons.play_arrow), findsOneWidget);
    expect(find.text('回放失败：start_failed: 无法读取录音文件'), findsOneWidget);
  });

  testWidgets('旧播放请求晚完成不覆盖新播放选中项', (tester) async {
    final olderStart = Completer<void>();
    var startCount = 0;
    final later = _laterRecording();
    final harness = await _pumpPlaybackShell(
      tester,
      additionalRecordings: <RecordingMeta>[later],
      onCall: (call) async {
        if (call.method == 'startFile' && ++startCount == 1) {
          await olderStart.future;
        }
      },
    );

    await tester.tap(find.byIcon(Icons.play_arrow).last);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));
    expect(
      harness.calls.where((call) => call.method == 'startFile'),
      hasLength(1),
    );
    expect(
      tester.widget<RecordingsPage>(find.byType(RecordingsPage)).playing,
      isNull,
    );

    await tester.tap(find.byIcon(Icons.play_arrow).first);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));
    var page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    expect(page.playing, later);
    expect(page.playbackError, isNull);

    olderStart.complete();
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));
    page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    expect(page.playing, later);
    expect(page.playbackError, isNull);
    expect(find.byIcon(Icons.stop_circle_outlined), findsOneWidget);
    expect(find.byIcon(Icons.play_arrow), findsOneWidget);
  });

  testWidgets('旧播放请求晚异常不清新选中项且不安装陈旧错误', (tester) async {
    final olderStart = Completer<void>();
    var startCount = 0;
    final later = _laterRecording();
    final harness = await _pumpPlaybackShell(
      tester,
      additionalRecordings: <RecordingMeta>[later],
      onCall: (call) async {
        if (call.method == 'startFile' && ++startCount == 1) {
          await olderStart.future;
        }
      },
    );

    await tester.tap(find.byIcon(Icons.play_arrow).last);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));
    expect(
      harness.calls.where((call) => call.method == 'startFile'),
      hasLength(1),
    );

    await tester.tap(find.byIcon(Icons.play_arrow).first);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));
    var page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    expect(page.playing, later);
    expect(page.playbackError, isNull);

    olderStart.completeError(
      PlatformException(code: 'stale_start_failed', message: '陈旧播放失败'),
    );
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));
    page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    expect(page.playing, later);
    expect(page.playbackError, isNull);
    expect(find.byIcon(Icons.stop_circle_outlined), findsOneWidget);
    expect(find.byIcon(Icons.play_arrow), findsOneWidget);
    expect(find.textContaining('回放失败：'), findsNothing);
  });

  for (final terminal in ['completed', 'failed']) {
    testWidgets('stopFile 失败但原生确认 $terminal 时清选中项', (tester) async {
      var generation = 0;
      final harness = await _pumpPlaybackShell(
        tester,
        onCall: (call) async {
          if (call.method == 'startFile') {
            generation = (call.arguments as Map)['generation'] as int;
          }
          if (call.method == 'stopFile') {
            throw PlatformException(
              code: 'stop_failed',
              message: 'audio stop reply was lost',
            );
          }
        },
        onResult: (call) {
          if (call.method != 'filePosition') return null;
          return <String, Object?>{
            'generation': generation,
            'revision': 8,
            'positionMs': terminal == 'completed' ? 2000 : 400,
            'durationMs': 2000,
            'playing': false,
            'terminalState': terminal,
            if (terminal == 'failed') 'reason': 'premature EOF',
          };
        },
      );
      await tester.tap(find.byIcon(Icons.play_arrow));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));

      await tester.tap(find.byIcon(Icons.stop_circle_outlined));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 350));

      final page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
      expect(page.playing, isNull);
      expect(harness.player.state.playing, isFalse);
      expect(
        harness.player.state.terminalState,
        terminal == 'completed'
            ? PlaybackTerminalState.completed
            : PlaybackTerminalState.failed,
      );
      expect(
        page.playbackError,
        contains('stop_failed: audio stop reply was lost'),
      );
      if (terminal == 'failed') {
        expect(page.playbackError, contains('premature EOF'));
      }
      expect(find.byIcon(Icons.stop_circle_outlined), findsNothing);
      expect(find.byIcon(Icons.play_arrow), findsOneWidget);
    });
  }

  testWidgets('stopFile 对账失败时清选中项并显示不确定停止原因', (tester) async {
    final harness = await _pumpPlaybackShell(
      tester,
      onCall: (call) async {
        if (call.method == 'stopFile') {
          throw PlatformException(
            code: 'stop_failed',
            message: 'audio stop reply was lost',
          );
        }
        if (call.method == 'filePosition') {
          throw PlatformException(code: 'position_failed');
        }
      },
    );
    await tester.tap(find.byIcon(Icons.play_arrow));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));

    await tester.tap(find.byIcon(Icons.stop_circle_outlined));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));

    final page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    expect(page.playing, isNull);
    expect(harness.player.state.stopOutcomeUncertain, isTrue);
    expect(page.playbackError, contains('stop_failed'));
    expect(page.playbackError, contains('stop outcome uncertain'));
    expect(page.playbackError, contains('position_failed'));
    expect(find.byIcon(Icons.stop_circle_outlined), findsNothing);
    expect(find.byIcon(Icons.play_arrow), findsOneWidget);
    expect(find.textContaining('回放失败：'), findsOneWidget);
  });

  testWidgets('stopFile 失败但原生确认已停止时清选中项并显示错误', (tester) async {
    var generation = 0;
    final harness = await _pumpPlaybackShell(
      tester,
      onCall: (call) async {
        if (call.method == 'startFile') {
          generation = (call.arguments as Map)['generation'] as int;
        }
        if (call.method == 'stopFile') {
          throw PlatformException(
            code: 'stop_failed',
            message: 'audio stop reply was lost',
          );
        }
      },
      onResult: (call) {
        if (call.method != 'filePosition') return null;
        return <String, Object?>{
          'generation': 0,
          'revision': 0,
          'positionMs': 0,
          'durationMs': 0,
          'playing': false,
        };
      },
    );
    await tester.tap(find.byIcon(Icons.play_arrow));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));
    expect(generation, greaterThan(0));

    await tester.tap(find.byIcon(Icons.stop_circle_outlined));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));

    final page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    expect(page.playing, isNull);
    expect(page.playbackError, 'stop_failed: audio stop reply was lost');
    expect(find.byIcon(Icons.stop_circle_outlined), findsNothing);
    expect(find.byIcon(Icons.play_arrow), findsOneWidget);
    expect(
      find.text('回放失败：stop_failed: audio stop reply was lost'),
      findsOneWidget,
    );
    expect(
      harness.calls.where((call) => call.method == 'filePosition'),
      hasLength(1),
    );
  });

  testWidgets('stopFile 失败但同代仍播放时保留选中录音并显示错误', (tester) async {
    final stopReply = Completer<void>();
    var generation = 0;
    final harness = await _pumpPlaybackShell(
      tester,
      onCall: (call) async {
        if (call.method == 'startFile') {
          generation = (call.arguments as Map)['generation'] as int;
        }
        if (call.method == 'stopFile') await stopReply.future;
      },
      onResult: (call) {
        if (call.method != 'filePosition') return null;
        return <String, Object?>{
          'generation': generation,
          'revision': 4,
          'positionMs': 700,
          'durationMs': 2000,
          'playing': true,
        };
      },
    );
    await tester.tap(find.byIcon(Icons.play_arrow));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));
    final recording = harness.recordings.first;
    expect(
      tester.widget<RecordingsPage>(find.byType(RecordingsPage)).playing,
      recording,
    );

    await tester.tap(find.byIcon(Icons.stop_circle_outlined));
    await tester.pump();
    var page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    final playingWhilePending = page.playing;
    final errorWhilePending = page.playbackError;
    stopReply.completeError(
      PlatformException(
        code: 'stop_failed',
        message: 'audio stop was rejected',
      ),
    );
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));

    expect(playingWhilePending, recording);
    expect(errorWhilePending, isNull);
    page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    expect(page.playing, recording);
    expect(harness.player.state.generation, generation);
    expect(harness.player.state.revision, 4);
    expect(harness.player.state.positionMs, 700);
    expect(harness.player.state.playing, isTrue);
    expect(page.playbackError, 'stop_failed: audio stop was rejected');
    expect(find.byIcon(Icons.stop_circle_outlined), findsOneWidget);
    expect(
      find.text('回放失败：stop_failed: audio stop was rejected'),
      findsOneWidget,
    );
  });

  testWidgets('stopFile 成功后清选中项与错误', (tester) async {
    final stopReply = Completer<void>();
    final harness = await _pumpPlaybackShell(
      tester,
      onCall: (call) async {
        if (call.method == 'stopFile') await stopReply.future;
      },
    );
    await tester.tap(find.byIcon(Icons.play_arrow));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));
    final recording = harness.recordings.first;
    expect(
      tester.widget<RecordingsPage>(find.byType(RecordingsPage)).playing,
      recording,
    );

    await tester.tap(find.byIcon(Icons.stop_circle_outlined));
    await tester.pump();
    var page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    final playingWhilePending = page.playing;
    stopReply.complete();
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));

    expect(playingWhilePending, recording);
    page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    expect(page.playing, isNull);
    expect(page.playbackError, isNull);
    expect(find.byIcon(Icons.stop_circle_outlined), findsNothing);
    expect(find.byIcon(Icons.play_arrow), findsOneWidget);
    expect(find.textContaining('回放失败：'), findsNothing);
  });

  testWidgets('正常完成清选中项且不显示错误', (tester) async {
    final harness = await _pumpPlaybackShell(tester);
    await tester.tap(find.byIcon(Icons.play_arrow));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));
    expect(find.byIcon(Icons.stop_circle_outlined), findsOneWidget);
    final generation = (harness.calls.last.arguments as Map)['generation'];

    await _sendNativeEvent(tester, 'onComplete', <String, Object?>{
      'generation': generation,
      'positionMs': 2000,
      'durationMs': 2000,
    });

    final page = tester.widget<RecordingsPage>(find.byType(RecordingsPage));
    expect(page.playing, isNull);
    expect(page.playbackError, isNull);
    expect(find.byIcon(Icons.stop_circle_outlined), findsNothing);
    expect(find.byIcon(Icons.play_arrow), findsOneWidget);
    expect(find.textContaining('回放失败：'), findsNothing);
  });
}
