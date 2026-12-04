import 'dart:math' as math;

/// P2-06 手机远程天空快照。只保留绘制所需字段，不携带站址坐标、录音或控制能力。
class RemoteSkyView {
  const RemoteSkyView({
    required this.centerAz,
    required this.centerAlt,
    required this.fovDeg,
    required this.rotation,
  });

  final double centerAz;
  final double centerAlt;
  final double fovDeg;
  final double rotation;
}

class RemoteSkyPoint {
  const RemoteSkyPoint({
    required this.name,
    required this.type,
    required this.azDeg,
    required this.altDeg,
    this.mag,
    this.frequencyHz,
    this.opticalVisible,
    this.sunlit,
  });

  final String name;
  final String type;
  final double azDeg;
  final double altDeg;
  final double? mag;
  final double? frequencyHz;
  final bool? opticalVisible;
  final bool? sunlit;
}

class RemoteSkySnapshot {
  const RemoteSkySnapshot({
    required this.atUnix,
    required this.view,
    required this.stars,
    required this.bodies,
    required this.objects,
    required this.ageSeconds,
    required this.stale,
  });

  final double atUnix;
  final RemoteSkyView view;
  final List<RemoteSkyPoint> stars;
  final List<RemoteSkyPoint> bodies;
  final List<RemoteSkyPoint> objects;
  final double? ageSeconds;
  final bool stale;

  static double _number(Object? value, String field) {
    final double? parsed = value is num ? value.toDouble() : double.tryParse('$value');
    if (parsed == null || !parsed.isFinite) {
      throw FormatException('远程天空字段 $field 不是有限数值');
    }
    return parsed;
  }

  static double? _optionalNumber(Object? value, String field) {
    if (value == null) return null;
    return _number(value, field);
  }

  static bool? _optionalBool(Object? value, String field) {
    if (value == null) return null;
    if (value is! bool) throw FormatException('远程天空字段 $field 不是布尔值');
    return value;
  }

  static List<RemoteSkyPoint> _points(Object? raw, String field) {
    if (raw is! List) throw FormatException('远程天空字段 $field 不是数组');
    return raw.map((Object? item) {
      if (item is! Map) throw FormatException('远程天空 $field 元素不是对象');
      return RemoteSkyPoint(
        name: '${item['name'] ?? ''}',
        type: '${item['type'] ?? 'custom'}',
        azDeg: _number(item['az_deg'], '$field.az_deg'),
        altDeg: _number(item['alt_deg'], '$field.alt_deg'),
        mag: _optionalNumber(item['mag'], '$field.mag'),
        frequencyHz: _optionalNumber(item['frequency_hz'], '$field.frequency_hz'),
        opticalVisible: _optionalBool(item['optical_visible'], '$field.optical_visible'),
        sunlit: _optionalBool(item['sunlit'], '$field.sunlit'),
      );
    }).toList(growable: false);
  }

  static RemoteSkySnapshot parse(Map<String, dynamic> raw) {
    if (raw['ok'] != true || raw['schema'] != 'mbdsdr.sky-view/1') {
      throw const FormatException('远程天空回执缺少有效 schema/ok');
    }
    final Object? viewRaw = raw['view'];
    if (viewRaw is! Map) throw const FormatException('远程天空缺少 view');
    final RemoteSkyView view = RemoteSkyView(
      centerAz: _number(viewRaw['center_az'], 'view.center_az'),
      centerAlt: _number(viewRaw['center_alt'], 'view.center_alt'),
      fovDeg: _number(viewRaw['fov_deg'], 'view.fov_deg'),
      rotation: _number(viewRaw['rotation'] ?? 0, 'view.rotation'),
    );
    if (view.fovDeg <= 0 || view.fovDeg > 180) {
      throw const FormatException('远程天空视场必须在 0..180°');
    }
    return RemoteSkySnapshot(
      atUnix: _number(raw['at_unix'], 'at_unix'),
      view: view,
      stars: _points(raw['stars'], 'stars'),
      bodies: _points(raw['bodies'], 'bodies'),
      objects: _points(raw['objects'], 'objects'),
      ageSeconds: _optionalNumber(raw['age_s'], 'age_s'),
      stale: raw['stale'] == true,
    );
  }
}

/// 以桌面视角为中心的方位等距投影；返回相对画布中心坐标，超出视场为 null。
({double x, double y})? projectRemoteSkyPoint(
  RemoteSkyView view,
  double azDeg,
  double altDeg,
) {
  final double caz = view.centerAz * math.pi / 180;
  final double cal = view.centerAlt * math.pi / 180;
  final double az = azDeg * math.pi / 180;
  final double alt = altDeg * math.pi / 180;
  final double cosDistance = (math.sin(cal) * math.sin(alt) +
          math.cos(cal) * math.cos(alt) * math.cos(az - caz))
      .clamp(-1.0, 1.0)
      .toDouble();
  final double distance = math.acos(cosDistance);
  // 正好落在画面中心时，acos 的浮点残差会给出 ~1e-8 的假偏移；直接归零，
  // 避免“居中却偏了几个像素的一亿分之一”这种非物理结果。
  if (distance < 1e-6) return (x: 0.0, y: 0.0);
  final double radius = distance / (view.fovDeg * math.pi / 360);
  if (!radius.isFinite || radius > 0.72) return null;
  final double bearing = math.atan2(
    math.sin(az - caz) * math.cos(alt),
    math.cos(cal) * math.sin(alt) -
        math.sin(cal) * math.cos(alt) * math.cos(az - caz),
  );
  return (x: math.sin(bearing) * radius, y: -math.cos(bearing) * radius);
}
