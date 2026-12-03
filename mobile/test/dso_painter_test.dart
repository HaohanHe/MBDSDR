/// 手机 DSO 符号必须与桌面六类对齐，未知类型不能落回“星云”装饰。
library;

import 'dart:typed_data';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/astro/asterism_overlay.dart';
import 'package:mbdsdr_mobile/astro/dso.dart';
import 'package:mbdsdr_mobile/astro/sky_projection.dart';
import 'package:mbdsdr_mobile/astro/sky_transform.dart';
import 'package:mbdsdr_mobile/app/tokens.dart';
import 'package:mbdsdr_mobile/pages/pointing_page.dart';

const SkyView _view = SkyView(
  centerAzDeg: 123,
  centerAltDeg: 45,
  fovDeg: 25,
  width: 200,
  height: 200,
);

OverlayResult _overlay(List<ProjectedDso> dsos) => OverlayResult(
      asterisms: const <AsterismPresence>[],
      starScreenPoints: const <ScreenPoint>[],
      starHips: const <int>[],
      jdUt1: 2461355.25,
      dsos: dsos,
    );

Future<List<int>> _render(String type, {double? axisRatio, String source = 'unknown'}) async {
  final ui.PictureRecorder recorder = ui.PictureRecorder();
  final Canvas canvas = Canvas(recorder);
  final DsoObject object = DsoObject(
    name: 'M31',
    dsoType: type,
    raDeg: 10,
    decDeg: 20,
    constellation: 'And',
    axisRatio: axisRatio,
    axisRatioSource: source,
  );
  PointingPainter(
    overlay: _overlay(<ProjectedDso>[
      ProjectedDso(
        dso: object,
        point: const ScreenPoint(100, 100),
        altAz: const AzAlt(azDeg: 123, altDeg: 45),
        radiusPx: 10,
        clamped: false,
      ),
    ]),
    view: _view,
    byHip: const <int, SkyStar>{},
  ).paint(canvas, const Size(200, 200));
  final ui.Image image = await recorder.endRecording().toImage(200, 200);
  final ByteData? data = await image.toByteData();
  image.dispose();
  return data!.buffer.asUint8List().toList();
}

void main() {
  test('六种 DSO 类型产生彼此不同的符号', () async {
    final images = <String, List<int>>{};
    for (final String type in kDsoRenderTypes) {
      images[type] = await _render(type);
      expect(images[type], isNotEmpty);
    }
    final kinds = images.keys.toList();
    for (var i = 0; i < kinds.length; i++) {
      for (var j = i + 1; j < kinds.length; j++) {
        expect(images[kinds[i]], isNot(equals(images[kinds[j]])),
            reason: '${kinds[i]} 与 ${kinds[j]} 不可辨');
      }
    }
  });

  test('未知类型不画任何符号，更不能落回星云', () async {
    expect(await _render('decorative_nebula'), equals(await _render('')));
  });

  test('双星符号中心留空，两颗符号点位于两侧', () async {
    final ui.PictureRecorder recorder = ui.PictureRecorder();
    final Canvas canvas = Canvas(recorder);
    PointingPainter(
      overlay: _overlay(<ProjectedDso>[
        ProjectedDso(
          dso: const DsoObject(
              name: 'M40', dsoType: 'double_star', raDeg: 0, decDeg: 0,
              constellation: 'UMa'),
          point: const ScreenPoint(100, 100),
          altAz: const AzAlt(azDeg: 123, altDeg: 45),
          radiusPx: 10,
          clamped: false,
        ),
      ]),
      view: _view,
      byHip: const <int, SkyStar>{},
    ).paint(canvas, const Size(200, 200));
    final ui.Image image = await recorder.endRecording().toImage(200, 200);
    final ByteData data = (await image.toByteData())!;
    bool accentAt(int x, int y) {
      final int offset = (y * 200 + x) * 4;
      final int r = data.getUint8(offset);
      final int g = data.getUint8(offset + 1);
      final int b = data.getUint8(offset + 2);
      return (r - AppTokens.accent.r * 255).round().abs() < 8 &&
          (g - AppTokens.accent.g * 255).round().abs() < 8 &&
          (b - AppTokens.accent.b * 255).round().abs() < 8;
    }

    bool inkAt(int x, int y) {
      final int offset = (y * 200 + x) * 4;
      return data.getUint8(offset) + data.getUint8(offset + 1) +
          data.getUint8(offset + 2) > 200;
    }

    final List<int> baseline = await _render('');
    final List<int> raw = data.buffer.asUint8List();
    List<int> pixel(List<int> bytes, int x, int y) =>
        bytes.sublist((y * 200 + x) * 4, (y * 200 + x) * 4 + 4);
    expect(pixel(raw, 100, 100), equals(pixel(baseline, 100, 100)));
    expect(pixel(raw, 95, 99), isNot(equals(pixel(baseline, 95, 99))));
    expect(pixel(raw, 105, 99), isNot(equals(pixel(baseline, 105, 99))));
    expect(accentAt(100, 100), isFalse);
    expect(inkAt(95, 99) || inkAt(94, 99), isTrue);
    expect(inkAt(105, 99) || inkAt(106, 99), isTrue);
    image.dispose();
  });

  test('星系未知轴比不与目录轴比同形，不拿默认扁率冒充', () async {
    final unknown = await _render('galaxy');
    final catalog = await _render('galaxy', axisRatio: 0.4, source: 'catalog');
    expect(unknown, isNot(equals(catalog)));
  });
}
