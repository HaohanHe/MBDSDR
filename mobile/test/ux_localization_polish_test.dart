// SPDX-License-Identifier: MIT
// 2026-12-19 移动端 UX 收尾回归：
//  - 月亮盈亏文案按 waxing 选键（此前恒取「盈」）；
//  - 会话默认标题「新会话」在 en/ja 下走 l10n；
//  - 删除单条/全部录音确认框带频率/备注与条数。
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/radio_state.dart';
import 'package:mbdsdr_mobile/models/recording.dart';
import 'package:mbdsdr_mobile/pages/chat_page.dart';
import 'package:mbdsdr_mobile/pages/recordings_page.dart';
import 'package:mbdsdr_mobile/services/ai_client.dart';
import 'package:mbdsdr_mobile/services/chat_session_store.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/services/recording_store.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';
import 'package:mbdsdr_mobile/widgets/sky_dome.dart';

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

class _DeleteStoreSpy extends RecordingStore {
  final deleted = <RecordingMeta>[];
  @override
  Future<void> delete(RecordingMeta meta) async {
    deleted.add(meta);
  }
}

Widget _wrap(Widget child, {Locale locale = const Locale('zh')}) => MaterialApp(
  debugShowCheckedModeBanner: false,
  localizationsDelegates: AppLocalizations.localizationsDelegates,
  supportedLocales: AppLocalizations.supportedLocales,
  locale: locale,
  home: child,
);

void main() {
  test('月亮盈亏文案按 waxing 区分（zh/en/ja）', () {
    expect(
      skyMoonTrendText(waxing: true, lang: 'zh', preferEn: false),
      '盈',
    );
    expect(
      skyMoonTrendText(waxing: false, lang: 'zh', preferEn: false),
      '亏',
    );
    expect(
      skyMoonTrendText(waxing: false, lang: 'en', preferEn: true),
      'waning',
    );
    expect(
      skyMoonTrendText(waxing: true, lang: 'en', preferEn: true),
      'waxing',
    );
    expect(
      skyMoonTrendText(waxing: false, lang: 'ja', preferEn: false),
      '欠けていく',
    );
  });

  testWidgets('en 下会话默认标题显示 New session，新建会话落盘本地化标题', (
    tester,
  ) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();
    await tester.pumpWidget(
      _wrap(
        Scaffold(
          body: ChatPage(
            isConfigured: true,
            store: store,
            clientFactory: () => AiClient(apiKey: 'x'),
          ),
        ),
        locale: const Locale('en'),
      ),
    );
    await tester.pump();
    expect(find.text('New session'), findsWidgets);
    expect(find.text('新会话'), findsNothing);

    await tester.tap(find.byIcon(Icons.menu));
    await tester.pumpAndSettle();
    await tester.tap(find.byIcon(Icons.add));
    await tester.pumpAndSettle();
    expect(store.sessions.last.title, 'New session');
  });

  testWidgets('删除确认框带频率/备注，全部删除带条数', (tester) async {
    final settings = SettingsService(kv: _MemKv(), secure: _MemSecure());
    await settings.load();
    final RecordingMeta meta = RecordingMeta(
      startedAtEpochMs: DateTime.utc(2024, 6, 1, 10, 30).millisecondsSinceEpoch,
      frequencyHz: 145800000,
      mode: 'wfm',
      note: 'NOAA-19',
      wavFileName: 'detail.wav',
    );
    settings.addRecording(meta);
    final store = _DeleteStoreSpy();
    await tester.pumpWidget(
      _wrap(
        RecordingsPage(radio: _StatusRadio(), settings: settings, store: store),
      ),
    );
    await tester.tap(find.byIcon(Icons.delete_outline));
    await tester.pumpAndSettle();
    expect(find.textContaining('将删除这条录音：145.8000 MHz · NOAA-19'), findsOneWidget);
    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();

    await tester.tap(find.byIcon(Icons.delete_sweep_outlined));
    await tester.pumpAndSettle();
    expect(find.textContaining('1 条录音'), findsOneWidget);
    await tester.tap(find.text('全部删除'));
    await tester.pumpAndSettle();
    expect(store.deleted.length, 1);
  });
}
