// FadeSlideIn 入场动效：延迟期间保持隐藏，随后淡入+上移到位；减弱动态时直接显示。
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/widgets/fade_slide_in.dart';

void main() {
  testWidgets('FadeSlideIn：延迟 → 淡入上移 → 完全显示', (tester) async {
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(
          body: FadeSlideIn(
            delay: Duration(milliseconds: 100),
            duration: Duration(milliseconds: 200),
            child: Text('入口'),
          ),
        ),
      ),
    );
    expect(find.text('入口'), findsOneWidget);
    Opacity opacity() => tester.widget<Opacity>(
      find.ancestor(of: find.text('入口'), matching: find.byType(Opacity)).first,
    );
    Offset offset() {
      final t = tester
          .widget<Transform>(
            find.ancestor(of: find.text('入口'), matching: find.byType(Transform)).first,
          )
          .transform
          .getTranslation();
      return Offset(t.x, t.y);
    }
    expect(opacity().opacity, closeTo(0.0, 0.01));
    expect(offset().dy, closeTo(10.0, 0.5));

    await tester.pump(const Duration(milliseconds: 50));
    expect(opacity().opacity, closeTo(0.0, 0.01));

    await tester.pump(const Duration(milliseconds: 100));
    final double mid = opacity().opacity;
    expect(mid, greaterThan(0.0));
    expect(mid, lessThan(1.0));

    await tester.pumpAndSettle();
    expect(opacity().opacity, closeTo(1.0, 0.001));
    expect(offset().dy, closeTo(0.0, 0.01));
  });

  testWidgets('系统减弱动态效果：直接显示，不播放入场', (tester) async {
    await tester.pumpWidget(
      const MaterialApp(
        home: MediaQuery(
          data: MediaQueryData(disableAnimations: true),
          child: Scaffold(
            body: FadeSlideIn(child: Text('静默')),
          ),
        ),
      ),
    );
    await tester.pump();
    final Opacity o = tester.widget<Opacity>(
      find.ancestor(of: find.text('静默'), matching: find.byType(Opacity)).first,
    );
    expect(o.opacity, closeTo(1.0, 0.001));
  });
}
