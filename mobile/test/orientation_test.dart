import 'dart:math' as math;

import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/services/orientation_service.dart';

/// 旧实现的 pitch（审计 F2 的 bug）：只对设备 x 轴（左右倾）敏感。
/// 仅用于反证「回退修复后新用例会失败」，生产代码不再使用。
double _legacyPitch(SensorVec a) =>
    math.atan2(-a.x, math.sqrt(a.y * a.y + a.z * a.z)) * 180.0 / math.pi;

/// 旧实现的 roll（审计 F2 的 bug）：实际是绕 x 轴的俯仰量。
double _legacyRoll(SensorVec a) =>
    math.atan2(a.y, a.z) * 180.0 / math.pi;

/// 竖直握持、视轴朝地平线、仰角 [elevationDeg]（向天顶为正）时的加速度计读数。
///
/// 约定：accel 是比力，静止时指向世界“上”。竖直握持为 (0, g, 0)；
/// 屏幕朝下平放（视轴朝天顶）为 (0, 0, -g)。绕设备 x 轴旋转 elevation。
SensorVec _gravityAtElevation(double elevationDeg) {
  const double g = 9.80665;
  final double e = elevationDeg * math.pi / 180.0;
  return SensorVec(0, g * math.cos(e), -g * math.sin(e));
}

/// 保持视轴仰角不变，绕相机视轴（设备 z）左右滚转 [rollDeg]。
SensorVec _gravityAtRoll(double rollDeg) {
  const double g = 9.80665;
  final double r = rollDeg * math.pi / 180.0;
  // 竖直握持 u=(0,1,0)，绕 z 轴滚转后 u=(sin r, cos r, 0)；uz 仍为 0。
  return SensorVec(g * math.sin(r), g * math.cos(r), 0);
}

void main() {
  group('attitudeFromVectors', () {
    test('平放屏朝上：视轴朝地，pitch=-90、roll≈0', () {
      final r = attitudeFromVectors(
        accel: const SensorVec(0, 0, 9.80665),
        mag: null,
      );
      expect(r.pitch, closeTo(-90, 1e-6));
      expect(r.roll, closeTo(0, 1e-6));
      expect(r.heading, isNull);
    });

    test('竖直握持看地平线：pitch=0', () {
      final r = attitudeFromVectors(
        accel: const SensorVec(0, 9.80665, 0),
        mag: null,
      );
      expect(r.pitch, closeTo(0, 1e-6));
      expect(r.roll, closeTo(0, 1e-6));
    });

    test('地平线→天顶：仰角从 0 单调升到 +90（核心回归）', () {
      double previous = -1e9;
      for (int deg = 0; deg <= 90; deg++) {
        final r = attitudeFromVectors(
          accel: _gravityAtElevation(deg.toDouble()),
          mag: null,
        );
        expect(
          r.pitch,
          closeTo(deg.toDouble(), 1e-6),
          reason: '抬头 $deg° 时 pitch 应等于 $deg°',
        );
        expect(
          r.pitch,
          greaterThan(previous),
          reason: '从地平线到天顶必须严格单调递增（$deg°）',
        );
        previous = r.pitch;
      }
      final zenith = attitudeFromVectors(
        accel: _gravityAtElevation(90),
        mag: null,
      );
      expect(zenith.pitch, closeTo(90, 1e-6));
    });

    test('左右倾斜（绕视轴滚转）不得改变 pitch', () {
      for (final double deg in <double>[-70, -45, -20, 0, 20, 45, 70]) {
        final r = attitudeFromVectors(
          accel: _gravityAtRoll(deg),
          mag: null,
        );
        expect(
          r.pitch,
          closeTo(0, 1e-9),
          reason: '滚转 $deg° 时 pitch 必须仍为 0',
        );
        expect(
          r.roll,
          closeTo(deg, 1e-6),
          reason: '滚转角应如实反映在 roll 上',
        );
      }
    });

    test('反证：旧公式在同样输入上仰角恒 0、左右倾反而改仰角', () {
      // 若把实现回退到旧公式，上面两条正向用例会分别失败：
      //   * 抬头 0→90 时旧 pitch 恒 0（不单调、到不了天顶）；
      //   * 左右倾斜 45° 时旧 pitch 变成 -45°（pitch 被滚转污染）。
      for (int deg = 0; deg <= 90; deg++) {
        expect(
          _legacyPitch(_gravityAtElevation(deg.toDouble())),
          closeTo(0, 1e-6),
        );
      }
      expect(_legacyPitch(_gravityAtRoll(45)), closeTo(-45, 1e-6));
      expect(_legacyPitch(_gravityAtRoll(-45)), closeTo(45, 1e-6));
      // 旧 roll 才是随抬头变化的量（与旧命名相反）：抬头 45° 时到 135°。
      expect(_legacyRoll(_gravityAtElevation(45)), closeTo(135, 1e-6));
    });

    test('带磁力计：竖直朝北 heading≈0、朝东 heading≈90', () {
      // 竖直朝北：设备 x=东、y=上、z=南；地磁北=-z、地磁下=-y。
      final north = attitudeFromVectors(
        accel: const SensorVec(0, 9.80665, 0),
        mag: const SensorVec(0, -30, -20),
      );
      expect(north.heading, isNotNull);
      expect(north.heading!, closeTo(0, 1e-6));

      // 竖直朝东：设备 x=南、y=上、z=西；地磁北=-x、地磁下=-y。
      final east = attitudeFromVectors(
        accel: const SensorVec(0, 9.80665, 0),
        mag: const SensorVec(-20, -30, 0),
      );
      expect(east.heading, isNotNull);
      expect(east.heading!, closeTo(90, 1e-6));
    });

    test('无磁力计：heading 为 null，只给 pitch/roll', () {
      final r = attitudeFromVectors(
        accel: const SensorVec(0, 9.80665, 0),
        mag: null,
      );
      expect(r.heading, isNull);
    });

    test('磁力计与重力平行（无水平分量）：heading 为 null，不补 0°', () {
      final r = attitudeFromVectors(
        accel: const SensorVec(0, 9.80665, 0),
        mag: const SensorVec(0, 20, 0),
      );
      expect(r.heading, isNull);
    });

    test('零向量不崩溃', () {
      final r = attitudeFromVectors(
        accel: const SensorVec(0, 0, 0),
        mag: const SensorVec(0, 0, 0),
      );
      expect(r.pitch, 0.0);
      expect(r.roll, 0.0);
      expect(r.heading, isNull);
    });
  });

  test('DeviceOrientation.unavailable 全空', () {
    expect(DeviceOrientation.unavailable.heading, isNull);
    expect(DeviceOrientation.unavailable.hasCompass, isFalse);
    expect(DeviceOrientation.unavailable.hasImu, isFalse);
  });
}
