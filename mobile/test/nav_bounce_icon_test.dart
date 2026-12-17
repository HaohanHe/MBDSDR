// 底栏/侧栏图标选中弹跳：从 0.80 弹性放大到 1.0；未选中保持 1.0；减弱动态时不缩放。
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/widgets/nav_bounce_icon.dart';

void main() {
  testWidgets('NavBounceIcon：选中时从小放大到 1.0', (tester) async {
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: NavBounceIcon(
            key: Key('bounce'),
            icon: Icons.public,
            active: true,
          ),
        ),
      ),
    );
    ScaleTransition st() => tester.widget<ScaleTransition>(
      find.descendant(
        of: find.byType(NavBounceIcon),
        matching: find.byType(ScaleTransition),
      ),
    );
    expect(find.byIcon(Icons.public), findsOneWidget);
    expect(st().scale.value, lessThan(0.95));
    await tester.pump(const Duration(milliseconds: 300));
    expect(st().scale.value, closeTo(1.0, 0.02));
  });

  testWidgets('NavBounceIcon：从 false 切到 true 会重新触发动画', (tester) async {
    Widget build(bool active) => MaterialApp(
      home: Scaffold(
        body: NavBounceIcon(icon: Icons.public, active: active),
      ),
    );
    await tester.pumpWidget(build(false));
    ScaleTransition st() => tester.widget<ScaleTransition>(
      find.descendant(
        of: find.byType(NavBounceIcon),
        matching: find.byType(ScaleTransition),
      ),
    );
    expect(st().scale.value, closeTo(1.0, 1e-6));
    await tester.pumpWidget(build(true));
    expect(st().scale.value, lessThan(0.95));
    await tester.pump(const Duration(milliseconds: 300));
    expect(st().scale.value, closeTo(1.0, 0.02));
  });

  testWidgets('系统减弱动态效果：直接显示图标，无 ScaleTransition', (tester) async {
    await tester.pumpWidget(
      const MaterialApp(
        home: MediaQuery(
          data: MediaQueryData(disableAnimations: true),
          child: Scaffold(
            body: NavBounceIcon(icon: Icons.public, active: true),
          ),
        ),
      ),
    );
    await tester.pump();
    expect(
      find.descendant(
        of: find.byType(NavBounceIcon),
        matching: find.byType(ScaleTransition),
      ),
      findsNothing,
    );
    expect(find.byIcon(Icons.public), findsOneWidget);
  });
}
