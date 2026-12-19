import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/services/control_hub_client.dart';
import 'package:mbdsdr_mobile/services/control_hub_copy.dart';

void main() {
  final AppLocalizations zh = lookupAppLocalizations(const Locale('zh'));
  final AppLocalizations en = lookupAppLocalizations(const Locale('en'));
  final AppLocalizations ja = lookupAppLocalizations(const Locale('ja'));

  test('known ControlHub error kinds render localized hints', () {
    for (final kind in <ControlHubErrorKind>[
      ControlHubErrorKind.unreachable,
      ControlHubErrorKind.timeout,
      ControlHubErrorKind.badJson,
      ControlHubErrorKind.httpStatus,
    ]) {
      final e = ControlHubException('中文原始原因', kind: kind);
      final String enText = controlHubErrorMessage(e, en);
      final String jaText = controlHubErrorMessage(e, ja);
      expect(enText, isNot(contains('中文原始原因')), reason: '$kind');
      expect(enText, isNot(contains('下一步')), reason: '$kind');
      expect(jaText, isNot(contains('中文原始原因')), reason: '$kind');
      expect(jaText, isNot(contains('下一步')), reason: '$kind');
      expect(controlHubErrorMessage(e, zh), isNotEmpty);
    }
    expect(
      controlHubErrorMessage(
          ControlHubException('x', kind: ControlHubErrorKind.badJson), en),
      en.remoteDecoderBadResponseHint,
    );
    expect(
      controlHubErrorMessage(
          ControlHubException('x', kind: ControlHubErrorKind.unreachable), en),
      en.remoteDecoderConnectFailedHint,
    );
  });

  test('server/plain message (kind == null) and null l10n fall back raw', () {
    final plain = ControlHubException('服务端说不行');
    expect(controlHubErrorMessage(plain, en), '服务端说不行');
    expect(
      controlHubErrorMessage(
          ControlHubException('x', kind: ControlHubErrorKind.badJson), null),
      'x',
    );
  });
}
