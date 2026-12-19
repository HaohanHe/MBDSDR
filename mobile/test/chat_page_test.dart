// SPDX-License-Identifier: MIT
// ChatPage widget 测试 —— 全部注入 fake ChatTransport，禁止真实联网。
// 覆盖：
//   a) 无 key → 诚实空态（引导去设置，不假输出）；
//   b) 会话 CRUD / 切换渲染；
//   c) 流式行完成固化去重（assistant 行只落盘一次）；
//   d) 出错时保留已流式 partial 内容；
//   e) 任务步骤随会话落盘 + 历史恢复重建 TaskProgressView chip（含中断诚实收尾）。
import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mbdsdr_mobile/l10n/gen/app_localizations.dart';
import 'package:mbdsdr_mobile/models/chat_message.dart';
import 'package:mbdsdr_mobile/models/task_step.dart';
import 'package:mbdsdr_mobile/pages/chat_page.dart';
import 'package:mbdsdr_mobile/services/ai_client.dart';
import 'package:mbdsdr_mobile/services/chat_session_store.dart';
import 'package:mbdsdr_mobile/services/settings_service.dart';
import 'package:mbdsdr_mobile/widgets/task_progress.dart';

class _MemKv implements KvStore {
  final Map<String, Object?> d = <String, Object?>{};
  @override
  String? getString(String k) => d[k] as String?;
  @override
  Future<void> setString(String k, String v) async => d[k] = v;
  @override
  double? getDouble(String k) => d[k] as double?;
  @override
  Future<void> setDouble(String k, double v) async => d[k] = v;
  @override
  int? getInt(String k) => d[k] as int?;
  @override
  Future<void> setInt(String k, int v) async => d[k] = v;
  @override
  bool? getBool(String k) => d[k] as bool?;
  @override
  Future<void> setBool(String k, bool v) async => d[k] = v;
  @override
  Future<void> remove(String k) async => d.remove(k);
}

/// 构造一个返回固定 SSE 文本、随后正常 done 的 fake transport。
ChatTransport _textTransport(String text) {
  return (Uri url, Map<String, String> headers, String body) async {
    final String chunk =
        'data: {"choices":[{"delta":{"content":${jsonEncode(text)}}}]}';
    return Stream<String>.fromIterable(<String>[
      chunk,
      'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
      'data: [DONE]',
    ]);
  };
}

/// 测试壳固定源语言 zh（gen-l10n delegates + 显式 locale）：
/// 既有断言文案与源语言真值一致，不随宿主测试 locale 漂移。
Widget _wrap(ChatPage page) => MaterialApp(
  debugShowCheckedModeBanner: false,
  localizationsDelegates: AppLocalizations.localizationsDelegates,
  supportedLocales: AppLocalizations.supportedLocales,
  locale: const Locale('zh'),
  home: Scaffold(body: page),
);

bool _spanHas(InlineSpan? span, String s) {
  bool walk(InlineSpan? sp) {
    if (sp is TextSpan) {
      if (sp.text?.contains(s) ?? false) return true;
      return (sp.children ?? <InlineSpan>[]).any(walk);
    }
    return false;
  }

  return walk(span);
}

/// 覆盖 Text / SelectableText / SelectableText.rich 的文本查找（气泡用 rich）。
Finder findRich(String s) => find.byWidgetPredicate((Widget w) {
  if (w is SelectableText) {
    if (w.data?.contains(s) ?? false) return true;
    return _spanHas(w.textSpan, s);
  }
  if (w is Text) return w.data?.contains(s) ?? false;
  return false;
});

/// 流级非 AiException 抛错的 fake client：用于验证兜底文案不透出原始异常。
class _RawErrorAiClient extends AiClient {
  _RawErrorAiClient() : super(apiKey: 'x');

  @override
  Stream<ChatStreamEvent> complete({
    required List<ChatMessage> history,
    int compactBudgetChars = 0,
    int keepRecentUserTurns = 0,
  }) => Stream<ChatStreamEvent>.error(StateError('raw-transport-detail'));
}

