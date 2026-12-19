import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/services/device_gateway_client.dart';
import 'package:mbdsdr_mobile/services/device_gateway_copy.dart';

void main() {
  final AppLocalizations zh = lookupAppLocalizations(const Locale('zh'));
  final AppLocalizations en = lookupAppLocalizations(const Locale('en'));
  final AppLocalizations ja = lookupAppLocalizations(const Locale('ja'));

  DeviceGatewayException err(DeviceGatewayErrorKind kind, String message) =>
      DeviceGatewayException(message, kind: kind);

  test('known gateway error kinds render localized copy per locale', () {
    final cases = <DeviceGatewayErrorKind>[
      DeviceGatewayErrorKind.networkUnreachable,
      DeviceGatewayErrorKind.invalidRole,
      DeviceGatewayErrorKind.roleReadOnly,
      DeviceGatewayErrorKind.nonJsonResponse,
      DeviceGatewayErrorKind.receiptMissingToken,
      DeviceGatewayErrorKind.receiptMissingDeviceId,
      DeviceGatewayErrorKind.receiptUnsupportedRole,
      DeviceGatewayErrorKind.statusEnvelopeInvalid,
      DeviceGatewayErrorKind.receiptRoleMismatch,
    ];
    for (final kind in cases) {
      final e = err(kind, '中文原始信息');
      final String enText = deviceGatewayErrorMessage(e, en);
      final String jaText = deviceGatewayErrorMessage(e, ja);
      final String zhText = deviceGatewayErrorMessage(e, zh);
      expect(enText, isNot(contains('中文原始信息')), reason: '$kind');
      expect(enText, isNot(contains('下一步')), reason: '$kind');
      expect(jaText, isNot(contains('中文原始信息')), reason: '$kind');
      expect(jaText, isNot(contains('下一步')), reason: '$kind');
      expect(zhText, isNotEmpty);
    }
    expect(deviceGatewayErrorMessage(err(DeviceGatewayErrorKind.networkUnreachable, 'x'), en),
        contains('Cannot reach the desktop gateway'));
    expect(deviceGatewayErrorMessage(err(DeviceGatewayErrorKind.roleReadOnly, 'x'), en),
        contains('read-only'));
  });

  test('server reason (kind == null) and missing l10n fall back to raw message', () {
    const server = DeviceGatewayException('配对码错误或已过期', status: 400);
    expect(deviceGatewayErrorMessage(server, en), '配对码错误或已过期');
    expect(deviceGatewayErrorMessage(server, null), '配对码错误或已过期');
    final known = err(DeviceGatewayErrorKind.networkUnreachable, '连不上桌面网关');
    expect(deviceGatewayErrorMessage(known, null), '连不上桌面网关');
  });

  test('client sets structured kinds at throw sites', () {
    expect(
      () => validateDeviceGatewayPairReceipt(<String, dynamic>{}, requestedRole: 'handheld'),
      throwsA(isA<DeviceGatewayException>().having(
          (e) => e.kind, 'kind', DeviceGatewayErrorKind.receiptMissingToken)),
    );
    expect(
      () => validateDeviceGatewayPairReceipt(<String, dynamic>{'token': 't'}, requestedRole: 'handheld'),
      throwsA(isA<DeviceGatewayException>().having(
          (e) => e.kind, 'kind', DeviceGatewayErrorKind.receiptMissingDeviceId)),
    );
    expect(
      () => validateDeviceGatewayPairReceipt(
        <String, dynamic>{'token': 't', 'device': <String, dynamic>{'id': 'd', 'role': 'hacker'}},
        requestedRole: 'handheld',
      ),
      throwsA(isA<DeviceGatewayException>().having(
          (e) => e.kind, 'kind', DeviceGatewayErrorKind.receiptUnsupportedRole)),
    );
  });
}
