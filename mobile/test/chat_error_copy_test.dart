import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/pages/chat_page.dart';
import 'package:mbdsdr_mobile/pages/spectrum_page.dart';

void main() {
  final AppLocalizations zh = lookupAppLocalizations(const Locale('zh'));
  final AppLocalizations en = lookupAppLocalizations(const Locale('en'));
  final AppLocalizations ja = lookupAppLocalizations(const Locale('ja'));

  test('聊天流错误：原始异常只给本地化提示，不显示类名', () {
    const raw = 'SocketException: Failed host lookup: api.example.com';
    expect(friendlyChatEventMessage(raw, en), en.chatSendFailedHint);
    expect(friendlyChatEventMessage(raw, zh), zh.chatSendFailedHint);
    expect(friendlyChatEventMessage('Bad state: boom', en),
        en.chatSendFailedHint);
    expect(friendlyChatEventMessage('FormatException: bad json', ja),
        ja.chatSendFailedHint);
    // 无 l10n 时回退中文提示；Empty → 提示。
    expect(friendlyChatEventMessage(raw, null), zh.chatSendFailedHint);
    expect(friendlyChatEventMessage('   ', en), en.chatSendFailedHint);
    // 正常业务文案保留（不误伤）。
    expect(friendlyChatEventMessage('API Key 无效，请到设置中检查', en),
        'API Key 无效，请到设置中检查');
    expect(friendlyChatEventMessage('Reached max tool-call rounds (8) without a final answer.', en),
        'Reached max tool-call rounds (8) without a final answer.');
  });

  test('聊天压缩提示三语化且保留真实计数', () {
    final String zhText = zh.chatCompactionNotice(2, 700, 600);
    expect(zhText, contains('2 轮'));
    expect(zhText, contains('700'));
    expect(zhText, contains('600'));
    final String enText = en.chatCompactionNotice(2, 700, 600);
    expect(enText, contains('2 early turns'));
    expect(enText, contains('700'));
    expect(enText, contains('600'));
    expect(enText, isNot(contains('已折叠')));
    final String jaText = ja.chatCompactionNotice(2, 700, 600);
    expect(jaText, contains('2 ターン'));
    expect(jaText, isNot(contains('已折叠')));
  });

  test('频谱 toast 短原因去掉异常类名前缀，保留人话原因', () {
    expect(shortSpectrumError(StateError('sidecar write failed')),
        'sidecar write failed');
    expect(shortSpectrumError('SocketException: Failed host lookup'),
        'Failed host lookup');
    expect(shortSpectrumError('未连接 rtl_tcp'), '未连接 rtl_tcp');
    expect(shortSpectrumError('   '), '未知错误');
  });
}
