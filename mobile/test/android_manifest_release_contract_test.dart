// 主清单契约：只在 debug/profile 清单出现的权限不会进入 release 包，
// 因此 release 必需的 INTERNET 与局域网明文 HTTP 必须在 main/AndroidManifest.xml。
// 2026-12-17 真机 release 实测：缺 INTERNET 时连 rtl_tcp 一直卡在「正在连接」。
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

void main() {
  final String manifest =
      File('android/app/src/main/AndroidManifest.xml').readAsStringSync();

  test('主清单声明 INTERNET（release 联网必需）', () {
    expect(
      manifest,
      contains('<uses-permission android:name="android.permission.INTERNET" />'),
    );
  });

  test('主清单允许局域网明文 HTTP（rtl_tcp 为原始 TCP；ControlHub/网关为 LAN HTTP）', () {
    expect(manifest, contains('android:usesCleartextTraffic="true"'));
  });

  test('USB host 特性声明为非必需（无 OTG 的设备仍可安装）', () {
    expect(
      manifest,
      contains(
        '<uses-feature android:name="android.hardware.usb.host" android:required="false" />',
      ),
    );
  });
}
