// GNSS 定位融合器：把逐帧 NMEA 记录合并成一个最新 fix 快照。
//
// 诚实红线（移植自 serial_gnss.py SerialGNSSReader.get_fix）：
//  - 收到合法 NMEA → source="real"，但 GGA fixQuality=0 / RMC status=V 时
//    坐标保持 null（"收到语句但未定位"），绝不返回 (0,0)；
//  - 超过 [fixStale]（默认 10s）无新语句 → 显式退化为 source="none"、坐标全 null，
//    杜绝旧坐标残留。
library;

import 'nmea_parser.dart';

/// 最新融合 fix 快照。
class GnssFix {
  const GnssFix({
    required this.source,
    this.latitude,
    this.longitude,
    this.altitudeM,
    this.satellites,
    this.hdop,
    this.speedKmh,
    this.courseDeg,
    this.utcTime,
    this.fixQuality = 0,
  });

  /// "none"（无数据/过期）/ "real"（收到合法语句，即便未定）。
  final String source;

  final double? latitude;
  final double? longitude;
  final double? altitudeM;
  final int? satellites;
  final double? hdop;
  final double? speedKmh;
  final double? courseDeg;
  final String? utcTime;

  /// 0=无,1=GPS,2=DGPS,4/5=RTK。
  final int fixQuality;

  bool get hasFix => source == 'real' && latitude != null && longitude != null;

  static const GnssFix empty = GnssFix(source: 'none');
}

/// 把 NMEA 的 `hhmmss[.sss]` UTC 字段还原为完整 UTC 时刻。
///
/// NMEA RMC/GGA 本身不带日期，因此以接收时刻所在日期为基准，并从前一日/当日/
/// 后一日中选差值最小者，正确处理跨午夜。非法或缺失时间返回 null，调用方
/// 不得用快照生成时间顶替观测时间。
DateTime? parseNmeaUtc(String? raw, DateTime receivedUtc) {
  if (raw == null) return null;
  final Match? match = RegExp(
    r'^(\d{2})(\d{2})(\d{2})(?:\.(\d{1,6}))?$',
  ).firstMatch(raw.trim());
  if (match == null) return null;
  final int hour = int.parse(match.group(1)!);
  final int minute = int.parse(match.group(2)!);
  final int second = int.parse(match.group(3)!);
  if (hour > 23 || minute > 59 || second > 60) return null;
  final String fraction = (match.group(4) ?? '').padRight(6, '0');
  final int microsecond = fraction.isEmpty ? 0 : int.parse(fraction);
  final DateTime received = receivedUtc.toUtc();
  final DateTime base = DateTime.utc(
    received.year,
    received.month,
    received.day,
    hour,
    minute,
    second.clamp(0, 59),
    microsecond ~/ 1000,
    microsecond % 1000,
  );
  DateTime? nearest;
  Duration? nearestDistance;
  for (final int dayOffset in <int>[-1, 0, 1]) {
    final DateTime candidate = DateTime.utc(
      base.year,
      base.month,
      base.day + dayOffset,
      base.hour,
      base.minute,
      base.second,
      base.millisecond,
      base.microsecond,
    );
    final Duration distance = candidate.difference(received).abs();
    if (nearestDistance == null || distance < nearestDistance) {
      nearest = candidate;
      nearestDistance = distance;
    }
  }
  return nearest;
}

/// 合并逐帧 NMEA → 最新 fix。可注入时钟便于测试过期逻辑。
class GnssFixMerger {
  GnssFixMerger({
    DateTime Function()? clock,
    this.fixStale = const Duration(seconds: 10),
  }) : _now = clock ?? DateTime.now;

  final DateTime Function() _now;
  final Duration fixStale;

  GnssFix _fix = GnssFix.empty;
  DateTime? _lastSeen;

  /// 最近一帧 GSA（按 talker 缓存），供天空图。
  final Map<String, GsaRecord> latestGsa = {};

  /// 最近一帧聚合完成的 GSV（按 talker 缓存），供天空图。
  final Map<String, GsvRecord> latestGsv = {};

  /// 喂入一条解析后的 NMEA 记录。
  void feed(NmeaRecord rec) {
    // 天空图语句只更新缓存，不延续定位快照有效期。
    if (rec is! GsaRecord && rec is! GsvRecord) {
      _lastSeen = _now();
    }
    if (rec is GgaRecord) {
      final gga = rec;
      final hasPosition = gga.latitude != null && gga.longitude != null;
      final quality = hasPosition ? gga.fixQuality : 0;
      _lastSeen = _now();
      if (quality == 0) {
        _fix = GnssFix(
          source: 'real',
          satellites: gga.satellites,
          hdop: gga.hdop,
          utcTime: gga.utcTime.isEmpty ? _fix.utcTime : gga.utcTime,
          fixQuality: 0,
        );
      } else {
        _fix = GnssFix(
          source: 'real',
          latitude: gga.latitude,
          longitude: gga.longitude,
          altitudeM: gga.altitudeM,
          satellites: gga.satellites,
          hdop: gga.hdop,
          speedKmh: _fix.speedKmh,
          courseDeg: _fix.courseDeg,
          utcTime: gga.utcTime.isEmpty ? _fix.utcTime : gga.utcTime,
          fixQuality: quality,
        );
      }
    } else if (rec is RmcRecord) {
      final rmc = rec;
      final hasRmcPosition =
          rmc.valid && rmc.latitude != null && rmc.longitude != null;
      _fix = GnssFix(
        source: 'real',
        // status=V 是显式无定位态：坐标及依附于旧 fix 的字段全部清空。
        latitude: rmc.valid ? rmc.latitude : null,
        longitude: rmc.valid ? rmc.longitude : null,
        altitudeM: rmc.valid ? _fix.altitudeM : null,
        satellites: _fix.satellites,
        hdop: _fix.hdop,
        speedKmh: rmc.valid ? (rmc.speedKmh ?? _fix.speedKmh) : null,
        courseDeg: rmc.valid ? (rmc.courseDeg ?? _fix.courseDeg) : null,
        utcTime: rmc.utcTime.isEmpty ? _fix.utcTime : rmc.utcTime,
        // RMC 不含 GGA 的精细质量位；失效后恢复只保守声明 GPS fix。
        fixQuality: hasRmcPosition
            ? (_fix.fixQuality == 0 ? 1 : _fix.fixQuality)
            : 0,
      );
    } else if (rec is VtgRecord) {
      final vtg = rec;
      _fix = GnssFix(
        source: 'real',
        latitude: _fix.latitude,
        longitude: _fix.longitude,
        altitudeM: _fix.altitudeM,
        satellites: _fix.satellites,
        hdop: _fix.hdop,
        speedKmh: vtg.speedKmh ?? _fix.speedKmh,
        courseDeg: vtg.courseDeg ?? _fix.courseDeg,
        utcTime: _fix.utcTime,
        fixQuality: _fix.fixQuality,
      );
    } else if (rec is GsaRecord) {
      latestGsa[rec.talker] = rec;
    } else if (rec is GsvRecord) {
      latestGsv[rec.talker] = rec;
    }
  }

  /// 最新 fix 快照。超过 [fixStale] 无新语句 → 返回 [GnssFix.empty]。
  GnssFix getFix() {
    final last = _lastSeen;
    if (last == null || _now().difference(last) > fixStale) {
      return GnssFix.empty;
    }
    return _fix;
  }
}
