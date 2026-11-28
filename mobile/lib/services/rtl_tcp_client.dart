// rtl_tcp 客户端 —— 真实协议实现（参考 osmo.com/osmocom rtl_tcp 公开协议）。
//
// 协议要点（来自 rtl_tcp 服务端约定）：
//   * 连接后先收 12 字节问候头：magic='RTL0' + 4 字节 tuner type + 4 字节 gain count。
//   * 问候头之后才是服务端持续推送的 uint8 交错 IQ 字节流（I,Q,I,Q,…），
//     每字节为无符号 8-bit 软采样，按 (b - 127.5) / 127.5 归一化到 [-1, 1]。
//   * 下行命令均为 5 字节：1 字节命令号 + 4 字节大端 uint32 参数。
//
// 本类用 dart:io 的 Socket 直连，不依赖任何第三方 SDR 库。
library;

import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import '../dsp/iq.dart';
import '../models/radio_state.dart';

/// rtl_tcp 命令号（与服务端 rtl_tcp.c 一致）。
abstract final class RtlTcpCommand {
  static const int setFrequency = 0x01;
  static const int setSampleRate = 0x02;
  static const int setGainMode = 0x03; // 0=自动, 1=手动
  static const int setGain = 0x04; // 单位 0.1 dB
  static const int setFreqCorrection = 0x05; // PPM
  static const int setIfGain = 0x06;
  static const int setAgcMode = 0x08; // 1=开
  static const int setDirectSampling = 0x09; // 0=关, 1=I, 2=Q
  static const int setGainByIndex = 0x0d;
  static const int setBiasTee = 0x0e; // 1=开
}

/// 真实 rtl_tcp 连接。生命周期：构造 → [connect] → 收发 → [disconnect]。
class RtlTcpClient {
  Socket? _socket;
  StreamSubscription<Uint8List>? _sub;
  Completer<void>? _handshake;

  ConnectionStatus _status = ConnectionStatus.disconnected;
  String? _lastError;

  /// 上一次错误描述（[ConnectionStatus.error] 时有效）。
  String? get lastError => _lastError;

  ConnectionStatus get status => _status;

  final _statusCtrl = StreamController<ConnectionStatus>.broadcast();
  final _iqCtrl = StreamController<IqBlock>.broadcast();

  /// 连接状态变化广播。
  Stream<ConnectionStatus> get onStatusChanged => _statusCtrl.stream;

  /// 解码后的 IQ 采样块流。Socket 异常会作为 error 事件发到本流。
  Stream<IqBlock> get iqStream => _iqCtrl.stream;

  // ------------------------------------------------------------- 协议编码

  /// 构造一条 5 字节 rtl_tcp 命令：1 字节命令号 + 4 字节大端 uint32 参数。
  /// 纯函数，便于单测。
  static Uint8List buildCommand(int cmd, int param) {
    final buf = Uint8List(5);
    buf[0] = cmd & 0xFF;
    // 大端（network order）写入 32 位无符号参数。
    buf[1] = (param >>> 24) & 0xFF;
    buf[2] = (param >>> 16) & 0xFF;
    buf[3] = (param >>> 8) & 0xFF;
    buf[4] = param & 0xFF;
    return buf;
  }

  /// 把一段**偶数长度**的交错 uint8 IQ 字节解码为归一化 I/Q 浮点。
  /// 纯函数，便于单测。奇数字节的拼包由 [RtlTcpClient] 在流里处理。
  static ({Float32List i, Float32List q}) decodeIq(Uint8List bytes) {
    final pairCount = bytes.length ~/ 2;
    final i = Float32List(pairCount);
    final q = Float32List(pairCount);
    for (var n = 0; n < pairCount; n++) {
      final ib = bytes[n * 2];
      final qb = bytes[n * 2 + 1];
      i[n] = (ib - 127.5) / 127.5;
      q[n] = (qb - 127.5) / 127.5;
    }
    return (i: i, q: q);
  }

