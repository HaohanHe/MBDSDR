/// OpenNGC 深空天体目录：解析、地平投影与中心拾取（不绘制）。
///
/// 数据只来自 `assets/sky/dso.json`，该文件由唯一目录
/// `mbdsdr_ai/data/dso_catalog.json` 导出。未知字段一律保留 null；
/// 本层不估算距离、表面亮度、轴比或位置角，也不把符号尺寸当观测亮度。
library;

import 'dart:convert';
import 'dart:math' as math;

import 'package:mbdsdr_mobile/astro/sky_projection.dart';
import 'package:mbdsdr_mobile/astro/sky_transform.dart';

/// 与桌面 `dso.py` 的六种渲染类型逐字对齐。
const Set<String> kDsoRenderTypes = <String>{
  'galaxy',
  'nebula',
  'cluster',
  'supernova_remnant',
  'cluster_nebula',
  'double_star',
};

const String kDsoAssetPath = 'assets/sky/dso.json';

/// 导出记录必须具备的字段；nullable 字段有键但值允许为 null。
const Set<String> _requiredRecordFields = <String>{
  'name', 'name_en', 'zh_name', 'dso_type', 'ra_deg', 'dec_deg',
  'magnitude', 'size_arcmin', 'size_minor_arcmin', 'axis_ratio',
  'position_angle_deg', 'constellation', 'distance_pc', 'catalog_type',
  'source', 'source_url', 'source_license', 'attribution',
  'source_file', 'source_row', 'source_name', 'magnitude_band',
  'magnitude_source', 'size_source', 'axis_ratio_source',
  'position_angle_source', 'parallax_mas', 'distance_uncertainty_pc',
  'distance_source', 'zh_name_source', 'zh_name_ref',
};

class DsoMetadata {
  const DsoMetadata({
    required this.schema,
    required this.source,
    required this.sourceUrl,
    required this.license,
    required this.attribution,
    required this.count,
    required this.generatedUtc,
  });

  final String schema;
  final String source;
  final String sourceUrl;
  final String license;
  final String attribution;
  final int count;
  final String generatedUtc;
}

/// 一条目录记录。角径单位为角分，位置角为度，距离单位为秒差距。
class DsoObject {
  const DsoObject({
    required this.name,
    required this.dsoType,
    required this.raDeg,
    required this.decDeg,
    required this.constellation,
    this.nameEn = '',
    this.zhName = '',
    this.magnitude,
    this.sizeArcmin,
    this.sizeMinorArcmin,
    this.axisRatio,
    this.axisRatioSource = 'unknown',
    this.positionAngleDeg,
    this.positionAngleSource = 'unknown',
    this.distancePc,
    this.parallaxMas,
    this.distanceUncertaintyPc,
    this.distanceSource = 'unknown',
    this.catalogType = '',
    this.source = '',
    this.sourceUrl = '',
    this.sourceLicense = '',
    this.attribution = '',
    this.sourceFile = '',
    this.sourceRow = 0,
    this.sourceName = '',
    this.magnitudeBand = '',
    this.magnitudeSource = 'none',
    this.sizeSource = 'none',
    this.zhNameSource = '',
    this.zhNameRef = '',
  });

  final String name;
  final String nameEn;
  final String zhName;
  final String dsoType;
  final double raDeg;
  final double decDeg;
  final double? magnitude;
  final double? sizeArcmin;
  final double? sizeMinorArcmin;
  final double? axisRatio;
  final String axisRatioSource;
  final double? positionAngleDeg;
  final String positionAngleSource;
  final String constellation;
  final double? distancePc;
  final double? parallaxMas;
  final double? distanceUncertaintyPc;
  final String distanceSource;
  final String catalogType;
  final String source;
  final String sourceUrl;
  final String sourceLicense;
  final String attribution;
  final String sourceFile;
  final int sourceRow;
  final String sourceName;
  final String magnitudeBand;
  final String magnitudeSource;
  final String sizeSource;
  final String zhNameSource;
  final String zhNameRef;

  String get displayName => zhName.isNotEmpty
      ? zhName
      : (nameEn.isNotEmpty ? nameEn : name);
}

class DsoCatalog {
  const DsoCatalog({required this.meta, required this.objects});

  final DsoMetadata meta;
  final List<DsoObject> objects;

