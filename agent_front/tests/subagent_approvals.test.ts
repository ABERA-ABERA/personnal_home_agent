import assert from 'node:assert/strict'
import test from 'node:test'
import { FastApiSseTransport } from '../src/adapters/fastApiSseTransport'
import { useToolApprovals } from '../src/composables/useToolApprovals'
import type { ToolApprovalChoice, ToolApprovalRecord } from '../src/types/approval'
import {
  formatToolArgsPlainText,
  partitionAnchoredApprovals,
} from '../src/utils/approvalTimeline'

function makeApproval(overrides: Partial<ToolApprovalRecord> = {}): ToolApprovalRecord {
  const status = overrides.status ?? 'pending'
  return {
    type: 'tool_approval',
    id: overrides.id ?? 'appr-1',
    session_id: overrides.session_id ?? 'sess-1',
    run_id: overrides.run_id ?? 'run-1',
    agent_name: overrides.agent_name ?? '计算助手',
    tool_name: overrides.tool_name ?? 'compute',
    tool_args: overrides.tool_args ?? { query: '6*7' },
    after_message_id:
      overrides.after_message_id !== undefined ? overrides.after_message_id : 'msg-1',
    status,
    choices: overrides.choices ?? (status === 'pending' ? ['approve', 'reject'] : []),
    created_at: overrides.created_at ?? '2026-12-13T08:00:00Z',
    resolved_at:
      overrides.resolved_at !== undefined
        ? overrides.resolved_at
        : status === 'pending'
          ? null
          : '2026-12-13T08:01:00Z',
  }
}

function createSseStream(
  chunks: string[],
  options?: { closeAtEnd?: boolean; signal?: AbortSignal },
): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder()
  const closeAtEnd = options?.closeAtEnd ?? true
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk))
      }
      if (closeAtEnd) {
        controller.close()
        return
      }
      const onAbort = () => {
        try {
          controller.error(new DOMException('Aborted', 'AbortError'))
        } catch {
          // already closed
        }
      }
      if (options?.signal?.aborted) {
        onAbort()
      } else {
        options?.signal?.addEventListener('abort', onAbort, { once: true })
      }
    },
  })
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

