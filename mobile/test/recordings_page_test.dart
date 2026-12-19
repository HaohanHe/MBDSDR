// 录音列表：空态诚实、有元数据时按时间/频率/模式渲染。
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/radio_state.dart';
import 'package:mbdsdr_mobile/models/recording.dart';
import 'package:mbdsdr_mobile/pages/recordings_page.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/services/recording_store.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';

class _MemKv implements KvStore {
  final Map<String, Object?> d = <String, Object?>{};
  @override
  String? getString(String k) => d[k] as String?;
  @override
  Future<void> setString(String k, String v) async => d[k] = v;
  @override
  double? getDouble(String k) => d[k] as double?;
  @override
  Future<void> setDouble(String k, double v) async => d[k] = v;
  @override
  int? getInt(String k) => d[k] as int?;
  @override
  Future<void> setInt(String k, int v) async => d[k] = v;
  @override
  bool? getBool(String k) => d[k] as bool?;
  @override
  Future<void> setBool(String k, bool v) async => d[k] = v;
  @override
  Future<void> remove(String k) async => d.remove(k);
}

class _MemSecure implements SecureStore {
  @override
  Future<String?> get(String k) async => null;
  @override
  Future<void> set(String k, String v) async {}
  @override
  Future<void> delete(String k) async {}
}

class _DeleteStoreSpy extends RecordingStore {
  final deleted = <RecordingMeta>[];

  @override
  Future<void> delete(RecordingMeta meta) async {
    deleted.add(meta);
  }
}

class _FailDeleteStore extends RecordingStore {
  @override
  Future<void> delete(RecordingMeta meta) async {
    throw const FileSystemException('device busy');
  }
}

/// 只读 fake：RecordingsPage 只读取连接/静噪/频率/模式。
class _StatusRadio implements RadioApi {
  @override
  ConnectionStatus get status => ConnectionStatus.disconnected;
  @override
  bool get squelchEnabled => false;
  @override
  bool get squelchOpen => false;
  @override
  int get freqHz => 137100000;
  @override
  DemodMode get mode => DemodMode.wfm;
  @override
  dynamic noSuchMethod(Invocation i) =>
      throw UnimplementedError(i.memberName.toString());
}

Widget _wrap(Widget child) => MaterialApp(
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      locale: const Locale('zh'),
      home: child,
    );

