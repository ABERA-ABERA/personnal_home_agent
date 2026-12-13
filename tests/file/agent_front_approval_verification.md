# 前端子 Agent 工具审批实现与验证记录

2026-12-13（Asia/Shanghai）。改动范围仅限 `agent_front/` 前端代码与测试，后端接口未修改。

## 实现摘要

- 类型与纯文本工具：新增 [approval.ts](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/agent_front/src/types/approval.ts) 与 [approvalTimeline.ts](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/agent_front/src/utils/approvalTimeline.ts)，负责 `tool_approval` 类型定义、按 `id` 去重与按 `created_at` 排序、按 `after_message_id`（及末尾回退）锚定插入，以及工具参数纯文本格式化。
- 接口与通知流：新增 [approvals.ts](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/agent_front/src/api/approvals.ts) 接入 `GET /chat/approvals`、`GET /chat/approvals?session_id={session_id}&pending_only=false`、`GET /chat/approvals/{approval_id}` 与 `POST /chat/approvals/{approval_id}/decision`（复用 Bearer Token）；扩展 [fastApiSseTransport.ts](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/agent_front/src/adapters/fastApiSseTransport.ts) 的 `/chat/notifications`，支持 `ready`、`approval_changed`、`subagent_reply`、`Last-Event-ID` 断线重连和 HTTP 401 处理。
- 状态与界面：新增 [useToolApprovals.ts](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/agent_front/src/composables/useToolApprovals.ts) 与 [SubagentApprovalBar.vue](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/agent_front/src/components/SubagentApprovalBar.vue)，更新 [ConversationSidebar.vue](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/agent_front/src/components/ConversationSidebar.vue) 与 [ChatWorkspace.vue](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/agent_front/src/components/ChatWorkspace.vue)。待审批时主 Agent 输入框、发送按钮和流式回复保持可用，提交决定仅禁用当前审批条按钮，切账号时清理旧状态并防止旧请求覆盖新会话数据。

## 模拟 API 与 SSE 自动化验证

在 `agent_front/` 下使用 `esbuild` 打包并通过 Node 内置测试运行器执行 [subagent_approvals.test.ts](file:///f:/5.develop/1.python/personal_agent/personnal_home_agent/agent_front/tests/subagent_approvals.test.ts)：

- 7/7 用例全部通过（`pass 7`, `fail 0`）：
  1. 刷新与重新登录前后恢复待审批与历史记录，按 ID 去重并统计会话待审批数。
  2. 切换账号清理旧状态，且早发出的请求结果不会覆盖新账号或新会话数据。
  3. `/chat/notifications` 正确处理 `ready`、`approval_changed`、带 `Last-Event-ID` 重连、`subagent_reply` 与 HTTP 401。
  4. 主 Agent 对话流与待审批子 Agent 并行运行互不阻塞。
  5. 并行审批分别展示与处理，提交一条只禁用该条按钮，支持分别允许一次与拒绝。
  6. `after_message_id` 锚定插入（含本地消息映射服务端 ID）及缺失/空锚点回退末尾，工具参数纯文本格式化。
  7. HTTP 409 与网络中断时先重新查询最新状态，已流转终态则同步状态，仍为 `pending` 则提示用户决定是否重试。

关键测试日志输出：

```text
[LOG] refresh_and_relogin_recovery_ok { s1HistoryIds: [ 'a0', 'a1', 'a3' ], s2Pending: 1 }
[LOG] account_switch_and_stale_guard_ok { activeIds: [ 'new-1' ] }
[LOG] notifications_sse_lifecycle_ok {
  reconnectCursor: '101-0',
  approvalChangedEvents: [ { sessionId: 'sess-1', runId: 'run-9' } ],
  subagentReplies: [ { sessionId: 'sess-1', messageId: 'msg-99' } ],
  unauthorizedCalled: 1
}
[LOG] main_chat_while_subagent_pending_ok { messageCount: 2, pendingApprovals: 1 }
[LOG] parallel_approvals_independent_ok { statuses: [ 'par-1:approved', 'par-2:rejected' ] }
[LOG] anchoring_and_plain_args_ok {
  idx1: [ 'x-msg1' ],
  idx2: [ 'x-msg2' ],
  trailing: [ 'x-missing', 'x-null' ]
}
[LOG] conflict_409_and_network_recovery_ok {
  decideCalls: 2,
  getCalls: 2,
  noticeA: '审批状态已同步为最新结果',
  errorB: '网络中断，已重新查询最新状态（仍待审批），请决定是否重试。'
}
```

## 前端生产构建验证

在 `agent_front/` 执行 `npm.cmd run build`（`vue-tsc -b && vite build`）：

- 退出码 `0`，类型检查与生产构建均通过（`2117 modules transformed`, `dist/index.html`, `dist/assets/index-CO_Ao3Ux.css`, `dist/assets/index-dnz5R707.js` 生成成功）。
