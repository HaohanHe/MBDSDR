import '../l10n/gen/app_localizations.dart';
import 'device_gateway_client.dart';

/// 桌面网关异常 → 当前语言的人话。已知客户端侧类别走 l10n；服务端返回的
/// reason（kind == null）原样保留，不猜不改写。
String deviceGatewayErrorMessage(
  DeviceGatewayException error,
  AppLocalizations? l10n,
) {
  final DeviceGatewayErrorKind? kind = error.kind;
  if (l10n == null || kind == null) return error.message;
  return switch (kind) {
    DeviceGatewayErrorKind.networkUnreachable =>
      l10n.gatewayErrorNetworkUnreachable,
    DeviceGatewayErrorKind.invalidRole => l10n.gatewayErrorInvalidRole,
    DeviceGatewayErrorKind.roleReadOnly => l10n.gatewayErrorRoleReadOnly,
    DeviceGatewayErrorKind.nonJsonResponse => l10n.gatewayErrorBadResponse,
    DeviceGatewayErrorKind.receiptMissingToken ||
    DeviceGatewayErrorKind.receiptMissingDeviceId ||
    DeviceGatewayErrorKind.receiptUnsupportedRole ||
    DeviceGatewayErrorKind.statusEnvelopeInvalid =>
      l10n.gatewayErrorReceiptInvalid,
    DeviceGatewayErrorKind.receiptRoleMismatch =>
      l10n.gatewayErrorRoleMismatch,
  };
}