  // ------------------------------------------------------------- 连接

  /// 连接到 rtl_tcp 服务端。完整校验 12 字节 RTL0 问候头后才开始接收 IQ 流。
  Future<void> connect(String host, int port) async {
    if (_status == ConnectionStatus.connecting ||
        _status == ConnectionStatus.connected) {
      return;
    }
    _setStatus(ConnectionStatus.connecting);
    final handshake = Completer<void>();
    _handshake = handshake;
    Socket? openedSocket;
    StreamSubscription<Uint8List>? subscription;
    try {
      // Socket 保存在 _socket，由 disconnect()/dispose() 关闭（close_sinks 无法跨方法追踪）。
      // ignore: close_sinks
      final socket = await Socket.connect(host, port);
      openedSocket = socket;
      // rtl_tcp 是持续大流量上行，关闭 nagle 以降低延迟。
      socket.setOption(SocketOption.tcpNoDelay, true);
      _socket = socket;

      const greetingLength = 12;
      final greeting = BytesBuilder(copy: false);
      var greetingComplete = false;

      // 问候头与 IQ 均按任意 TCP 分片/粘包处理；IQ 最多携带 1 个未配对字节。
      Uint8List carry = Uint8List(0);
      subscription = socket.listen(
        (data) {
          // 握手已失败时不再接受迟到的数据，避免错误后仍发布 IQ。
          if (handshake.isCompleted && !greetingComplete) return;
          if (_status == ConnectionStatus.error ||
              _status == ConnectionStatus.disconnected) {
            return;
          }
          var payload = data;
          if (!greetingComplete) {
            greeting.add(data);
            if (greeting.length < greetingLength) return;
            final header = greeting.takeBytes();
            if (header[0] != 0x52 ||
                header[1] != 0x54 ||
                header[2] != 0x4c ||
                header[3] != 0x30) {
              final magic = String.fromCharCodes(header.sublist(0, 4));
              final message = 'rtl_tcp 握手失败: magic="$magic"（期望 RTL0）';
              final error = StateError(message);
              _fail(message);
              handshake.completeError(error, StackTrace.current);
              socket.destroy();
              return;
            }
            greetingComplete = true;
            handshake.complete();
            payload = Uint8List.sublistView(header, greetingLength);
          }

          final total = Uint8List(carry.length + payload.length)
            ..setRange(0, carry.length, carry)
            ..setRange(carry.length, carry.length + payload.length, payload);
          final pairCount = total.length ~/ 2;
          final used = pairCount * 2;
          if (pairCount > 0) {
            final iqBytes = Uint8List.sublistView(total, 0, used);
            final decoded = decodeIq(iqBytes);
            _iqCtrl.add(
              IqBlock(i: decoded.i, q: decoded.q, timestamp: DateTime.now()),
            );
          }
          carry = used < total.length
              ? Uint8List.sublistView(total, used)
              : Uint8List(0);
        },
        onError: (Object e, StackTrace st) {
          if (!handshake.isCompleted) {
            handshake.completeError(e, st);
            return;
          }
          _fail('Socket 错误: $e');
          _iqCtrl.addError(e, st);
        },
        onDone: () {
          // 主动 disconnect 会先 cancel 订阅；未完成握手就关闭是连接失败，不能
          // 伪装成已连接后断流，也不能把半个问候头发布成 IQ。
          if (!handshake.isCompleted) {
            const message = 'rtl_tcp 握手未完成: 对端关闭了连接';
            _fail(message);
            handshake.completeError(StateError(message), StackTrace.current);
            return;
          }
          // 握手完成后对端关闭：视为传输中断，通知上层自动重连。
          if (_status == ConnectionStatus.connected ||
              _status == ConnectionStatus.connecting) {
            _setStatus(ConnectionStatus.disconnected);
            _iqCtrl.addError(
              StateError('rtl_tcp 对端关闭了连接'),
              StackTrace.current,
            );
          }
        },
        cancelOnError: false,
      );
      _sub = subscription;
      await handshake.future;
      if (identical(_handshake, handshake)) _handshake = null;
      _setStatus(ConnectionStatus.connected);
    } catch (e, st) {
      final current = identical(_handshake, handshake);
      if (current) _handshake = null;
      if (identical(_socket, openedSocket)) _socket = null;
      await subscription?.cancel();
      if (identical(_sub, subscription)) _sub = null;
      openedSocket?.destroy();
      // 用户断开/新一轮连接已接管时，迟到的旧握手错误不得覆盖新状态。
      if (current) {
        _fail('连接失败: $e');
        if (!_iqCtrl.isClosed) _iqCtrl.addError(e, st);
      }
    }
  }

