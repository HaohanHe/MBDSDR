// ConnectionStatusLine：安静状态行文案与真实错误透出。
//
// 用内存 FakeRadioApi（实现 RadioApi）脚本化 status / errorMessage，
// 不触碰真实网络。覆盖：运行中掉线 →「连接中断，自动重连中」；
// 失败 → 展示真实原因；已连接 → 低调已连接。
library;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/app/tokens.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/radio_state.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/widgets/connection_status_line.dart';

/// 内存脚本化 RadioApi：只记录状态/错误，其余方法空实现。
class FakeRadioApi implements RadioApi {
  FakeRadioApi({
    this.status = ConnectionStatus.disconnected,
    this.errorMessage,
  });

  @override
  ConnectionStatus status;

  @override
  String? errorMessage;

  @override
  dynamic noSuchMethod(Invocation invocation) =>
      throw UnimplementedError('${invocation.memberName} 本测试不需要');
}

/// 可选实时音频状态能力；既有 RadioApi fake 无需实现此接口。
class LiveAudioStatusRadioApi extends FakeRadioApi
    implements LiveAudioStatusSource {
  LiveAudioStatusRadioApi({
    super.status,
    super.errorMessage,
    this.liveAudioErrorMessage,
  });

  @override
  String? liveAudioErrorMessage;
}

/// 测试壳固定源语言 zh（gen-l10n delegates + 显式 locale），
/// 既有状态行文案断言与源语言真值一致。
Widget _wrap(Widget child) => MaterialApp(
  theme: ThemeData.dark(useMaterial3: true),
  localizationsDelegates: AppLocalizations.localizationsDelegates,
  supportedLocales: AppLocalizations.supportedLocales,
  locale: const Locale('zh'),
  home: Scaffold(body: Center(child: child)),
);

