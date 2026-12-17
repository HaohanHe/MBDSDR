// 离线 TLE 兜底契约：联网失败且提供随包快照时返回快照并标注离线时间；
// 没有快照时仍然抛可读的 TleFetchException（不静默吞错、不伪造）。
import 'dart:async';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/services/tle_client.dart';

/// 任何网络调用直接抛 SocketException，模拟无网/被墙。
class _OfflineHttp implements HttpClient {
  @override
  void close({bool force = false}) {}

  @override
  dynamic noSuchMethod(Invocation invocation) =>
      throw const SocketException('offline test');
}

/// 网络请求永久挂起（模拟弱网/被墙但连接不立即报错）。
class _HangingHttp implements HttpClient {
  @override
  void close({bool force = false}) {}

  @override
  dynamic noSuchMethod(Invocation invocation) {
    if (invocation.memberName == #getUrl) {
      return Completer<HttpClientRequest>().future;
    }
    return Completer<dynamic>().future;
  }
}

void main() {
  const String l1 =
      '1 25544U 98067A   26350.50000000  .00004895  00000+0  94037-4 0  9994';
  const String l2 =
      '2 25544  51.6313 118.5015 0007032 134.3916 225.7650 15.49892512599995';
  const String tleText = '$l1\n$l2\n';

  test('联网失败且无离线兜底：抛 TleFetchException，不标记离线', () async {
    final TleClient client = TleClient(httpClient: _OfflineHttp());
    await expectLater(
      client.fetch(TleGroup.stations),
      throwsA(isA<TleFetchException>()),
    );
    expect(client.usedOffline(TleGroup.stations), isFalse);
    expect(client.cached(TleGroup.stations), isNull);
    client.close();
  });

  test('联网挂起且提供离线快照：等待上限后快速返回离线快照并标记离线', () async {
    final DateTime asOf = DateTime.utc(2026, 12, 16, 19, 54, 30);
    final TleClient client = TleClient(
      httpClient: _HangingHttp(),
      offlineFallbackAfter: const Duration(milliseconds: 30),
      offlineLoader: () async => TleOfflineSnapshot(
        asOfUtc: asOf,
        texts: const <TleGroup, String>{TleGroup.stations: tleText},
      ),
    );
    final list = await client.fetch(TleGroup.stations);
    expect(list, hasLength(1));
    expect(client.usedOffline(TleGroup.stations), isTrue);
    expect(client.lastUpdated(TleGroup.stations), asOf);
    client.close();
  });

  test('联网失败时使用随包离线快照并记录快照抓取时间', () async {
    final DateTime asOf = DateTime.utc(2026, 12, 16, 19, 54, 30);
    int loaderCalls = 0;
    final TleClient client = TleClient(
      httpClient: _OfflineHttp(),
      offlineLoader: () async {
        loaderCalls += 1;
        return TleOfflineSnapshot(
          asOfUtc: asOf,
          texts: const <TleGroup, String>{TleGroup.stations: tleText},
        );
      },
    );
    final list = await client.fetch(TleGroup.stations);
    expect(list, hasLength(1));
    expect(client.usedOffline(TleGroup.stations), isTrue);
    expect(client.lastUpdated(TleGroup.stations), asOf);
    expect(client.cached(TleGroup.stations), hasLength(1));
    // 快照只加载一次。
    await client.fetch(TleGroup.stations);
    expect(loaderCalls, 1);
    // 没有对应分组的快照仍然抛错。
    await expectLater(
      client.fetch(TleGroup.gnss),
      throwsA(isA<TleFetchException>()),
    );
    expect(client.usedOffline(TleGroup.gnss), isFalse);
    client.close();
  });
}
