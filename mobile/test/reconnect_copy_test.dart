import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/radio_state.dart';
import 'package:mbdsdr_mobile/services/radio_controller.dart';
import 'package:mbdsdr_mobile/services/reconnect_copy.dart';

class _FakeRadio implements RadioApi, ReconnectStatusSource {
  _FakeRadio({
    this.reconnectCause,
    this.reconnectAttempt = 0,
    this.reconnectDelaySeconds = 0,
    this.errorMessage,
  });

  @override
  final ReconnectCause? reconnectCause;
  @override
  final int reconnectAttempt;
  @override
  final int reconnectDelaySeconds;
  @override
  final String? errorMessage;

  @override
  ConnectionStatus get status => ConnectionStatus.reconnecting;

  @override
  dynamic noSuchMethod(Invocation invocation) => throw UnimplementedError();
}

class _PlainRadio implements RadioApi {
  @override
  final String? errorMessage = '传输中断: raw；4s 后第 1 次自动重连';
  @override
  ConnectionStatus get status => ConnectionStatus.reconnecting;
  @override
  dynamic noSuchMethod(Invocation invocation) => throw UnimplementedError();
}

void main() {
  final AppLocalizations zh = lookupAppLocalizations(const Locale('zh'));
  final AppLocalizations en = lookupAppLocalizations(const Locale('en'));
  final AppLocalizations ja = lookupAppLocalizations(const Locale('ja'));

  test('structured reconnect detail is localized per locale', () {
    final radio = _FakeRadio(
      reconnectCause: ReconnectCause.transportLost,
      reconnectAttempt: 3,
      reconnectDelaySeconds: 4,
      errorMessage: '传输中断: raw；4s 后第 3 次自动重连',
    );
    expect(localizedReconnectDetail(zh, radio),
        '传输中断；4s 后第 3 次自动重连');
    expect(localizedReconnectDetail(en, radio),
        'Transport interrupted; automatic retry #3 in 4s');
    expect(localizedReconnectDetail(ja, radio),
        '転送が中断しました；4 秒後に 3 回目の自動再接続');
  });

  test('cause without attempt/delay renders plain localized reason', () {
    final radio = _FakeRadio(reconnectCause: ReconnectCause.iqTimeout);
    expect(localizedReconnectDetail(en, radio), 'No IQ data for 10 seconds');
    expect(localizedReconnectDetail(ja, radio),
        '10 秒間 IQ データを受信していません');
  });

  test('connect failure cause is distinguished from reconnect failure', () {
    expect(
      localizedReconnectDetail(
          en, _FakeRadio(reconnectCause: ReconnectCause.connectFailed)),
      'Connection failed',
    );
    expect(
      localizedReconnectDetail(
          en, _FakeRadio(reconnectCause: ReconnectCause.reconnectFailed)),
      'Reconnect failed',
    );
  });

  test('non-structured radio and missing l10n fall back to null', () {
    final plain = _PlainRadio();
    expect(localizedReconnectDetail(en, plain), isNull);
    expect(localizedReconnectDetail(null, _FakeRadio(
      reconnectCause: ReconnectCause.transportLost,
    )), isNull);
    expect(localizedReconnectDetail(en, _FakeRadio()), isNull);
  });
}