  DsoObject? get(String name) {
    final key = name.trim().toUpperCase().replaceAll(' ', '');
    for (final object in objects) {
      if (object.name.toUpperCase() == key) return object;
    }
    return null;
  }

  /// 严格解析：坏 JSON、缺字段、计数/许可不符均抛 [FormatException]。
  static DsoCatalog parse(String jsonText) {
    final Object? root;
    try {
      root = jsonDecode(jsonText);
    } on FormatException catch (e) {
      throw FormatException('dso.json 不是合法 JSON：${e.message}');
    }
    if (root is! Map<String, dynamic>) {
      throw const FormatException('dso.json 根节点不是对象');
    }
    try {
      final rawMeta = root['meta'];
      final rawObjects = root['objects'];
      if (rawMeta is! Map<String, dynamic> || rawObjects is! List) {
        throw const FormatException('dso.json 缺 meta/objects 或结构不符');
      }
      final meta = _parseMeta(rawMeta, rawObjects.length);
      final objects = <DsoObject>[
        for (var i = 0; i < rawObjects.length; i++)
          _parseRecord(rawObjects[i], i, meta),
      ];
      final names = objects.map((o) => o.name).toSet();
      if (names.length != objects.length) {
        throw const FormatException('dso.json 编号重复');
      }
      return DsoCatalog(meta: meta, objects: List<DsoObject>.unmodifiable(objects));
    } on TypeError catch (e) {
      throw FormatException('dso.json 字段类型不符：$e');
    } on RangeError catch (e) {
      throw FormatException('dso.json 数值越界：$e');
    }
  }
}

DsoMetadata _parseMeta(Map<String, dynamic> meta, int objectCount) {
  String text(String key) {
    final value = meta[key];
    if (value is! String || value.isEmpty) {
      throw FormatException('dso.json meta.$key 必须是非空字符串');
    }
    return value;
  }

  final count = meta['count'];
  if (count is! int || count != objectCount) {
    throw const FormatException('dso.json meta.count 与 objects 条数不符');
  }
  final license = text('license');
  final sourceLicense = text('source_license');
  if (text('source') != 'OpenNGC' || license != 'CC-BY-SA-4.0' ||
      sourceLicense != license) {
    throw const FormatException('dso.json 来源或许可不是 OpenNGC CC BY-SA 4.0');
  }
  if (text('schema') != 'mbdsdr.mobile.dso.v1') {
    throw const FormatException('dso.json schema 不符');
  }
  final generated = text('generated_utc');
  if (!generated.endsWith('Z') || DateTime.tryParse(generated) == null) {
    throw const FormatException('dso.json generated_utc 不是合法 UTC 时间');
  }
  final sourceSha = text('source_data_sha256');
  if (!RegExp(r'^[0-9a-f]{64}$').hasMatch(sourceSha)) {
    throw const FormatException('dso.json source_data_sha256 不是 SHA-256');
  }
  text('source_schema');
  text('source_license_url');
  return DsoMetadata(
    schema: text('schema'),
    source: text('source'),
    sourceUrl: text('source_url'),
    license: license,
    attribution: text('attribution'),
    count: count,
    generatedUtc: generated,
  );
}

