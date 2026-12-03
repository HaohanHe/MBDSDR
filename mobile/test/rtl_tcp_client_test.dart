// rtl_tcp 协议字节自检（纯函数，无需真实硬件）。
library;

import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/dsp/iq.dart';
import 'package:mbdsdr_mobile/models/radio_state.dart';
import 'package:mbdsdr_mobile/services/rtl_tcp_client.dart';

void main() {
  group('buildCommand', () {
    test('设频率 100_000_000 Hz 为正确大端字节', () {
      // 100_000_000 = 0x05F5E100。
      final cmd = RtlTcpClient.buildCommand(0x01, 100000000);
      expect(cmd, hasLength(5));
      expect(cmd[0], 0x01);
      expect(cmd[1], 0x05);
      expect(cmd[2], 0xF5);
      expect(cmd[3], 0xE1);
      expect(cmd[4], 0x00);
    });

    test('增益 20.0 dB → 200 (0xC8)', () {
      final tenths = (20.0 * 10).round(); // 200
      final cmd = RtlTcpClient.buildCommand(0x04, tenths);
      expect(cmd[0], 0x04);
      expect(cmd[1], 0x00);
      expect(cmd[2], 0x00);
      expect(cmd[3], 0x00);
      expect(cmd[4], 0xC8);
    });

    test('设采样率 2.048 MS/s 大端', () {
      // 2_048_000 = 0x001F4000。
      final cmd = RtlTcpClient.buildCommand(0x02, 2048000);
      expect(cmd[1], 0x00);
      expect(cmd[2], 0x1F);
      expect(cmd[3], 0x40);
      expect(cmd[4], 0x00);
    });

    test('AGC 开 / bias-T 开', () {
      final agc = RtlTcpClient.buildCommand(0x08, 1);
      expect(agc, [0x08, 0, 0, 0, 0x01]);
      final bias = RtlTcpClient.buildCommand(0x0e, 1);
      expect(bias, [0x0e, 0, 0, 0, 0x01]);
    });
  });

  group('decodeIq', () {
    test('交错 uint8 → 归一化浮点', () {
      // I=128 (~0), Q=0 (-1); I=255 (+1), Q=127 (~0)。
      final bytes = Uint8List.fromList([128, 0, 255, 127]);
      final decoded = RtlTcpClient.decodeIq(bytes);
      expect(decoded.i.length, 2);
      expect(decoded.q.length, 2);
      // (128-127.5)/127.5
      expect(decoded.i[0], closeTo(0.5 / 127.5, 1e-6));
      expect(decoded.q[0], closeTo((0 - 127.5) / 127.5, 1e-6));
      expect(decoded.i[1], closeTo((255 - 127.5) / 127.5, 1e-6));
      expect(decoded.q[1], closeTo((127 - 127.5) / 127.5, 1e-6));
    });

    test('中性字节 127/128 近似 0', () {
      final decoded = RtlTcpClient.decodeIq(Uint8List.fromList([127, 128]));
      expect(decoded.i[0].abs() < 0.01, isTrue);
      expect(decoded.q[0].abs() < 0.01, isTrue);
    });
  });

  group('RTL0 握手与 IQ 分帧', () {
    const greeting = <int>[
      0x52, 0x54, 0x4c, 0x30, // RTL0
      0x00, 0x00, 0x00, 0x01, // tuner type
      0x00, 0x00, 0x00, 0x02, // tuner gain count
    ];
    const iqBytes = <int>[128, 0, 255, 127];

    late ServerSocket server;
    late RtlTcpClient client;
    late StreamSubscription<IqBlock> iqSub;
    final blocks = <IqBlock>[];
    final errors = <Object>[];
    Socket? peer;

    setUp(() async {
      server = await ServerSocket.bind(InternetAddress.loopbackIPv4, 0);
      client = RtlTcpClient();
      blocks.clear();
      errors.clear();
      peer = null;
      iqSub = client.iqStream.listen(blocks.add, onError: errors.add);
    });

    tearDown(() async {
      peer?.destroy();
      await client.dispose();
      await iqSub.cancel();
      await server.close();
    });

    Future<Socket> acceptPeer() async {
      peer = await server.first;
      peer!.setOption(SocketOption.tcpNoDelay, true);
      return peer!;
    }

    Future<void> writeChunk(Socket socket, List<int> bytes) async {
      socket.add(bytes);
      await socket.flush();
      // 让分片在接收端形成独立事件；仍由协议层负责处理任意实际分片。
      await Future<void>.delayed(const Duration(milliseconds: 10));
    }

    void expectMeasuredIq(IqBlock block) {
      expect(block.i, hasLength(2));
      expect(block.q, hasLength(2));
      expect(block.i[0], closeTo(0.5 / 127.5, 1e-6));
      expect(block.q[0], closeTo(-1, 1e-6));
      expect(block.i[1], closeTo(1, 1e-6));
      expect(block.q[1], closeTo(-0.5 / 127.5, 1e-6));
    }

    test('问候头分片：完整 RTL0 之前不发布 IQ', () async {
      final accepted = acceptPeer();
      final connecting = client.connect('127.0.0.1', server.port);
      final socket = await accepted;

      await writeChunk(socket, greeting.sublist(0, 6));
      expect(blocks, isEmpty);

      await writeChunk(socket, greeting.sublist(6));
      await connecting.timeout(const Duration(seconds: 2));
      expect(client.status, ConnectionStatus.connected);
      expect(blocks, isEmpty);

      await writeChunk(socket, iqBytes);
      await Future<void>.delayed(const Duration(milliseconds: 20));
      expect(errors, isEmpty);
      expect(blocks, hasLength(1));
      expectMeasuredIq(blocks.single);
    });

    test('头和 IQ 同包：12 字节问候头不得解码为采样', () async {
      final accepted = acceptPeer();
      final connecting = client.connect('127.0.0.1', server.port);
      final socket = await accepted;

      socket.add([...greeting, ...iqBytes]);
      await socket.flush();
      await connecting.timeout(const Duration(seconds: 2));
      await Future<void>.delayed(const Duration(milliseconds: 20));

      expect(client.status, ConnectionStatus.connected);
      expect(errors, isEmpty);
      expect(blocks, hasLength(1));
      expectMeasuredIq(blocks.single);
    });

    test('半个 IQ 跨包：奇数字节保留到下一包', () async {
      final accepted = acceptPeer();
      final connecting = client.connect('127.0.0.1', server.port);
      final socket = await accepted;

      await writeChunk(socket, [...greeting, iqBytes.first]);
      await connecting.timeout(const Duration(seconds: 2));
      expect(blocks, isEmpty);

      await writeChunk(socket, iqBytes.sublist(1));
      await Future<void>.delayed(const Duration(milliseconds: 20));
      expect(errors, isEmpty);
      expect(blocks, hasLength(1));
      expectMeasuredIq(blocks.single);
    });

    test('坏 magic 进入 error 且不发布伪 IQ', () async {
      final accepted = acceptPeer();
      final connecting = client.connect('127.0.0.1', server.port);
      final socket = await accepted;

      await writeChunk(socket, [
        0x4e,
        0x4f,
        0x50,
        0x45,
        ...greeting.sublist(4),
        ...iqBytes,
      ]);
      await connecting.timeout(const Duration(seconds: 2));
      await Future<void>.delayed(const Duration(milliseconds: 20));

      expect(client.status, ConnectionStatus.error);
      expect(client.lastError, contains('magic'));
      expect(errors, isNotEmpty);
      expect(blocks, isEmpty);
    });

    test('未完整握手就关闭进入 error 且不发布伪 IQ', () async {
      final accepted = acceptPeer();
      final connecting = client.connect('127.0.0.1', server.port);
      final socket = await accepted;

      await writeChunk(socket, greeting.sublist(0, 7));
      socket.destroy();
      await connecting.timeout(const Duration(seconds: 2));
      await Future<void>.delayed(const Duration(milliseconds: 20));

      expect(client.status, ConnectionStatus.error);
      expect(client.lastError, contains('握手未完成'));
      expect(errors, isNotEmpty);
      expect(blocks, isEmpty);
    });

    test('握手等待期间断开：connect 不永久挂起', () async {
      final accepted = acceptPeer();
      final connecting = client.connect('127.0.0.1', server.port);
      await accepted;

      await client.disconnect();
      await connecting.timeout(const Duration(seconds: 2));
      expect(client.status, ConnectionStatus.disconnected);
      expect(blocks, isEmpty);
    });

    test('未连接时发送命令抛出而非静默成功', () async {
      await expectLater(client.setFrequencyHz(145000000), throwsStateError);
      expect(client.status, ConnectionStatus.disconnected);
    });
  });
}
