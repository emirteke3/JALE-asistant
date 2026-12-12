import 'package:flutter_test/flutter_test.dart';
import 'package:jale_android/main.dart';

void main() {
  testWidgets('JALE Android ana ekranı açılır', (WidgetTester tester) async {
    await tester.pumpWidget(const JaleAndroidApp());
    expect(find.text('JALE // MARK II'), findsOneWidget);
  });
}
