// ============================================================================
// 相机场景与镜头选择（纯函数，可离线单测）。
// ----------------------------------------------------------------------------
// 口径
// ----
// * `camera` 插件只给 `CameraDescription(name, lensDirection, lensType)`，
//   没有焦距/光圈信息；`lensType` 由平台实现填充：
//     - iOS（camera_avfoundation）会区分 wide / ultraWide / telephoto；
//     - Android（camera_android_camerax）当前恒为 unknown，物理长焦/潜望
//       是否参与成像由 CameraX 按变焦比自动切换，插件不报告实际镜头。
// * 因此本模块**不猜物理镜头**：平台没报告 lensType 就按 unknown 处理；
//   「光学确认」只在平台声明了对应镜头类型、且未叠加数码变焦时为 true。
// * 场景是用户意图（广角/标准/长焦/潜望），倍率是控制器的 zoom 值；
//   二者都不等于「等效焦距」，界面上必须分开说明。
// ============================================================================

import 'package:camera/camera.dart';

/// 指天页的拍摄场景：对应一个默认变焦意图。
enum CameraScene { wide, standard, telephoto, periscope }

extension CameraSceneInfo on CameraScene {
  /// 界面文案。
  String get label => switch (this) {
    CameraScene.wide => '广角',
    CameraScene.standard => '标准',
    CameraScene.telephoto => '长焦',
    CameraScene.periscope => '潜望',
  };

  /// 上行 JSON 的稳定枚举名（不随界面文案变化）。
  String get wireName => switch (this) {
    CameraScene.wide => 'wide',
    CameraScene.standard => 'standard',
    CameraScene.telephoto => 'telephoto',
    CameraScene.periscope => 'periscope',
  };

  /// 场景希望达到的变焦值（相对当前镜头控制器的 zoom 标尺）。
  ///
  /// 这不是「等效焦距倍数」：在设备只有一颗广角镜头时，5x 就是数码裁切。
  double get defaultZoom => switch (this) {
    CameraScene.wide => 1.0,
    CameraScene.standard => 2.0,
    CameraScene.telephoto => 5.0,
    CameraScene.periscope => 10.0,
  };

  /// 是否优先使用平台声明的长焦镜头。
  bool get prefersTelephotoLens =>
      this == CameraScene.telephoto || this == CameraScene.periscope;
}

/// `CameraLensType` 的上行枚举名，与 `mbdsdr.camera-capture/1` 约定一致。
String cameraLensTypeWireName(CameraLensType type) => switch (type) {
  CameraLensType.wide => 'wide',
  CameraLensType.telephoto => 'telephoto',
  CameraLensType.ultraWide => 'ultraWide',
  CameraLensType.unknown => 'unknown',
};

/// `CameraLensDirection` 的上行枚举名。
String cameraLensDirectionWireName(CameraLensDirection direction) =>
    switch (direction) {
      CameraLensDirection.front => 'front',
      CameraLensDirection.back => 'back',
      CameraLensDirection.external => 'external',
    };

/// 镜头类型的中文说明；unknown 明说「平台未报告」，不冒充广角。
String cameraLensTypeLabel(CameraLensType type) => switch (type) {
  CameraLensType.wide => '广角',
  CameraLensType.telephoto => '长焦/潜望',
  CameraLensType.ultraWide => '超广角',
  CameraLensType.unknown => '镜头类型未报告',
};

/// 从相机列表里选后置镜头。
///
/// 长焦/潜望场景优先选平台声明为 telephoto 的后置相机；否则选 wide 或
/// unknown 的后置相机。列表里没有后置相机时返回 null（页面如实空态）。
CameraDescription? pickBackCamera(
  List<CameraDescription> cameras,
  CameraScene scene,
) {
  final List<CameraDescription> backs = cameras
      .where((CameraDescription c) => c.lensDirection == CameraLensDirection.back)
      .toList(growable: false);
  if (backs.isEmpty) return null;
  if (scene.prefersTelephotoLens) {
    for (final CameraDescription c in backs) {
      if (c.lensType == CameraLensType.telephoto) return c;
    }
  }
  for (final CameraDescription c in backs) {
    if (c.lensType == CameraLensType.wide ||
        c.lensType == CameraLensType.unknown) {
      return c;
    }
  }
  return backs.first;
}

/// 场景落到具体镜头/控制器时应设置的 zoom 值。
///
/// 已经切到平台声明的长焦镜头时，用该镜头的最小 zoom（不再叠数码变焦）；
/// 否则按场景默认倍率，并夹到设备 `[minZoom, maxZoom]`。
double zoomForScene(
  CameraScene scene, {
  required bool onTelephotoLens,
  required double minZoom,
  required double maxZoom,
}) {
  final double target =
      (onTelephotoLens && scene.prefersTelephotoLens)
      ? minZoom
      : scene.defaultZoom;
  return target.clamp(minZoom, maxZoom).toDouble();
}

/// 这一帧是否可确认为光学成像。
///
/// 只有三个条件同时成立才是 true：
/// 1. 平台报告了具体镜头类型（不是 unknown）；
/// 2. 场景与该镜头类型匹配；
/// 3. 当前 zoom 等于该镜头的最小 zoom（没有叠加数码变焦）。
///
/// Android CameraX 不报告 lensType，所以恒为 false；界面上会明说
/// 「光学未确认」，而不是把 5x 数码裁切说成长焦。
bool opticalZoomConfirmed({
  required CameraLensType lensType,
  required CameraScene scene,
  required double appliedZoom,
  required double minZoom,
}) {
  if (lensType == CameraLensType.unknown) return false;
  if ((appliedZoom - minZoom).abs() > 0.001) return false;
  if (scene == CameraScene.wide) return lensType == CameraLensType.wide;
  if (scene == CameraScene.standard) return false;
  return lensType == CameraLensType.telephoto;
}
