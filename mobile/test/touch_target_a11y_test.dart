import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

void main() {
  test('touch targets: sky info close / sky mode toggle / chat retry >= touchMin', () {
    final skyDome = File('lib/widgets/sky_dome.dart').readAsStringSync();
    expect(skyDome.contains('minWidth: AppTokens.touchMin'), isTrue);
    expect(skyDome.contains('minHeight: AppTokens.touchMin'), isTrue);
    expect(skyDome.contains('minWidth: 28'), isFalse);

    final skyPage = File('lib/pages/sky_page.dart').readAsStringSync();
    final toggleStart = skyPage.indexOf('class _SkyModeToggle');
    expect(toggleStart, greaterThan(0));
    final toggle = skyPage.substring(toggleStart);
    expect(toggle.contains('height: AppTokens.touchMin'), isTrue);
    expect(toggle.contains('Semantics('), isTrue);
    expect(toggle.contains('selected: selected'), isTrue);
    expect(toggle.contains('button: true'), isTrue);

    final chat = File('lib/pages/chat_page.dart').readAsStringSync();
    expect(chat.contains('minimumSize: const Size(0, AppTokens.touchMin)'), isTrue);
    expect(chat.contains('minimumSize: const Size(0, 28)'), isFalse);
    expect(chat.contains('tapTargetSize: MaterialTapTargetSize.shrinkWrap'), isFalse);
  });
}