void main() {
  testWidgets('运行中掉线（reconnecting）显示「连接中断，自动重连中」', (tester) async {
    final radio = FakeRadioApi(status: ConnectionStatus.reconnecting);
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    expect(find.text('连接中断，自动重连中'), findsOneWidget);
    // 禁用红黄警示大贴纸：不应出现 danger 色。
    expect(
      find.byWidgetPredicate(
        (w) => w is Text && w.style?.color == AppTokens.danger,
      ),
      findsNothing,
    );
  });

  testWidgets('失败（error）展示真实错误文案', (tester) async {
    final radio = FakeRadioApi(
      status: ConnectionStatus.error,
      errorMessage: '连接失败: SocketException: Connection refused',
    );
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    expect(find.textContaining('Connection refused'), findsOneWidget);
  });

  testWidgets('失败长原因截断后仍可点按查看完整原文，且不劈开 emoji', (tester) async {
    final longError = '连接失败: ${'地址不可达' * 15} 😀😀😀';
    final radio = FakeRadioApi(
      status: ConnectionStatus.error,
      errorMessage: longError,
    );
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    final text = tester.widget<Text>(find.textContaining('连接失败:'));
    expect(text.data, endsWith('…'));
    final tipFinder = find.descendant(
      of: find.byType(ConnectionStatusLine),
      matching: find.byType(Tooltip),
    );
    final tooltip = tester.widget<Tooltip>(tipFinder.first);
    expect(tooltip.message, longError);
    // 点一下即可展开完整原因（手机上长按难发现）。
    await tester.tap(tipFinder.first);
    await tester.pump(const Duration(milliseconds: 100));
    expect(find.text(longError), findsOneWidget);

    // emoji 是代理对：截断后仍是完整码点，不出现半个字符。
    final emojiError = '连接失败: ${'😀' * 60}';
    radio.errorMessage = emojiError;
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    final trimmed = tester.widget<Text>(
      find.textContaining('连接失败:').first,
    );
    expect(trimmed.data!.runes.length, 48 + 1);
    expect(trimmed.data!.runes.last, '…'.runes.first);
  });

  testWidgets('重连中可点按查看完整重连原因与次数', (tester) async {
    final radio = FakeRadioApi(
      status: ConnectionStatus.reconnecting,
      errorMessage: '传输中断: socket closed；4s 后第 3 次自动重连',
    );
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    expect(find.text('连接中断，自动重连中'), findsOneWidget);
    final tooltip = tester.widget<Tooltip>(
      find
          .descendant(
            of: find.byType(ConnectionStatusLine),
            matching: find.byType(Tooltip),
          )
          .first,
    );
    expect(tooltip.message, contains('4s 后第 3 次自动重连'));
  });

  testWidgets('首次连接失败进入重试：状态行写连接失败自动重试中而非连接中断', (
    tester,
  ) async {
    final radio = _ConnectFailRetryRadio();
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    expect(find.text('连接失败，自动重试中'), findsOneWidget);
    expect(find.text('连接中断，自动重连中'), findsNothing);
    final tip = tester.widget<Tooltip>(
      find
          .descendant(
            of: find.byType(ConnectionStatusLine),
            matching: find.byType(Tooltip),
          )
          .first,
    );
    expect(tip.message, contains('1s 后第 1 次自动重连'));
    expect(tip.message, contains('连接失败'));
  });

  testWidgets('失败无 message 时回退通用「连接失败」', (tester) async {
    final radio = FakeRadioApi(status: ConnectionStatus.error);
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    expect(find.text('连接失败'), findsOneWidget);
  });

  testWidgets('已连接显示低调「rtl_tcp 已连接」', (tester) async {
    final radio = FakeRadioApi(status: ConnectionStatus.connected);
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    expect(find.text('rtl_tcp 已连接'), findsOneWidget);
  });

  testWidgets('已连接时实时音频错误与 transport 并列显示', (tester) async {
    final radio = LiveAudioStatusRadioApi(
      status: ConnectionStatus.connected,
      errorMessage: 'transport error must not replace live audio error',
      liveAudioErrorMessage: '实时音频输出失败: AudioTrack write failed',
    );
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));

    expect(find.text('实时音频输出失败: AudioTrack write failed'), findsOneWidget);
    expect(find.text('rtl_tcp 已连接'), findsOneWidget);
    expect(find.textContaining('transport error'), findsNothing);
    expect(
      find.byWidgetPredicate(
        (widget) => widget is Text && widget.style?.color == AppTokens.warning,
      ),
      findsOneWidget,
    );
    expect(
      find.byWidgetPredicate(
        (widget) =>
            widget is Container &&
            widget.decoration is BoxDecoration &&
            (widget.decoration! as BoxDecoration).color ==
                AppTokens.success.withValues(alpha: 0.8),
      ),
      findsOneWidget,
    );
    expect(find.byIcon(Icons.warning_amber_rounded), findsOneWidget);
  });

  testWidgets('实时音频错误后断开显示真实 transport 状态', (tester) async {
    final radio = LiveAudioStatusRadioApi(
      status: ConnectionStatus.connected,
      liveAudioErrorMessage: '实时音频输出失败: AudioTrack write failed',
    );
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    expect(find.textContaining('AudioTrack write failed'), findsOneWidget);

    radio.status = ConnectionStatus.disconnected;
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    expect(find.text('rtl_tcp 未连接'), findsOneWidget);
    expect(find.textContaining('AudioTrack write failed'), findsNothing);

    radio.status = ConnectionStatus.reconnecting;
    radio.errorMessage = 'transport disconnected';
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    expect(find.text('连接中断，自动重连中'), findsOneWidget);
    expect(find.textContaining('AudioTrack write failed'), findsNothing);
  });

  testWidgets('连接中与失败时实时音频错误不遮盖 transport 状态', (tester) async {
    final radio = LiveAudioStatusRadioApi(
      status: ConnectionStatus.connecting,
      liveAudioErrorMessage: '实时音频输出失败: AudioTrack write failed',
    );
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    expect(find.text('连接中…'), findsOneWidget);
    expect(find.textContaining('AudioTrack write failed'), findsNothing);

    radio.status = ConnectionStatus.error;
    radio.errorMessage = '连接失败: SocketException: Connection refused';
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    expect(find.textContaining('Connection refused'), findsOneWidget);
    expect(find.textContaining('AudioTrack write failed'), findsNothing);
    expect(
      find.byWidgetPredicate(
        (widget) =>
            widget is Container &&
            widget.decoration is BoxDecoration &&
            (widget.decoration! as BoxDecoration).color == AppTokens.warning,
      ),
      findsOneWidget,
    );
  });

  testWidgets('实时音频错误保持单行截断', (tester) async {
    final reason = '实时音频输出失败: ${'音频输出失败原因' * 12}';
    final radio = LiveAudioStatusRadioApi(
      status: ConnectionStatus.connected,
      liveAudioErrorMessage: reason,
    );
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));

    final text = tester.widget<Text>(find.textContaining('实时音频输出失败:'));
    expect(text.maxLines, 1);
    expect(text.overflow, TextOverflow.ellipsis);
    expect(text.data!.length, lessThan(reason.length));
    expect(text.data, endsWith('…'));
  });

  testWidgets('无实时音频错误时保留原连接状态文案', (tester) async {
    final radio = LiveAudioStatusRadioApi(status: ConnectionStatus.connected);
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    expect(find.text('rtl_tcp 已连接'), findsOneWidget);
  });

  testWidgets('连接中显示「连接中…」', (tester) async {
    final radio = FakeRadioApi(status: ConnectionStatus.connecting);
    await tester.pumpWidget(_wrap(ConnectionStatusLine(radio: radio)));
    expect(find.text('连接中…'), findsOneWidget);
  });
}

class _ConnectFailRetryRadio extends FakeRadioApi
    implements ReconnectStatusSource {
  _ConnectFailRetryRadio()
      : super(
          status: ConnectionStatus.reconnecting,
          errorMessage: '连接失败: raw；1s 后第 1 次自动重连',
        );

  @override
  ReconnectCause? get reconnectCause => ReconnectCause.connectFailed;
  @override
  int get reconnectAttempt => 1;
  @override
  int get reconnectDelaySeconds => 1;
}
