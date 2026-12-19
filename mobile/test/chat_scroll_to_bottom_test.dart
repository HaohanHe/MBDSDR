// 聊天长会话滚动后出现「回到底部」按钮，点击滚到底并自动隐藏。
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/pages/chat_page.dart';
import 'package:mbdsdr_mobile/services/ai_client.dart';
import 'package:mbdsdr_mobile/services/chat_session_store.dart';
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

Widget _wrap(ChatPage page) => MaterialApp(
  debugShowCheckedModeBanner: false,
  localizationsDelegates: AppLocalizations.localizationsDelegates,
  supportedLocales: AppLocalizations.supportedLocales,
  locale: const Locale('zh'),
  home: Scaffold(body: page),
);

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('长会话向上滚动显示回到底部按钮，点击后滚到底并隐藏', (tester) async {
    tester.view.physicalSize = const Size(400, 700);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();
    final String sid = store.createSession(title: '长会话');
    for (int i = 0; i < 40; i++) {
      store.appendLine(
        sid,
        SessionLine(
          role: i.isEven ? 'user' : 'assistant',
          content: '第 $i 条较长的聊天消息内容，用来撑出可滚动的列表高度。',
          tsMs: 1700000000000 + i,
        ),
      );
    }
    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () => AiClient(apiKey: 'x'),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey<String>('chat-scroll-to-bottom')), findsNothing);

    // 向上滚离底部（手指向下拖动内容）。
    await tester.dragFrom(const Offset(12, 260), const Offset(0, -400));
    await tester.pumpAndSettle();
    final Finder fab = find.byKey(
      const ValueKey<String>('chat-scroll-to-bottom'),
    );
    expect(fab, findsOneWidget);

    await tester.tap(fab);
    await tester.pumpAndSettle();
    expect(fab, findsNothing);
  });
}