DsoObject _parseRecord(Object? raw, int index, DsoMetadata meta) {
  if (raw is! Map<String, dynamic>) {
    throw FormatException('dso.json objects[$index] 不是对象');
  }
  final missing = _requiredRecordFields.where((key) => !raw.containsKey(key)).toList();
  if (missing.isNotEmpty) {
    throw FormatException('dso.json objects[$index] 缺字段：$missing');
  }
  String text(String key) {
    final value = raw[key];
    if (value is! String) {
      throw FormatException('dso.json objects[$index].$key 不是字符串');
    }
    return value;
  }

  double number(String key) {
    final value = raw[key];
    if (value is! num || !value.isFinite) {
      throw FormatException('dso.json objects[$index].$key 不是有限数值');
    }
    return value.toDouble();
  }

  double? nullableNumber(String key) {
    final value = raw[key];
    if (value == null) return null;
    if (value is! num || !value.isFinite) {
      throw FormatException('dso.json objects[$index].$key 不是有限数值或 null');
    }
    return value.toDouble();
  }

  void positive(String key, double? value) {
    if (value != null && value <= 0) {
      throw FormatException('dso.json objects[$index].$key 必须 > 0 或 null');
    }
  }

  final name = text('name');
  final dsoType = text('dso_type');
  final ra = number('ra_deg');
  final dec = number('dec_deg');
  if (name.isEmpty || !RegExp(r'^(M[1-9]\d{0,2}|NGC[1-9]\d*|IC[1-9]\d*)$').hasMatch(name)) {
    throw FormatException('dso.json objects[$index] 编号非法：$name');
  }
  if (ra < 0 || ra >= 360 || dec < -90 || dec > 90) {
    throw FormatException('dso.json objects[$index] 坐标越界');
  }
  if (!kDsoRenderTypes.contains(dsoType)) {
    throw FormatException('dso.json objects[$index] 渲染类型非法：$dsoType');
  }
  final magnitude = nullableNumber('magnitude');
  final size = nullableNumber('size_arcmin');
  final minor = nullableNumber('size_minor_arcmin');
  final ratio = nullableNumber('axis_ratio');
  final angle = nullableNumber('position_angle_deg');
  final distance = nullableNumber('distance_pc');
  final parallax = nullableNumber('parallax_mas');
  final uncertainty = nullableNumber('distance_uncertainty_pc');
  positive('magnitude', magnitude);
  positive('size_arcmin', size);
  positive('size_minor_arcmin', minor);
  positive('distance_pc', distance);
  positive('parallax_mas', parallax);
  positive('distance_uncertainty_pc', uncertainty);
  if (ratio != null && (ratio <= 0 || ratio > 1)) {
    throw FormatException('dso.json objects[$index].axis_ratio 必须属于 (0,1] 或 null');
  }
  if (angle != null && (angle < 0 || angle >= 360)) {
    throw FormatException('dso.json objects[$index].position_angle_deg 越界');
  }
  if (uncertainty != null) {
    throw const FormatException('dso.json 源不提供视差误差，distance_uncertainty_pc 必须为 null');
  }
  final row = raw['source_row'];
  if (row is! int || row <= 0) {
    throw FormatException('dso.json objects[$index].source_row 不是正整数');
  }
  final constellation = text('constellation');
  if (!RegExp(r'^[A-Z][A-Za-z]{2}$').hasMatch(constellation)) {
    throw FormatException('dso.json objects[$index].constellation 不是 IAU 缩写');
  }
  final source = text('source');
  final sourceLicense = text('source_license');
  if (source != meta.source || sourceLicense != meta.license ||
      text('attribution') != meta.attribution) {
    throw FormatException('dso.json objects[$index] 来源/许可与 meta 不一致');
  }
  return DsoObject(
    name: name,
    nameEn: text('name_en'),
    zhName: text('zh_name'),
    dsoType: dsoType,
    raDeg: ra,
    decDeg: dec,
    magnitude: magnitude,
    sizeArcmin: size,
    sizeMinorArcmin: minor,
    axisRatio: ratio,
    axisRatioSource: text('axis_ratio_source'),
    positionAngleDeg: angle,
    positionAngleSource: text('position_angle_source'),
    constellation: constellation,
    distancePc: distance,
    parallaxMas: parallax,
    distanceUncertaintyPc: uncertainty,
    distanceSource: text('distance_source'),
    catalogType: text('catalog_type'),
    source: source,
    sourceUrl: text('source_url'),
    sourceLicense: sourceLicense,
    attribution: text('attribution'),
    sourceFile: text('source_file'),
    sourceRow: row,
    sourceName: text('source_name'),
    magnitudeBand: text('magnitude_band'),
    magnitudeSource: text('magnitude_source'),
    sizeSource: text('size_source'),
    zhNameSource: text('zh_name_source'),
    zhNameRef: text('zh_name_ref'),
  );
}

/// 一个已投影的 DSO。radiusPx 是符号半径，不是表面亮度或距离。
class ProjectedDso {
  const ProjectedDso({
    required this.dso,
    required this.point,
    required this.altAz,
    required this.radiusPx,
    required this.clamped,
    this.rotationDeg,
  });

  final DsoObject dso;
  final ScreenPoint point;
  final AzAlt altAz;
  final double radiusPx;

  /// 目录角径超出视口 40% 时已限幅；true 表示符号不再代表完整角径。
  final bool clamped;

  /// 星系长轴相对屏幕（y 向下）的角度；未知/退化时为 null。
  final double? rotationDeg;
}

