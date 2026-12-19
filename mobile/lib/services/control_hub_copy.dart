import '../l10n/gen/app_localizations.dart';
import 'control_hub_client.dart';

/// ControlHubException → 当前语言的人话；已知客户端类别走 l10n，原文保留给日志。
String controlHubErrorMessage(
  ControlHubException error,
  AppLocalizations? l10n,
) {
  final ControlHubErrorKind? kind = error.kind;
  if (l10n == null || kind == null) return error.message;
  return switch (kind) {
    ControlHubErrorKind.unreachable ||
    ControlHubErrorKind.timeout =>
      l10n.remoteDecoderConnectFailedHint,
    ControlHubErrorKind.badJson ||
    ControlHubErrorKind.httpStatus =>
      l10n.remoteDecoderBadResponseHint,
  };
}