void main() {
  testWidgets('空态：无录音时显示「暂无录音」且无假条目', (tester) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    await tester.pumpWidget(
      _wrap(RecordingsPage(radio: _StatusRadio(), settings: settings)),
    );
    expect(find.text('暂无录音'), findsOneWidget);
    expect(find.textContaining('录下的 .wav 只保存在本机'), findsOneWidget);
    // 音频路由状态真实反映「未连接」。
    expect(find.textContaining('未连接'), findsOneWidget);
  });

  testWidgets('未连接时给任务化提示与「去连接」入口（点按回调）', (tester) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    var opened = 0;
    await tester.pumpWidget(
      _wrap(
        RecordingsPage(
          radio: _StatusRadio(),
          settings: settings,
          onOpenConnect: () => opened++,
        ),
      ),
    );
    expect(find.text('尚未连接接收机：录制前请先连接'), findsOneWidget);
    expect(find.textContaining('静噪旁路'), findsNothing);
    await tester.tap(find.text('去连接'));
    await tester.pump();
    expect(opened, 1);
  });

  testWidgets('有元数据时：按频率/模式/时间渲染列表', (tester) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.addRecording(
      RecordingMeta(
        startedAtEpochMs: DateTime.utc(
          2024,
          6,
          1,
          10,
          30,
        ).millisecondsSinceEpoch,
        frequencyHz: 145800000,
        mode: 'wfm',
        note: 'NOAA 19',
      ),
    );
    await tester.pumpWidget(
      _wrap(RecordingsPage(radio: _StatusRadio(), settings: settings)),
    );
    expect(find.text('暂无录音'), findsNothing);
    expect(find.textContaining('145.8000 MHz'), findsOneWidget);
    expect(find.textContaining('NOAA 19'), findsOneWidget);
    expect(find.text('不完整'), findsNothing);
    expect(settings.recordings.single.complete, isNull);
  });

  testWidgets('不完整录音显示原因且仍可播放有效部分', (tester) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final meta = RecordingMeta(
      startedAtEpochMs: DateTime.utc(2024, 6, 1, 10, 30).millisecondsSinceEpoch,
      frequencyHz: 145800000,
      mode: 'wfm',
      wavFileName: 'rec_partial.wav',
      complete: false,
      abortedReason: '传输中断：测试错误',
    );
    settings.addRecording(meta);

    RecordingMeta? played;
    await tester.pumpWidget(
      _wrap(
        RecordingsPage(
          radio: _StatusRadio(),
          settings: settings,
          onPlay: (m) => played = m,
          onStop: () {},
        ),
      ),
    );

    expect(find.text('不完整'), findsOneWidget);
    expect(find.textContaining('传输中断：测试错误'), findsOneWidget);
    expect(find.byIcon(Icons.play_arrow), findsOneWidget);
    await tester.tap(find.byIcon(Icons.play_arrow));
    await tester.pumpAndSettle();
    expect(played, same(meta));
  });

  testWidgets('删除单条：确认后先删文件库再移除索引', (tester) async {
    final store = _DeleteStoreSpy();
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final meta = RecordingMeta(
      startedAtEpochMs: DateTime.utc(2024, 6, 1, 10, 30).millisecondsSinceEpoch,
      frequencyHz: 145800000,
      mode: 'wfm',
      wavFileName: 'paired.wav',
    );
    settings.addRecording(meta);
    await tester.pumpWidget(
      _wrap(
        RecordingsPage(radio: _StatusRadio(), settings: settings, store: store),
      ),
    );
    expect(settings.recordings.length, 1);

    await tester.tap(find.byIcon(Icons.delete_outline));
    await tester.pumpAndSettle();
    expect(find.text('永久删除这条录音？'), findsOneWidget);
    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();
    expect(settings.recordings.length, 1);
    expect(store.deleted, isEmpty);

    await tester.tap(find.byIcon(Icons.delete_outline));
    await tester.pumpAndSettle();
    await tester.tap(find.text('删除'));
    await tester.pumpAndSettle();
    expect(store.deleted, [meta]);
    expect(settings.recordings, isEmpty);
    expect(find.text('暂无录音'), findsOneWidget);
  });

  testWidgets('文件删除失败：保留索引并显示原因', (tester) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final meta = RecordingMeta(
      startedAtEpochMs: DateTime.utc(2024, 6, 1, 10, 30).millisecondsSinceEpoch,
      frequencyHz: 145800000,
      mode: 'wfm',
      wavFileName: 'busy.wav',
    );
    settings.addRecording(meta);
    await tester.pumpWidget(
      _wrap(
        RecordingsPage(
          radio: _StatusRadio(),
          settings: settings,
          store: _FailDeleteStore(),
        ),
      ),
    );

    await tester.tap(find.byIcon(Icons.delete_outline));
    await tester.pumpAndSettle();
    await tester.tap(find.text('删除'));
    await tester.pumpAndSettle();

    expect(settings.recordings, [meta]);
    expect(find.textContaining('删除失败，索引已保留'), findsOneWidget);
    expect(find.textContaining('device busy'), findsOneWidget);
  });

  testWidgets('空态时清空按钮禁用；有条目时逐个删文件再清索引', (tester) async {
    final store = _DeleteStoreSpy();
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    await tester.pumpWidget(
      _wrap(
        RecordingsPage(radio: _StatusRadio(), settings: settings, store: store),
      ),
    );
    // 空态：清空按钮禁用。
    expect(
      tester
          .widget<IconButton>(
            find.widgetWithIcon(IconButton, Icons.delete_sweep_outlined),
          )
          .onPressed,
      isNull,
    );

    final meta = RecordingMeta(
      startedAtEpochMs: DateTime.utc(2024, 6, 1, 10, 30).millisecondsSinceEpoch,
      frequencyHz: 145800000,
      mode: 'wfm',
      wavFileName: 'clear-me.wav',
    );
    settings.addRecording(meta);
    await tester.pumpWidget(
      _wrap(
        RecordingsPage(radio: _StatusRadio(), settings: settings, store: store),
      ),
    );
    await tester.tap(find.byIcon(Icons.delete_sweep_outlined));
    await tester.pumpAndSettle();
    expect(find.text('永久删除全部录音？'), findsOneWidget);
    await tester.tap(find.text('全部删除'));
    await tester.pumpAndSettle();
    expect(store.deleted, [meta]);
    expect(settings.recordings, isEmpty);
  });

  // ---- G2 录制回放接真：播放按钮可见性 / 启用逻辑 ----

  RecordingMeta wavRecording() => RecordingMeta(
    startedAtEpochMs: DateTime.utc(2024, 6, 1, 10, 30).millisecondsSinceEpoch,
    frequencyHz: 145800000,
    mode: 'wfm',
    wavFileName: 'rec_20240601_103000.wav',
    durationMs: 5000,
  );

  testWidgets('注入 onPlay/onStop 且有 wavFileName：显示播放图标，点按回调 onPlay', (
    tester,
  ) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final meta = wavRecording();
    settings.addRecording(meta);

    RecordingMeta? played;
    var stopped = 0;
    await tester.pumpWidget(
      _wrap(
        RecordingsPage(
          radio: _StatusRadio(),
          settings: settings,
          onPlay: (m) => played = m,
          onStop: () => stopped++,
        ),
      ),
    );

    // 可播放：显示 play_arrow 播放图标。
    expect(find.byIcon(Icons.play_arrow), findsOneWidget);
    expect(find.byIcon(Icons.audiotrack), findsNothing);
    await tester.tap(find.byIcon(Icons.play_arrow));
    await tester.pumpAndSettle();
    expect(played, same(meta));
    expect(stopped, 0);
  });

  testWidgets('playing 指向本条：切换为停止图标，点按回调 onStop', (tester) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final meta = wavRecording();
    settings.addRecording(meta);

    var stopped = 0;
    await tester.pumpWidget(
      _wrap(
        RecordingsPage(
          radio: _StatusRadio(),
          settings: settings,
          onPlay: (_) {},
          onStop: () => stopped++,
          playing: meta, // 当前正在回放这条
        ),
      ),
    );

    // 正在播放：显示 stop_circle_outlined 停止图标而非播放图标。
    expect(find.byIcon(Icons.stop_circle_outlined), findsOneWidget);
    expect(find.byIcon(Icons.play_arrow), findsNothing);
    await tester.tap(find.byIcon(Icons.stop_circle_outlined));
    await tester.pumpAndSettle();
    expect(stopped, 1);
  });

  testWidgets('有 wavFileName 但未注入 onPlay/onStop：不渲染假播放按钮（诚实空态）', (
    tester,
  ) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    settings.addRecording(wavRecording());

    // 完全不传 onPlay/onStop（如导航单测外壳）：不应出现播放/停止图标，
    // 列表项整行 onTap 必须为 null（不可点）。
    await tester.pumpWidget(
      _wrap(RecordingsPage(radio: _StatusRadio(), settings: settings)),
    );
    expect(find.byIcon(Icons.play_arrow), findsNothing);
    expect(find.byIcon(Icons.stop_circle_outlined), findsNothing);
    expect(find.byIcon(Icons.audiotrack), findsOneWidget); // 退化为纯音频图标
    final tile = tester.widget<ListTile>(find.byType(ListTile).first);
    expect(tile.onTap, isNull);
  });

  testWidgets('回放错误条可点关闭回调清除', (tester) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    var dismissed = 0;
    await tester.pumpWidget(
      _wrap(
        RecordingsPage(
          radio: _StatusRadio(),
          settings: settings,
          playbackError: 'decode failed',
          onDismissPlaybackError: () => dismissed++,
        ),
      ),
    );
    expect(find.textContaining('回放失败'), findsOneWidget);
    final Finder close = find.byKey(
      const ValueKey<String>('recordings-playback-error-dismiss'),
    );
    expect(close, findsOneWidget);
    await tester.tap(close);
    await tester.pump();
    expect(dismissed, 1);
  });

  testWidgets('编辑备注：弹窗预填原备注，保存后列表与索引更新', (tester) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final meta = RecordingMeta(
      startedAtEpochMs: DateTime.utc(2024, 6, 1, 10, 30).millisecondsSinceEpoch,
      frequencyHz: 137100000,
      mode: 'wfm',
      note: '旧备注',
      wavFileName: 'note-edit.wav',
    );
    settings.addRecording(meta);
    await tester.pumpWidget(
      _wrap(RecordingsPage(radio: _StatusRadio(), settings: settings)),
    );
    expect(find.byIcon(Icons.edit_note_outlined), findsOneWidget);
    await tester.tap(find.byIcon(Icons.edit_note_outlined));
    await tester.pumpAndSettle();
    expect(find.text('编辑录音备注'), findsOneWidget);
    await tester.enterText(
      find.byKey(const ValueKey<String>('recordings-note-field')),
      'NOAA-19',
    );
    await tester.tap(find.byKey(const ValueKey<String>('recordings-note-save')));
    await tester.pumpAndSettle();
    expect(settings.recordings.single.note, 'NOAA-19');
    expect(find.textContaining('NOAA-19'), findsWidgets);
    expect(find.textContaining('旧备注'), findsNothing);
  });
}