class DsoHit {
  const DsoHit({required this.projected, required this.separationDeg});
  final ProjectedDso projected;
  final double separationDeg;
  DsoObject get dso => projected.dso;
}

/// 纯投影引擎：复用恒星的 J2000→地平坐标链与 SkyView 透视投影。
class DsoOverlayEngine {
  DsoOverlayEngine(this.objects);

  final List<DsoObject> objects;

  List<ProjectedDso> compute({
    required SkySite site,
    required double jdUt1,
    required SkyView view,
    double altMarginDeg = 0,
  }) {
    final out = <ProjectedDso>[];
    for (final dso in objects) {
      final aa = altAzFromJ2000(
        raDeg: dso.raDeg,
        decDeg: dso.decDeg,
        latDeg: site.latDeg,
        lonDeg: site.lonDeg,
        jdUt1: jdUt1,
      );
      if (aa.altDeg <= -altMarginDeg) continue;
      final point = projectAzAlt(aa.azDeg, aa.altDeg, view);
      if (point == null || !isOnCanvas(point, view.width, view.height)) continue;

      final size = dso.sizeArcmin;
      // 未知角径不画伪装大小的圆：4px 是「目录标记」的最小可辨符号。
      final angularRadius = size == null ? null : size / 120.0;
      final rawRadius = angularRadius == null
          ? 4.0
          : view.pixelPerRad * math.tan(angularRadius * math.pi / 180.0);
      final cap = view.minDim * 0.4;
      final radius = rawRadius < 4.0 ? 4.0 : math.min(rawRadius, cap);
      out.add(ProjectedDso(
        dso: dso,
        point: point,
        altAz: aa,
        radiusPx: radius,
        clamped: rawRadius > cap,
        rotationDeg: _galaxyRotation(dso, site, jdUt1, view, point),
      ));
    }
    return out;
  }

  /// 最近 DSO 优先；只用真实球面角距，避免广角下像素容差认错天区。
  DsoHit? pickDso({
    required AzAlt center,
    required List<ProjectedDso> projected,
    required double maxSeparationDeg,
  }) {
    DsoHit? best;
    for (final item in projected) {
      final separation = angularSeparationDeg(center, item.altAz);
      if (separation > maxSeparationDeg) continue;
      if (best == null || separation < best.separationDeg) {
        best = DsoHit(projected: item, separationDeg: separation);
      }
    }
    return best;
  }

  /// 目录 PA（从北向东）→ 屏幕方向；北/东方向由同一坐标链现场投影。
  double? _galaxyRotation(DsoObject dso, SkySite site, double jd,
      SkyView view, ScreenPoint center) {
    final pa = dso.positionAngleDeg;
    if (dso.dsoType != 'galaxy' || dso.axisRatioSource != 'catalog' ||
        dso.axisRatio == null || pa == null) {
      return null;
    }
    const step = 0.2;
    final northDec = (dso.decDeg + step).clamp(-89.999, 89.999).toDouble();
    final cosDec = math.max(math.cos(dso.decDeg * math.pi / 180).abs(), 1e-6);
    final eastRa = normalizeDeg(dso.raDeg + step / cosDec);
    ScreenPoint? project(double ra, double dec) {
      final aa = altAzFromJ2000(
          raDeg: ra, decDeg: dec, latDeg: site.latDeg, lonDeg: site.lonDeg, jdUt1: jd);
      return projectAzAlt(aa.azDeg, aa.altDeg, view);
    }

    final north = project(dso.raDeg, northDec);
    final east = project(eastRa, dso.decDeg);
    if (north == null || east == null) return null;
    final ndx = north.x - center.x;
    final ndy = north.y - center.y;
    final edx = east.x - center.x;
    final edy = east.y - center.y;
    final northLength = math.sqrt(ndx * ndx + ndy * ndy);
    final eastLength = math.sqrt(edx * edx + edy * edy);
    if (![ndx, ndy, edx, edy].every((v) => v.isFinite) ||
        northLength < 1e-6 || eastLength < 1e-6) {
      return null;
    }
    final rad = pa * math.pi / 180;
    final ux = ndx * math.cos(rad) + edx * math.sin(rad);
    final uy = ndy * math.cos(rad) + edy * math.sin(rad);
    if (math.sqrt(ux * ux + uy * uy) < 1e-6) {
      return null;
    }
    return math.atan2(uy, ux) * 180 / math.pi;
  }
}