/// 「压缩上下文」IconButton：byIcon 命中的是内部 Icon，需向上找到 IconButton。
Finder get compactBtn => find.ancestor(
  of: find.byIcon(Icons.unfold_less_outlined),
  matching: find.byType(IconButton),
);

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('无 key → 诚实空态：引导去设置，不渲染任何气泡', (tester) async {
    bool openedSettings = false;
    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: false,
          clientFactory: () => AiClient(apiKey: 'x'),
          onOpenSettings: () => openedSettings = true,
        ),
      ),
    );
    await tester.pump();

    expect(find.text('尚未配置 AI API key'), findsOneWidget);
    expect(find.text('去设置'), findsOneWidget);
    expect(find.byType(TextField), findsNothing, reason: '未配置时输入框应禁用/不出现');

    await tester.tap(find.text('去设置'));
    await tester.pump();
    expect(openedSettings, isTrue);
  });

  testWidgets('外部架设入口：带入可编辑草稿，不自动发送', (tester) async {
    await tester.pumpWidget(_wrap(ChatPage(
      isConfigured: true,
      clientFactory: () => AiClient(apiKey: 'x'),
      initialDraft: '请用 telescope_setup_guide 教我当前一步',
      draftRevision: 1,
    )));
    await tester.pump();
    expect(tester.widget<TextField>(find.byType(TextField)).controller!.text,
        contains('telescope_setup_guide'));
    expect(find.byIcon(Icons.send), findsOneWidget);

    await tester.pumpWidget(_wrap(ChatPage(
      isConfigured: true,
      clientFactory: () => AiClient(apiKey: 'x'),
      initialDraft: '新的可编辑草稿',
      draftRevision: 2,
    )));
    await tester.pump();
    expect(tester.widget<TextField>(find.byType(TextField)).controller!.text,
        '新的可编辑草稿');
  });

  testWidgets('会话列表：新建 + 切换渲染正确', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();
    final String s1 = store.currentId;
    store.appendLine(s1, const SessionLine(role: 'user', content: '第一条会话的问题'));
    store.appendLine(
      s1,
      const SessionLine(role: 'assistant', content: '第一条会话的回答'),
    );

    final String s2 = store.createSession(title: '第二段');
    store.appendLine(s2, const SessionLine(role: 'user', content: '第二段的问题'));

    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () =>
              AiClient(apiKey: 'x', transport: _textTransport('ok')),
        ),
      ),
    );
    await tester.pump();

    // 当前是新建的第二段：只看到第二段的问题。
    expect(findRich('第二段的问题'), findsOneWidget);
    expect(findRich('第一条会话的回答'), findsNothing);

    // 打开抽屉，看到两个会话：当前「第二段」与「新会话」(s1)。
    await tester.tap(find.byIcon(Icons.menu));
    await tester.pumpAndSettle();
    expect(find.text('第二段'), findsWidgets, reason: '顶栏与抽屉行都应出现当前会话');
    expect(find.text('新会话'), findsOneWidget, reason: '抽屉里应列出第一段');
    // 切回第一段（标题「新会话」那条）。
    await tester.tap(find.text('新会话'));
    await tester.pumpAndSettle();
    expect(findRich('第一条会话的回答'), findsOneWidget);
    expect(findRich('第二段的问题'), findsNothing);
  });

  testWidgets('流式行：partial 显示，完成固化且 assistant 行只落盘一次（去重）', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();

    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () =>
              AiClient(apiKey: 'x', transport: _textTransport('Hello')),
        ),
      ),
    );
    await tester.pump();

    await tester.enterText(find.byType(TextField), '你好');
    await tester.pump();
    await tester.tap(find.byIcon(Icons.send));
    // 让 SSE 流跑完。
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 100));

    // UI 上 assistant 完整文本只出现一次。
    expect(findRich('Hello'), findsOneWidget);

    // 落盘：user 一行 + assistant 一行，assistant 不重复。
    final List<SessionLine> lines = store.currentMessages();
    expect(lines.length, 2);
    expect(lines[0].role, 'user');
    expect(lines[1].role, 'assistant');
    expect(lines[1].content, 'Hello');
  });

  testWidgets('出错：保留已流式 partial 文本，并展示错误', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();

    // 流式吐了「Par」之后 transport 抛错。
    Future<Stream<String>> flakyTransport(
      Uri url,
      Map<String, String> headers,
      String body,
    ) async {
      final StreamController<String> c = StreamController<String>();
      c.onListen = () {
        c.add('data: {"choices":[{"delta":{"content":"Par"}}]}');
        c.addError(AiException('Request failed (HTTP 401): Unauthorized'));
        c.close();
      };
      return c.stream;
    }

    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () => AiClient(apiKey: 'x', transport: flakyTransport),
        ),
      ),
    );
    await tester.pump();

    await tester.enterText(find.byType(TextField), 'hi');
    await tester.pump();
    await tester.tap(find.byIcon(Icons.send));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 100));

    // partial 正文没有被擦除。
    expect(findRich('Par'), findsOneWidget);
    // 错误说明出现。
    expect(find.textContaining('HTTP 401'), findsOneWidget);
    // partial 也被固化，不丢。
    expect(store.currentMessages().last.content, 'Par');
  });

  testWidgets('非 AiException 兜底：给可操作中文提示，不透出原始异常', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();

    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: _RawErrorAiClient.new,
        ),
      ),
    );
    await tester.pump();

    await tester.enterText(find.byType(TextField), 'hi');
    await tester.pump();
    await tester.tap(find.byIcon(Icons.send));
    await tester.pumpAndSettle();

    expect(find.textContaining('发送失败，请检查网络或网关后重试'), findsOneWidget);
    expect(find.textContaining('raw-transport-detail'), findsNothing);
    expect(find.textContaining('Network error'), findsNothing);
  });

  // ------------------------------------------------------------- 手动压缩上下文
  testWidgets('压缩上下文：空历史 → 按钮禁用（诚实空态，不渲染假动作）', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();

    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () =>
              AiClient(apiKey: 'x', transport: _textTransport('ok')),
        ),
      ),
    );
    await tester.pump();

    final Finder btn = compactBtn;
    expect(btn, findsOneWidget);
    expect(
      tester.widget<IconButton>(btn).onPressed,
      isNull,
      reason: '无历史时压缩按钮应禁用',
    );
  });

  testWidgets('压缩上下文：历史未达预算门槛 → 按钮禁用', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();
    final String id = store.currentId;
    store.appendLine(id, const SessionLine(role: 'user', content: '短问题一'));
    store.appendLine(id, const SessionLine(role: 'assistant', content: '短回答一'));

    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () =>
              AiClient(apiKey: 'x', transport: _textTransport('ok')),
        ),
      ),
    );
    await tester.pump();

    final Finder btn = compactBtn;
    expect(
      tester.widget<IconButton>(btn).onPressed,
      isNull,
      reason: '未达预算门槛应禁用',
    );
  });

  testWidgets('压缩上下文：超预算 → 真实折叠出占位 + 真实轮次，落盘原文不删', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();
    final String id = store.currentId;
    // 7 个长 user 轮（>6000 字符），keepRecentUserTurns=6 → 折最旧 1 轮。
    for (int i = 0; i < 7; i++) {
      store.appendLine(
        id,
        SessionLine(role: 'user', content: 'U$i: ${'x' * 1000}'),
      );
      store.appendLine(id, const SessionLine(role: 'assistant', content: 'r'));
    }

    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () =>
              AiClient(apiKey: 'x', transport: _textTransport('ok')),
        ),
      ),
    );
    await tester.pump();

    final Finder btn = compactBtn;
    expect(
      tester.widget<IconButton>(btn).onPressed,
      isNotNull,
      reason: '超预算应可压缩',
    );

    // 折叠前：最旧 U0 原文已在落盘里。
    expect(
      store.messagesFor(id).any((SessionLine l) => l.content.startsWith('U0:')),
      isTrue,
    );

    await tester.tap(btn);
    await tester.pump();

    // 真实占位：折了 1 轮（7 个 user 轮，保留最近 6 → 最旧 1 被折）。
    expect(find.textContaining('已折叠 1 轮'), findsOneWidget);

    // 落盘原文原样保留（折叠只作用上送/展示层，不删）。
    expect(
      store.messagesFor(id).any((SessionLine l) => l.content.startsWith('U0:')),
      isTrue,
      reason: '手动压缩不删落盘原文',
    );
    // UI 气泡也不删：最旧 U0 仍可回看。
    expect(findRich('U0:'), findsWidgets, reason: '折叠不删气泡，原文可回看');
  });

  testWidgets('自动压缩：send 超阈值 → 弹统一文案 SnackBar（真实条数/预算）', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();
    final String id = store.currentId;
    for (int i = 0; i < 7; i++) {
      store.appendLine(
        id,
        SessionLine(role: 'user', content: 'OLD$i: ${'x' * 1000}'),
      );
      store.appendLine(id, const SessionLine(role: 'assistant', content: 'r'));
    }

    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () =>
              AiClient(apiKey: 'x', transport: _textTransport('ok')),
        ),
      ),
    );
    await tester.pump();

    await tester.enterText(find.byType(TextField), '新的一句');
    await tester.pump();
    await tester.tap(find.byIcon(Icons.send));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 150));

    // 自动折叠发生 → SnackBar 用统一纯函数文案（真实轮次 + 预算具名常量 6000）。
    expect(find.textContaining('已折叠'), findsOneWidget, reason: '自动压缩应弹统一文案提示');
    expect(find.textContaining('6000'), findsOneWidget);
  });

  // --------------------------------------------------------- 历史工具步骤恢复
  testWidgets('历史恢复：会话里的任务步骤重建 TaskProgressView chip（重启不丢）', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();
    final String id = store.currentId;
    store.appendLine(id, const SessionLine(role: 'user', content: '调到 145 兆'));
    store.appendLine(
      id,
      SessionLine(
        role: 'assistant',
        content: '已调谐',
        tsMs: 1700000000000,
        steps: <TaskStep>[
          TaskStep.finished(
            tool: 'set_frequency',
            argumentsPreview: '{"frequency_mhz":145}',
            result: '{"ok": true, "frequency_hz": 145000000}',
          ),
          TaskStep.finished(
            tool: 'set_gain',
            argumentsPreview: '{}',
            result: '{"ok": false, "error": "手动模式：未执行"}',
          ),
        ],
      ),
    );

    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () =>
              AiClient(apiKey: 'x', transport: _textTransport('ok')),
        ),
      ),
    );
    await tester.pump();

    // chip 重建：步骤面板 + 两个工具名 + 成功/失败图标逐一在场。
    expect(find.byType(TaskProgressView), findsOneWidget);
    expect(find.text('执行步骤'), findsOneWidget);
    expect(find.text('已完成'), findsWidgets);
    expect(find.byIcon(Icons.check), findsOneWidget);
    expect(find.byIcon(Icons.close), findsOneWidget);
    // 纯文本行照常恢复。
    expect(findRich('已调谐'), findsOneWidget);
    expect(findRich('调到 145 兆'), findsOneWidget);
  });

  testWidgets('历史恢复：落盘里异常的 running 步骤不渲染假进度，诚实转「未收到结果」', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();
    final String id = store.currentId;
    store.appendLine(
      id,
      SessionLine(
        role: 'assistant',
        content: '半截回复',
        steps: <TaskStep>[
          // 异常数据（正常收尾不会落 running）：恢复时必须诚实降级。
          TaskStep.running(
            tool: 'set_frequency',
            argumentsPreview: '{"frequency_mhz":145}',
          ),
        ],
      ),
    );

    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () =>
              AiClient(apiKey: 'x', transport: _textTransport('ok')),
        ),
      ),
    );
    await tester.pump();

    expect(find.byType(TaskProgressView), findsOneWidget);
    expect(find.textContaining('未收到结果'), findsOneWidget);
    expect(
      find.byType(CircularProgressIndicator),
      findsNothing,
      reason: '恢复行绝不渲染永久旋转的假进度',
    );
    expect(find.byIcon(Icons.close), findsOneWidget);
  });

  testWidgets('工具轮收尾：真实工具步骤随 assistant 行落盘，UI 当场渲染 chip', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();

    // 两轮 transport：第一轮吐 tool_calls，第二轮收最终文本。
    int round = 0;
    Future<Stream<String>> toolTransport(
      Uri url,
      Map<String, String> headers,
      String body,
    ) async {
      round++;
      if (round == 1) {
        return Stream<String>.fromIterable(<String>[
          'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1",'
              '"function":{"name":"echo_probe","arguments":"{\\"x\\":\\"hi\\"}"}}]},'
              '"finish_reason":"tool_calls"}]}',
          'data: [DONE]',
        ]);
      }
      return Stream<String>.fromIterable(<String>[
        'data: {"choices":[{"delta":{"content":"完成"},"finish_reason":"stop"}]}',
        'data: [DONE]',
      ]);
    }

    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () => AiClient(
            apiKey: 'x',
            transport: toolTransport,
            // 测试本地回显工具：不接硬件、不联网，只为走真实工具调用链路。
            tools: <AiTool>[
              AiTool(
                name: 'echo_probe',
                description: '测试专用回显工具：返回入参，仅注入测试，不触碰硬件。',
                parameters: const <String, dynamic>{
                  'type': 'object',
                  'properties': <String, dynamic>{
                    'x': <String, dynamic>{'type': 'string'},
                  },
                },
                execute: (Map<String, dynamic> args) async =>
                    '{"ok": true, "echo": "${args['x']}"}',
              ),
            ],
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.enterText(find.byType(TextField), '用工具');
    await tester.pump();
    await tester.tap(find.byIcon(Icons.send));
    await tester.pumpAndSettle();

    // 落盘：user + assistant，assistant 行带 1 步 success 快照。
    final List<SessionLine> lines = store.currentMessages();
    expect(lines.length, 2);
    expect(lines[1].role, 'assistant');
    expect(lines[1].content, '完成');
    expect(lines[1].steps.length, 1);
    expect(lines[1].steps.single.tool, 'echo_probe');
    expect(find.text('echo_probe：已完成'), findsOneWidget);
    expect(lines[1].steps.single.status, TaskStepStatus.success);
    // UI 当场渲染 chip（实时行走 toolCalls 现算）。
    expect(find.byType(TaskProgressView), findsOneWidget);
  });

  testWidgets('天空目标请求：自动发送真实文本并消费，重建不重复', (tester) async {
    AgentPromptRequest? consumed;
    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          agentPrompt: const AgentPromptRequest(id: 1, prompt: '请接收真实目标'),
          onAgentPromptConsumed: (r) => consumed = r,
          clientFactory: () =>
              AiClient(apiKey: 'x', transport: _textTransport('已检查')),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(consumed?.id, 1);
    expect(findRich('请接收真实目标'), findsOneWidget);
    expect(findRich('已检查'), findsOneWidget);
    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          agentPrompt: const AgentPromptRequest(id: 1, prompt: '请接收真实目标'),
          onAgentPromptConsumed: (r) => consumed = r,
          clientFactory: () =>
              AiClient(apiKey: 'x', transport: _textTransport('已检查')),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(findRich('请接收真实目标'), findsOneWidget);
  });

  testWidgets('出错收尾：已执行工具步骤照实落盘，并在错误气泡里如实展示', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();

    // 第一轮吐 tool_calls，第二轮请求直接失败。
    int round = 0;
    Future<Stream<String>> flakyToolTransport(
      Uri url,
      Map<String, String> headers,
      String body,
    ) async {
      round++;
      if (round == 1) {
        return Stream<String>.fromIterable(<String>[
          'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1",'
              '"function":{"name":"echo_probe","arguments":"{\\"x\\":\\"hi\\"}"}}]},'
              '"finish_reason":"tool_calls"}]}',
          'data: [DONE]',
        ]);
      }
      throw AiException('Request failed (HTTP 500): Internal Server Error');
    }

    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () => AiClient(
            apiKey: 'x',
            transport: flakyToolTransport,
            tools: <AiTool>[
              AiTool(
                name: 'echo_probe',
                description: '测试专用回显工具：返回入参，仅注入测试，不触碰硬件。',
                parameters: const <String, dynamic>{
                  'type': 'object',
                  'properties': <String, dynamic>{
                    'x': <String, dynamic>{'type': 'string'},
                  },
                },
                execute: (Map<String, dynamic> args) async =>
                    '{"ok": true, "echo": "${args['x']}"}',
              ),
            ],
          ),
        ),
      ),
    );
    await tester.pump();

    await tester.enterText(find.byType(TextField), '用工具');
    await tester.pump();
    await tester.tap(find.byIcon(Icons.send));
    await tester.pumpAndSettle();

    // 步骤照实落盘（不因出错而丢）。
    final List<SessionLine> lines = store.currentMessages();
    expect(lines.last.role, 'assistant');
    expect(lines.last.steps.length, 1);
    expect(lines.last.steps.single.tool, 'echo_probe');
    // 错误气泡里也展示真实工具步骤 + 错误说明。
    expect(find.byType(TaskProgressView), findsOneWidget);
    expect(find.text('echo_probe：已完成'), findsOneWidget);
    expect(find.textContaining('HTTP 500'), findsOneWidget);
  });

  testWidgets('删除会话先弹确认：取消保留，确认才删除', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();
    final String s1 = store.currentId;
    store.appendLine(s1, const SessionLine(role: 'user', content: 'q'));
    store.createSession(title: '第二段');
    expect(store.sessions.length, 2);

    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () =>
              AiClient(apiKey: 'x', transport: _textTransport('ok')),
        ),
      ),
    );
    await tester.pump();

    await tester.tap(find.byIcon(Icons.menu));
    await tester.pumpAndSettle();
    await tester.tap(find.byIcon(Icons.delete_outline).first);
    await tester.pumpAndSettle();
    expect(find.text('删除这个会话？'), findsOneWidget);
    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();
    expect(store.sessions.length, 2);

    await tester.tap(find.byIcon(Icons.delete_outline).first);
    await tester.pumpAndSettle();
    await tester.tap(find.text('删除'));
    await tester.pumpAndSettle();
    expect(store.sessions.length, 1);
  });

  testWidgets(
    '会话抽屉搜索：输入匹配标题按大小写不敏感过滤，不匹配行隐藏；点命中行仍可切换',
    (tester) async {
      final ChatSessionStore store = await _pumpDrawerWithSessions(tester);
      final Finder field = find.byKey(
        const ValueKey<String>('chat-session-search-field'),
      );
      expect(field, findsOneWidget);
      expect(find.text('搜索会话标题或消息…'), findsOneWidget);
      expect(_drawerTiles(), findsNWidgets(3));

      await tester.enterText(field, 'radio');
      await tester.pump();

      expect(_drawerTiles(), findsOneWidget);
      expect(find.text('Radio Plan'), findsOneWidget);
      expect(find.text('新会话'), findsNothing, reason: '不匹配标题的会话行应隐藏');
      // 当前会话标题仍留在顶栏，但抽屉里对应行已被过滤掉。
      expect(find.text('星图观测'), findsOneWidget, reason: '仅顶栏保留当前会话标题');

      // 点命中行：仍按既有路径切换会话并关闭抽屉。
      await tester.tap(find.text('Radio Plan'));
      await tester.pumpAndSettle();
      expect(store.current?.title, 'Radio Plan');
    },
  );

  testWidgets('会话抽屉搜索：也能按会话消息内容命中（标题不匹配也显示）', (tester) async {
    final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
    await store.load();
    final String a = store.createSession(title: 'Alpha');
    store.appendLine(a, const SessionLine(role: 'user', content: '收听 145.800 MHz 卫星'));
    final String b = store.createSession(title: 'Beta');
    store.appendLine(b, const SessionLine(role: 'assistant', content: '天气良好'));
    await tester.pumpWidget(
      _wrap(
        ChatPage(
          isConfigured: true,
          store: store,
          clientFactory: () =>
              AiClient(apiKey: 'x', transport: _textTransport('ok')),
        ),
      ),
    );
    await tester.pump();
    await tester.tap(find.byIcon(Icons.menu));
    await tester.pumpAndSettle();
    await tester.enterText(
      find.byKey(const ValueKey<String>('chat-session-search-field')),
      '145.800',
    );
    await tester.pump();
    expect(_drawerTiles(), findsOneWidget);
    expect(find.text('Alpha'), findsOneWidget);
    expect(
      find.descendant(of: find.byType(Drawer), matching: find.text('Beta')),
      findsNothing,
    );
  });

  testWidgets('会话抽屉搜索：无匹配显示无匹配文案，清除筛选恢复全部会话', (tester) async {
    await _pumpDrawerWithSessions(tester);
    final Finder field = find.byKey(
      const ValueKey<String>('chat-session-search-field'),
    );

    await tester.enterText(field, '不存在的会话');
    await tester.pump();

    expect(_drawerTiles(), findsNothing);
    expect(find.text('没有匹配的会话'), findsOneWidget);
    final Finder clearFilters = find.byKey(
      const ValueKey<String>('chat-session-search-clear-filters'),
    );
    expect(clearFilters, findsOneWidget);
    expect(find.text('清除筛选'), findsOneWidget);

    await tester.tap(clearFilters);
    await tester.pump();

    expect(_drawerTiles(), findsNWidgets(3));
    expect(find.text('没有匹配的会话'), findsNothing);
    expect(find.text('新会话'), findsOneWidget);
    expect(find.text('Radio Plan'), findsOneWidget);
  });

  testWidgets('会话抽屉搜索：仅非空时出现后缀清除按钮，清除后恢复全部会话', (tester) async {
    await _pumpDrawerWithSessions(tester);
    final Finder field = find.byKey(
      const ValueKey<String>('chat-session-search-field'),
    );
    final Finder clear = find.byKey(
      const ValueKey<String>('chat-session-search-clear'),
    );
    expect(clear, findsNothing, reason: '空查询不显示清除按钮');

    await tester.enterText(field, '星图');
    await tester.pump();
    expect(_drawerTiles(), findsOneWidget);
    expect(clear, findsOneWidget);
    expect(find.text('星图观测'), findsNWidgets(2), reason: '顶栏 + 抽屉命中行');

    await tester.tap(clear);
    await tester.pump();

    expect(_drawerTiles(), findsNWidgets(3));
    expect(find.text('新会话'), findsOneWidget);
    expect(find.text('Radio Plan'), findsOneWidget);
    expect(clear, findsNothing);
    expect(tester.widget<TextField>(field).controller!.text, isEmpty);
  });
}

/// 会话抽屉内的会话行（限定在 Drawer 内，排除页面其它列表）。
Finder _drawerTiles() => find.descendant(
  of: find.byType(Drawer),
  matching: find.byType(ListTile),
);

/// 建 3 个会话（「新会话」/「Radio Plan」/「星图观测」，当前为后者）并打开抽屉。
Future<ChatSessionStore> _pumpDrawerWithSessions(WidgetTester tester) async {
  final ChatSessionStore store = ChatSessionStore(kv: _MemKv());
  await store.load();
  store.createSession(title: 'Radio Plan');
  store.createSession(title: '星图观测');
  await tester.pumpWidget(
    _wrap(
      ChatPage(
        isConfigured: true,
        store: store,
        clientFactory: () =>
            AiClient(apiKey: 'x', transport: _textTransport('ok')),
      ),
    ),
  );
  await tester.pump();
  await tester.tap(find.byIcon(Icons.menu));
  await tester.pumpAndSettle();
  return store;
}