test('1. 刷新与重新登录前后恢复待审批与历史记录，按 ID 去重并统计会话待审批数', async () => {
  const originalFetch = globalThis.fetch
  const authHeaders: string[] = []
  let currentToken = 'token-login-1'

  const pendingOnServer = [
    makeApproval({ id: 'a1', session_id: 's1', status: 'pending' }),
    makeApproval({ id: 'a1', session_id: 's1', status: 'pending' }), // duplicate id
    makeApproval({ id: 'a2', session_id: 's2', status: 'pending', agent_name: '搜索助手' }),
  ]
  const historyForS1 = [
    makeApproval({ id: 'a0', session_id: 's1', status: 'approved', created_at: '2026-12-13T07:50:00Z' }),
    makeApproval({ id: 'a1', session_id: 's1', status: 'pending', created_at: '2026-12-13T08:00:00Z' }),
    makeApproval({ id: 'a3', session_id: 's1', status: 'cancelled', created_at: '2026-12-13T08:02:00Z' }),
  ]

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const headers = new Headers(init?.headers)
    authHeaders.push(headers.get('Authorization') ?? '')
    if (url === '/chat/approvals') {
      return new Response(JSON.stringify(pendingOnServer), { status: 200 })
    }
    if (url === '/chat/approvals?session_id=s1&pending_only=false') {
      return new Response(JSON.stringify(historyForS1), { status: 200 })
    }
    throw new Error(`Unexpected fetch: ${url}`)
  }) as typeof fetch

  try {
    const transport1 = new FastApiSseTransport({
      getEndpointUrl: () => '/chat/stream',
      getAuthToken: () => currentToken,
    })
    const approvals1 = useToolApprovals(transport1)
    await approvals1.syncPendingApprovals()
    approvals1.setActiveSession('s1')
    await approvals1.syncSessionApprovals('s1')

    assert.equal(approvals1.pendingCountBySession.value.get('s1'), 1)
    assert.equal(approvals1.pendingCountBySession.value.get('s2'), 1)
    assert.deepEqual(
      approvals1.activeSessionApprovals.value.map((x) => x.id),
      ['a0', 'a1', 'a3'],
    )

    // Simulate page refresh / re-login with a new token and fresh state instances
    currentToken = 'token-login-2'
    const transport2 = new FastApiSseTransport({
      getEndpointUrl: () => '/chat/stream',
      getAuthToken: () => currentToken,
    })
    const approvals2 = useToolApprovals(transport2)
    await approvals2.syncPendingApprovals()
    approvals2.setActiveSession('s1')
    await approvals2.syncSessionApprovals('s1')

    assert.equal(approvals2.activePendingCount.value, 1)
    assert.equal(approvals2.pendingCountBySession.value.get('s2'), 1)
    assert.ok(authHeaders.includes('Bearer token-login-1'))
    assert.ok(authHeaders.includes('Bearer token-login-2'))
    console.info('[LOG] refresh_and_relogin_recovery_ok', {
      s1HistoryIds: approvals2.activeSessionApprovals.value.map((x) => x.id),
      s2Pending: approvals2.pendingCountBySession.value.get('s2'),
    })
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('2. 切换账号清理旧状态，且早发出的请求结果不会覆盖新账号或新会话数据', async () => {
  const slowPending = deferred<ToolApprovalRecord[]>()
  const slowSessionA = deferred<ToolApprovalRecord[]>()
  let mode: 'old-slow' | 'new-fast' = 'old-slow'

  const approvals = useToolApprovals({
    async listPendingApprovals() {
      if (mode === 'old-slow') return slowPending.promise
      return [makeApproval({ id: 'new-1', session_id: 's-new', agent_name: '新账号助手' })]
    },
    async listSessionApprovals(sessionId: string) {
      if (sessionId === 's-old') return slowSessionA.promise
      return [makeApproval({ id: 'new-1', session_id: 's-new', agent_name: '新账号助手' })]
    },
    async getApproval(id: string) {
      return makeApproval({ id })
    },
    async decideApproval(id: string, decision: ToolApprovalChoice) {
      return makeApproval({ id, status: decision === 'approve' ? 'approved' : 'rejected' })
    },
  })

  // Old account triggers slow in-flight requests
  approvals.setActiveSession('s-old')
  const oldPendingReq = approvals.syncPendingApprovals()
  const oldSessionReq = approvals.syncSessionApprovals('s-old')

  // Switch account before old requests resolve
  approvals.resetAll()
  mode = 'new-fast'
  approvals.setActiveSession('s-new')
  await approvals.syncPendingApprovals()
  await approvals.syncSessionApprovals('s-new')

  // Now resolve stale requests from old account
  slowPending.resolve([makeApproval({ id: 'stale-pending', session_id: 's-old' })])
  slowSessionA.resolve([makeApproval({ id: 'stale-session', session_id: 's-old' })])
  await Promise.all([oldPendingReq, oldSessionReq])

  assert.equal(approvals.pendingById.value['stale-pending'], undefined)
  assert.equal(approvals.sessionApprovalsById.value['s-old'], undefined)
  assert.deepEqual(
    approvals.activeSessionApprovals.value.map((x) => x.id),
    ['new-1'],
  )
  console.info('[LOG] account_switch_and_stale_guard_ok', {
    activeIds: approvals.activeSessionApprovals.value.map((x) => x.id),
  })
})

test('3. /chat/notifications 处理 ready、approval_changed、Last-Event-ID 重连、subagent_reply 与 401', async () => {
  const originalFetch = globalThis.fetch
  const seenHeaders: Array<{ auth: string | null; lastEventId: string | null }> = []
  let connectionAttempt = 0
  let unauthorizedCalled = 0

  const abortController = new AbortController()
  const readyEvents: number[] = []
  const reconnectEvents: number[] = []
  const approvalChangedEvents: Array<{ sessionId: string; runId: string }> = []
  const subagentReplies: Array<{ sessionId: string; messageId: string }> = []

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url !== '/chat/notifications') {
      throw new Error(`Unexpected URL: ${url}`)
    }
    const headers = new Headers(init?.headers)
    seenHeaders.push({
      auth: headers.get('Authorization'),
      lastEventId: headers.get('Last-Event-ID'),
    })
    connectionAttempt += 1

    if (connectionAttempt === 1) {
      // First connection: ready + approval_changed, then stream drops
      return new Response(
        createSseStream([
          'id: 100-0\nevent: ready\ndata: {}\n\n',
          'id: 101-0\nevent: approval_changed\ndata: {"session_id":"sess-1","run_id":"run-9"}\n\n',
        ]),
        { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
      )
    }

    if (connectionAttempt === 2) {
      // Reconnect: receives subagent_reply on open SSE stream, then aborts cleanly
      const stream = createSseStream(
        [
          'id: 102-0\nevent: subagent_reply\ndata: {"session_id":"sess-1","message_id":"msg-99"}\n\n',
        ],
        { closeAtEnd: false, signal: init?.signal ?? undefined },
      )
      return new Response(stream, {
        status: 200,
        headers: { 'Content-Type': 'text/event-stream' },
      })
    }

    return new Response(JSON.stringify({ detail: 'Unauthorized' }), { status: 401 })
  }) as typeof fetch

  try {
    const transport = new FastApiSseTransport({
      getEndpointUrl: () => '/chat/stream',
      getAuthToken: () => 'jwt-abc',
      reconnectBaseDelayMs: 15,
      onUnauthorized: () => {
        unauthorizedCalled += 1
      },
    })

    await transport.listenForReplies(
      abortController.signal,
      (sessionId, messageId) => {
        subagentReplies.push({ sessionId, messageId })
        abortController.abort()
      },
      {
        onReady: () => readyEvents.push(Date.now()),
        onReconnect: () => reconnectEvents.push(Date.now()),
        onApprovalChanged: (sessionId, runId) => {
          approvalChangedEvents.push({ sessionId, runId })
        },
      },
    )

    assert.equal(seenHeaders.length, 2)
    assert.equal(seenHeaders[0].auth, 'Bearer jwt-abc')
    assert.equal(seenHeaders[0].lastEventId, null)
    assert.equal(seenHeaders[1].lastEventId, '101-0')
    assert.equal(readyEvents.length, 1)
    assert.equal(reconnectEvents.length, 1)
    assert.deepEqual(approvalChangedEvents, [{ sessionId: 'sess-1', runId: 'run-9' }])
    assert.deepEqual(subagentReplies, [{ sessionId: 'sess-1', messageId: 'msg-99' }])

    // Verify 401 triggers existing unauthorized callback
    const abort401 = new AbortController()
    await transport.listenForReplies(abort401.signal, () => {})
    assert.equal(unauthorizedCalled, 1)

    console.info('[LOG] notifications_sse_lifecycle_ok', {
      reconnectCursor: seenHeaders[1].lastEventId,
      approvalChangedEvents,
      subagentReplies,
      unauthorizedCalled,
    })
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('4. 主 Agent 对话流与待审批子 Agent 并行运行互不阻塞', async () => {
  const originalFetch = globalThis.fetch

  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.startsWith('/chat/approvals')) {
      return new Response(
        JSON.stringify([makeApproval({ id: 'p-1', session_id: 'sess-1', status: 'pending' })]),
        { status: 200 },
      )
    }
    if (url.startsWith('/chat/stream/sess-1')) {
      return new Response(
        createSseStream([
          'id: 1-0\nevent: text_delta\ndata: {"delta":"主助手继续正常回复"}\n\n',
          'id: 2-0\nevent: done\ndata: {}\n\n',
        ]),
        { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
      )
    }
    throw new Error(`Unexpected fetch: ${url}`)
  }) as typeof fetch

  try {
    let completedText = ''
    const transport = new FastApiSseTransport({
      getEndpointUrl: () => '/chat/stream',
      getAuthToken: () => 'jwt-abc',
      onRunUpdate: (summary) => {
        if (summary.status === 'completed') {
          completedText = summary.question
        }
      },
    })
    transport.setThreadId('sess-1')
    const approvals = useToolApprovals(transport)
    approvals.setActiveSession('sess-1')
    await approvals.syncSessionApprovals('sess-1')
    assert.equal(approvals.activePendingCount.value, 1)

    const sendRes = await transport.send({
      id: 'cmd-1',
      method: 'run.start',
      params: {
        input: {
          messages: [{ id: 'human-1', type: 'human', content: '主会话问题' }],
        },
      },
    } as never)

    assert.equal(sendRes?.type, 'success')
    await new Promise((r) => setTimeout(r, 40))
    const state = await transport.getState<{ messages: Array<{ content: unknown }> }>()
    assert.equal(completedText, '主会话问题')
    assert.equal(state.values.messages.length, 2)
    assert.equal(approvals.activePendingCount.value, 1)
    console.info('[LOG] main_chat_while_subagent_pending_ok', {
      messageCount: state.values.messages.length,
      pendingApprovals: approvals.activePendingCount.value,
    })
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('5. 并行审批分别展示与处理：提交一条只禁用该条按钮，分别允许与拒绝', async () => {
  const gate1 = deferred<ToolApprovalRecord>()
  const approvals = useToolApprovals({
    async listPendingApprovals() {
      return [
        makeApproval({ id: 'par-1', tool_name: 'web_search', created_at: '2026-12-13T08:00:00Z' }),
        makeApproval({ id: 'par-2', tool_name: 'write_file', created_at: '2026-12-13T08:00:01Z' }),
      ]
    },
    async listSessionApprovals() {
      return [
        makeApproval({ id: 'par-1', tool_name: 'web_search', created_at: '2026-12-13T08:00:00Z' }),
        makeApproval({ id: 'par-2', tool_name: 'write_file', created_at: '2026-12-13T08:00:01Z' }),
      ]
    },
    async getApproval(id: string) {
      return makeApproval({ id })
    },
    async decideApproval(id: string, decision: ToolApprovalChoice) {
      if (id === 'par-1') return gate1.promise
      return makeApproval({
        id,
        tool_name: 'write_file',
        status: decision === 'approve' ? 'approved' : 'rejected',
        choices: [],
      })
    },
  })

  approvals.setActiveSession('sess-1')
  await approvals.syncSessionApprovals('sess-1')

  const p1 = approvals.submitDecision('par-1', 'approve')
  assert.equal(approvals.submittingById.value['par-1'], true)
  assert.equal(Boolean(approvals.submittingById.value['par-2']), false)

  // par-2 can be rejected independently while par-1 is still submitting
  const res2 = await approvals.submitDecision('par-2', 'reject')
  assert.equal(res2?.status, 'rejected')
  assert.deepEqual(res2?.choices, [])

  gate1.resolve(makeApproval({ id: 'par-1', tool_name: 'web_search', status: 'approved', choices: [] }))
  const res1 = await p1
  assert.equal(res1?.status, 'approved')
  assert.equal(approvals.activePendingCount.value, 0)
  console.info('[LOG] parallel_approvals_independent_ok', {
    statuses: approvals.activeSessionApprovals.value.map((x) => `${x.id}:${x.status}`),
  })
})

test('6. after_message_id 锚定插入与缺失锚点回退末尾，工具参数纯文本格式化', () => {
  const messages = [
    { id: 'u1' },
    { id: 'local-ai-1', additional_kwargs: { conversation_message: { id: 'srv-ai-1' } } },
    { id: 'local-ai-2' },
  ]
  const records = [
    makeApproval({ id: 'x-missing', after_message_id: 'non-existent', created_at: '2026-12-13T08:00:01Z' }),
    makeApproval({ id: 'x-null', after_message_id: null, created_at: '2026-12-13T08:00:03Z' }),
    makeApproval({ id: 'x-msg1', after_message_id: 'srv-ai-1', created_at: '2026-12-13T08:00:02Z' }),
    makeApproval({ id: 'x-msg2', after_message_id: 'srv-ai-2', created_at: '2026-12-13T08:00:04Z' }),
  ]

  const partitioned = partitionAnchoredApprovals(messages, records, {
    'local-ai-2': 'srv-ai-2',
  })

  assert.deepEqual(
    (partitioned.byMessageIndex.get(1) ?? []).map((x) => x.id),
    ['x-msg1'],
  )
  assert.deepEqual(
    (partitioned.byMessageIndex.get(2) ?? []).map((x) => x.id),
    ['x-msg2'],
  )
  assert.deepEqual(
    partitioned.trailing.map((x) => x.id),
    ['x-missing', 'x-null'],
  )
  assert.equal(
    formatToolArgsPlainText({ html: '<script>alert(1)</script>' }),
    '{\n  "html": "<script>alert(1)</script>"\n}',
  )
  console.info('[LOG] anchoring_and_plain_args_ok', {
    idx1: (partitioned.byMessageIndex.get(1) ?? []).map((x) => x.id),
    idx2: (partitioned.byMessageIndex.get(2) ?? []).map((x) => x.id),
    trailing: partitioned.trailing.map((x) => x.id),
  })
})

test('7. HTTP 409 与网络中断时先重新查询最新状态，再由用户决定是否重试', async () => {
  let decideCalls = 0
  let getCalls = 0
  let scenario: '409-resolved' | 'network-still-pending' = '409-resolved'

  const approvals = useToolApprovals({
    async listPendingApprovals() {
      return [makeApproval({ id: 'err-1', status: 'pending' })]
    },
    async listSessionApprovals() {
      return [makeApproval({ id: 'err-1', status: 'pending' })]
    },
    async getApproval(id: string) {
      getCalls += 1
      if (scenario === '409-resolved') {
        return makeApproval({ id, status: 'cancelled', choices: [] })
      }
      return makeApproval({ id, status: 'pending', choices: ['approve', 'reject'] })
    },
    async decideApproval() {
      decideCalls += 1
      if (scenario === '409-resolved') {
        const err = new Error('审批已处理或任务已停止，请刷新') as Error & { status?: number }
        err.status = 409
        throw err
      }
      throw new TypeError('Failed to fetch')
    },
  })

  approvals.setActiveSession('sess-1')
  await approvals.syncSessionApprovals('sess-1')

  // Case A: 409 -> re-query finds already cancelled -> sync status, no auto-retry
  const resA = await approvals.submitDecision('err-1', 'approve')
  assert.equal(decideCalls, 1)
  assert.equal(getCalls, 1)
  assert.equal(resA?.status, 'cancelled')
  assert.ok(approvals.noticeById.value['err-1'])
  assert.equal(approvals.errorById.value['err-1'], undefined)

  // Case B: network interruption -> re-query finds still pending -> show retry prompt, no auto-retry
  scenario = 'network-still-pending'
  approvals.applySingleApproval(makeApproval({ id: 'err-2', status: 'pending' }))
  const resB = await approvals.submitDecision('err-2', 'reject')
  assert.equal(decideCalls, 2)
  assert.equal(getCalls, 2)
  assert.equal(resB?.status, 'pending')
  assert.match(approvals.errorById.value['err-2'] ?? '', /重试/)
  console.info('[LOG] conflict_409_and_network_recovery_ok', {
    decideCalls,
    getCalls,
    noticeA: approvals.noticeById.value['err-1'],
    errorB: approvals.errorById.value['err-2'],
  })
})
