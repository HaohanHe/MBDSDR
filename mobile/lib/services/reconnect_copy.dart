import '../l10n/gen/app_localizations.dart';
import 'radio_controller.dart';

/// 把控制器的结构化重连信息渲染为当前语言的人话；非结构化控制器返回 null。
///
/// 只用于界面展示：控制器里的中文 errorMessage 仍保留给日志/诊断与非本地化假实现。
String? localizedReconnectDetail(AppLocalizations? l10n, RadioApi radio) {
  if (l10n == null || radio is! ReconnectStatusSource) return null;
  final ReconnectStatusSource source = radio as ReconnectStatusSource;
  final ReconnectCause? cause = source.reconnectCause;
  if (cause == null) return null;
  final String base = switch (cause) {
    ReconnectCause.connectFailed => l10n.radioReconnectReasonConnectFailed,
    ReconnectCause.transportLost => l10n.radioReconnectReasonTransportLost,
    ReconnectCause.iqTimeout => l10n.radioReconnectReasonIqTimeout,
    ReconnectCause.reconnectFailed => l10n.radioReconnectReasonReconnectFailed,
  };
  final int attempts = source.reconnectAttempt;
  final int delaySeconds = source.reconnectDelaySeconds;
  if (attempts > 0 && delaySeconds > 0) {
    return l10n.radioReconnectRetryDetail(base, delaySeconds, attempts);
  }
  return base;
}