  void _setStatus(ConnectionStatus s) {
    _status = s;
    if (!_statusCtrl.isClosed) _statusCtrl.add(s);
  }

  void _fail(String msg) {
    _lastError = msg;
    _setStatus(ConnectionStatus.error);
  }

  Future<void> _send(int cmd, int param) async {
    final socket = _socket;
    if (socket == null || _status != ConnectionStatus.connected) {
      throw StateError('rtl_tcp 未连接，无法发送命令 0x${cmd.toRadixString(16)}');
    }
    socket.add(buildCommand(cmd, param));
    await socket.flush();
  }

  // ------------------------------------------------------------- 调谐命令

  /// 调谐频率（Hz）。
  Future<void> setFrequencyHz(int hz) =>
      _send(RtlTcpCommand.setFrequency, hz);

  /// 采样率（Hz）。
  Future<void> setSampleRateHz(int hz) =>
      _send(RtlTcpCommand.setSampleRate, hz);

  /// 增益模式：true=自动，false=手动。
  Future<void> setGainMode({required bool automatic}) =>
      _send(RtlTcpCommand.setGainMode, automatic ? 0 : 1);

  /// 手动增益（dB），内部换算为 0.1 dB 单位取整。
  Future<void> setGainDb(double db) =>
      _send(RtlTcpCommand.setGain, (db * 10).round());

  /// 频率校正（PPM）。
  Future<void> setPpm(int ppm) =>
      _send(RtlTcpCommand.setFreqCorrection, ppm);

  /// 板载 AGC：true=开。
  Future<void> setAgcMode({required bool on}) =>
      _send(RtlTcpCommand.setAgcMode, on ? 1 : 0);

  /// IF 增益（0.1 dB 单位）。
  Future<void> setIfGain(int tenthsDb) =>
      _send(RtlTcpCommand.setIfGain, tenthsDb);

  /// 按增益 index 设置增益（0.1 dB 单位）。
  Future<void> setGainByIndex(int index, int tenthsDb) =>
      _send(RtlTcpCommand.setGainByIndex, (index << 16) | (tenthsDb & 0xFFFF));

  /// bias-T 供电：true=开。
  Future<void> setBiasTee({required bool on}) =>
      _send(RtlTcpCommand.setBiasTee, on ? 1 : 0);

  // ------------------------------------------------------------- 断开

  /// 关闭并销毁 Socket，释放资源。
  Future<void> disconnect() async {
    final handshake = _handshake;
    _handshake = null;
    if (handshake != null && !handshake.isCompleted) {
      handshake.completeError(
        StateError('rtl_tcp 连接在握手完成前已取消'),
        StackTrace.current,
      );
    }
    await _sub?.cancel();
    _sub = null;
    final socket = _socket;
    _socket = null;
    if (socket != null) {
      try {
        socket.destroy();
      } catch (_) {
        // destroy 幂等，忽略。
      }
    }
    _setStatus(ConnectionStatus.disconnected);
  }

  /// 释放控制器（本对象不可复用后调用）。
  Future<void> dispose() async {
    await disconnect();
    await _statusCtrl.close();
    await _iqCtrl.close();
  }
}
