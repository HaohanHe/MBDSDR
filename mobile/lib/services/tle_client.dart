import 'dart:async';
import 'dart:io';

import 'package:mbdsdr_mobile/astro/tle.dart';

/// Celestrak 卫星分组（与 gp.php?GROUP= 对应）。
///
/// 不含 `noaa`：Celestrak 的 gp.php 没有这个分组名（实测会回
/// `GROUP=noaa not found`）。NOAA 极轨气象星本来就在 `weather` 组里，
/// 再挂一个注定失败的分组只会把英文报错糊到用户脸上。
enum TleGroup {
  stations,
  amateur,
  weather,
  gnss;

  /// Celestrak 分组名。
  String get query => switch (this) {
    TleGroup.stations => 'stations',
    TleGroup.amateur => 'amateur',
    TleGroup.weather => 'weather',
    // GNSS 导航星座合集（GPS/GLONASS/Galileo/BeiDou），供在视导航星预测。
    TleGroup.gnss => 'gnss',
  };
}

/// TLE 拉取失败原因分类：UI 按此映射本地化文案，message 保留中文兜底/工具输出。
enum TleFetchErrorKind { timeout, httpStatus, empty, parse, network }

/// TLE 拉取失败时抛出的诚实异常（无静默回退、无假数据）。
class TleFetchException implements Exception {
  TleFetchException(this.message, [this.cause,
      this.kind = TleFetchErrorKind.network, this.statusCode]);

  final String message;
  final Object? cause;
  final TleFetchErrorKind kind;
  final int? statusCode;

  @override
  String toString() => cause == null
      ? 'TleFetchException: $message'
      : 'TleFetchException: $message ($cause)';
}

/// 随包离线 TLE 快照（assets/tle）；联网失败时兜底，UI 必须注明离线与抓取时间。
class TleOfflineSnapshot {
  const TleOfflineSnapshot({required this.asOfUtc, required this.texts});

  final DateTime asOfUtc;
  final Map<TleGroup, String> texts;
}

/// 从 Celestrak 拉取 TLE 并做内存缓存。
///
/// 仅使用 dart:io [HttpClient]，15s 超时；不内置任何密钥/坐标。
class TleClient {
  TleClient({
    HttpClient? httpClient,
    this.userAgent = 'mbdsdr-sky/1.0',
    this.offlineLoader,
    this.offlineFallbackAfter = const Duration(seconds: 4),
  }) : _http = httpClient ?? HttpClient();

  static const String _baseUrl = 'https://celestrak.org/NORAD/elements/gp.php';
  static const Duration timeout = Duration(seconds: 15);

  final HttpClient _http;
  final String userAgent;

  /// 离线兜底加载器（页面层从 assets/tle 读取）；null = 不启用离线兜底。
  final Future<TleOfflineSnapshot?> Function()? offlineLoader;

  /// 提供随包离线快照时的在线等待上限：超过即先用离线快照（标离线），
  /// 不让 15s 网络超时拖住星图卫星/过境首屏（弱网/离线快速可用）。
  final Duration offlineFallbackAfter;

  final Set<TleGroup> _offline = <TleGroup>{};
  TleOfflineSnapshot? _offlineSnapshotLoaded;

  /// 该分组最近一次是否由离线快照兜底（联网失败）。
  bool usedOffline(TleGroup group) => _offline.contains(group);

  /// 上次成功拉取的分组 -> TLE 列表。
  final Map<TleGroup, List<Tle>> _cache = <TleGroup, List<Tle>>{};

  /// 各分组上次成功拉取时间（UTC）；未拉取为 null。
  final Map<TleGroup, DateTime> _lastUpdated = <TleGroup, DateTime>{};

  /// 已缓存的某分组 TLE（可能为空列表）；从未拉取返回 null。
  List<Tle>? cached(TleGroup group) => _cache[group];

  /// 某分组上次成功拉取时间。
  DateTime? lastUpdated(TleGroup group) => _lastUpdated[group];

  /// 拉取某分组 TLE。成功写入缓存并返回；联网失败且启用了离线兜底时返回
  /// 随包快照（[usedOffline] 为 true，lastUpdated 记快照抓取时间）；
  /// 无兜底可用时抛 [TleFetchException]。
  Future<List<Tle>> fetch(TleGroup group) async {
    try {
      final Future<List<Tle>> online = _fetchOnline(group);
      final List<Tle> result = offlineLoader != null
          ? await online.timeout(offlineFallbackAfter)
          : await online;
      _offline.remove(group);
      return result;
    } on TimeoutException catch (e) {
      final List<Tle>? fallback = await _loadOffline(group);
      if (fallback == null) {
        throw TleFetchException('获取卫星轨道数据超时，请检查网络后重试', e,
            TleFetchErrorKind.timeout);
      }
      _offline.add(group);
      _cache[group] = fallback;
      return fallback;
    } on TleFetchException {
      final List<Tle>? fallback = await _loadOffline(group);
      if (fallback == null) rethrow;
      _offline.add(group);
      _cache[group] = fallback;
      return fallback;
    }
  }

  Future<List<Tle>> _fetchOnline(TleGroup group) async {
    final uri = Uri.parse('$_baseUrl?GROUP=${group.query}&FORMAT=tle');
    try {
      final req = await _http.getUrl(uri).timeout(timeout);
      req.headers.set(HttpHeaders.userAgentHeader, userAgent);
      final resp = await req.close().timeout(timeout);
      final chunks = <String>[];
      await for (final data in resp.timeout(timeout)) {
        chunks.add(String.fromCharCodes(data));
      }
      final text = chunks.join();
      if (resp.statusCode != HttpStatus.ok) {
        throw TleFetchException('获取卫星轨道数据失败（服务器返回 ${resp.statusCode}），请稍后重试',
            null, TleFetchErrorKind.httpStatus, resp.statusCode);
      }
      if (text.trim().isEmpty) {
        throw TleFetchException('获取卫星轨道数据失败（返回内容为空），请稍后重试',
            null, TleFetchErrorKind.empty);
      }
      final result = Tle.parseBatch(text);
      if (result.isEmpty) {
        throw TleFetchException('获取卫星轨道数据失败（内容无法解析），请稍后重试',
            null, TleFetchErrorKind.parse);
      }
      _cache[group] = result;
      _lastUpdated[group] = DateTime.now().toUtc();
      return result;
    } on TimeoutException {
      throw TleFetchException('获取卫星轨道数据超时（${timeout.inSeconds} 秒），请检查网络后重试',
          null, TleFetchErrorKind.timeout);
    } on TleFetchException {
      rethrow;
    } catch (e) {
      throw TleFetchException('获取卫星轨道数据失败，请检查网络后重试', e,
          TleFetchErrorKind.network);
    }
  }

  Future<List<Tle>?> _loadOffline(TleGroup group) async {
    final loader = offlineLoader;
    if (loader == null) return null;
    TleOfflineSnapshot? snapshot = _offlineSnapshotLoaded;
    if (snapshot == null) {
      try {
        snapshot = await loader();
      } catch (_) {
        snapshot = null;
      }
      _offlineSnapshotLoaded = snapshot;
    }
    final String? text = snapshot?.texts[group];
    if (text == null || text.trim().isEmpty) return null;
    final List<Tle> parsed = Tle.parseBatch(text);
    if (parsed.isEmpty) return null;
    _lastUpdated[group] = snapshot!.asOfUtc;
    return parsed;
  }

  /// 释放底层 client。
  void close() => _http.close(force: true);
}
