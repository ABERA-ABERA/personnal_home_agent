import type { AgentServerAdapter } from '@langchain/langgraph-sdk/stream'

type EventStreamHandle = ReturnType<NonNullable<AgentServerAdapter['openEventStream']>>
import type {
  Command,
  CommandResponse,
  ContentBlock,
  ErrorResponse,
  Event,
  Message,
  SubscribeParams,
} from '@langchain/protocol'
import type {
  ChatTransportChannel,
  FastApiSseEventType,
  RawSseLogItem,
  RawWsLogItem,
  StreamRunSummary,
  WsMonitorSummary,
} from '../types/stream'
import type {
  ConversationMessageMeta,
  IncomingMessageMetaPatch,
  MessageUsage,
} from '../types/message'
import type {
  ConversationMessageRecord,
  ConversationSessionRecord,
} from '../types/conversation'
import type {
  NotificationStreamHandlers,
  ToolApprovalChoice,
  ToolApprovalRecord,
} from '../types/approval'
import {
  fetchApprovalById,
  fetchPendingApprovals,
  fetchSessionApprovals,
  submitApprovalDecision,
} from '../api/approvals'
import {
  deleteConversation,
  fetchConversationMessages,
  fetchConversations,
  normalizeImageBlockRecord,
  parseStoredMessageContent,
  renameConversation,
  setConversationPinned,
} from '../api/conversations'

export interface FastApiSseTransportCallbacks {
  getEndpointUrl: () => string
  getChannel?: () => ChatTransportChannel
  getUserId?: () => string | null
  getAuthToken?: () => string | null
  reconnectBaseDelayMs?: number
  maxReconnectAttempts?: number
  onUnauthorized?: (detail?: string) => void
  onRawEvent?: (item: RawSseLogItem) => void
  onRunUpdate?: (summary: StreamRunSummary) => void
  onWsEvent?: (item: RawWsLogItem) => void
  onWsUpdate?: (summary: WsMonitorSummary) => void
  onMessageMeta?: (messageId: string, meta: ConversationMessageMeta) => void
}

interface StoredMessage {
  id: string
  type: 'human' | 'ai' | 'tool'
  content: string | ContentBlock[]
  tool_calls?: Array<{
    id: string
    name: string
    args: Record<string, unknown>
    type: 'tool_call'
  }>
  tool_call_id?: string
  name?: string
  status?: 'success' | 'error'
  additional_kwargs?: Record<string, unknown>
  usage_metadata?: MessageUsage
}

interface ActiveAiTurn {
  messageId: string
  blockIndex: number
  textOpen: boolean
  textBuffer: string
  blocks: ContentBlock[]
  toolCalls: Array<{
    id: string
    name: string
    args: Record<string, unknown>
    type: 'tool_call'
  }>
  meta: ConversationMessageMeta
}

async function* readSseFrames(body: ReadableStream<Uint8Array>): AsyncGenerator<string> {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const frames = buffer.split(/\r?\n\r?\n/)
      buffer = frames.pop() ?? ''
      yield* frames
    }
    buffer += decoder.decode()
    if (buffer.trim()) yield buffer
  } finally {
    void reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}

class StreamSubscriberQueue {
  private queue: Event[] = []
  private waiters: Array<(result: IteratorResult<Event>) => void> = []
  private closed = false
  readonly filter: SubscribeParams

  constructor(filter: SubscribeParams) {
    this.filter = filter
  }

  matches(event: Event): boolean {
    const channel =
      event.method === 'input.requested' || event.method === 'input.answered'
        ? 'input'
        : event.method
    return this.filter.channels.includes(channel as SubscribeParams['channels'][number])
  }

  push(event: Event): void {
    if (this.closed || !this.matches(event)) return
    const waiter = this.waiters.shift()
    if (waiter) {
      waiter({ done: false, value: event })
      return
    }
    this.queue.push(event)
  }

  close(): void {
    if (this.closed) return
    this.closed = true
    while (this.waiters.length > 0) {
      this.waiters.shift()?.({ done: true, value: undefined })
    }
  }

  iterable(): AsyncIterable<Event> {
    return {
      [Symbol.asyncIterator]: () => ({
        next: async (): Promise<IteratorResult<Event>> => {
          if (this.queue.length > 0) {
            return { done: false, value: this.queue.shift()! }
          }
          if (this.closed) {
            return { done: true, value: undefined }
          }
          return await new Promise((resolve) => {
            this.waiters.push(resolve)
          })
        },
        return: async (): Promise<IteratorResult<Event>> => {
          this.close()
          return { done: true, value: undefined }
        },
      }),
    }
  }
}

/**
 * Adapts the FastAPI SSE endpoint (`GET /chat/stream?question=...`) into
 * LangChain's `AgentServerAdapter` protocol so `@langchain/vue`'s `useStream`,
 * `useMessages`, and `useToolCalls` drive the UI natively.
 */
export class FastApiSseTransport implements AgentServerAdapter {
  private _threadId = 'default-thread'
  private callbacks: FastApiSseTransportCallbacks
  private eventBufferByThread = new Map<string, Event[]>()
  private subscribers = new Set<StreamSubscriberQueue>()
  private seqCounter = 0
  private rawSeqCounter = 0
  private wsSeqCounter = 0
  private abortController: AbortController | null = null
  private activeWebSocket: WebSocket | null = null
  private historyByThread = new Map<string, StoredMessage[]>()
  private pendingInterruptByThread = new Map<string, { id: string; value: unknown }>()
  private sessionSeqByThread = new Map<string, number>()
  private pendingResumeByThread = new Map<
    string,
    { question: string; lastEventId?: string | null; syncHistoryOnComplete?: boolean }
  >()
  private lastEventIdByThread = new Map<string, string>()

  constructor(callbacks: FastApiSseTransportCallbacks) {
    this.callbacks = callbacks
  }

  get threadId(): string {
    return this._threadId
  }

  setThreadId(threadId: string): void {
    if (this._threadId !== threadId) {
      this._threadId = threadId
    }
  }

  private async withAuthorizedToken<T>(operation: (token: string) => Promise<T>): Promise<T> {
    const token = this.callbacks.getAuthToken?.()?.trim()
    if (!token) throw new Error('登录状态无效，请重新登录')
    try {
      return await operation(token)
    } catch (error) {
      if ((error as { status?: number }).status === 401) {
        this.callbacks.onUnauthorized?.(error instanceof Error ? error.message : '登录已过期或 Token 无效')
      }
      throw error
    }
  }

  async listConversations(): Promise<ConversationSessionRecord[]> {
    return await this.withAuthorizedToken((token) => fetchConversations(token))
  }

  async listPendingApprovals(): Promise<ToolApprovalRecord[]> {
    return await this.withAuthorizedToken((token) => fetchPendingApprovals(token))
  }

  async listSessionApprovals(sessionId: string): Promise<ToolApprovalRecord[]> {
    return await this.withAuthorizedToken((token) => fetchSessionApprovals(sessionId, token))
  }

  async getApproval(approvalId: string): Promise<ToolApprovalRecord> {
    return await this.withAuthorizedToken((token) => fetchApprovalById(approvalId, token))
  }

  async decideApproval(
    approvalId: string,
    decision: ToolApprovalChoice,
  ): Promise<ToolApprovalRecord> {
    return await this.withAuthorizedToken((token) =>
      submitApprovalDecision(approvalId, decision, token),
    )
  }

  async listenForReplies(
    signal: AbortSignal,
    onReply: (sessionId: string, messageId: string) => void,
    handlers?: NotificationStreamHandlers,
  ): Promise<void> {
    // This stream outlives individual chat turns and has its own Redis cursor.
    let cursor = ''
    const baseDelay = Math.max(10, this.callbacks.reconnectBaseDelayMs ?? 1000)
    let delay = baseDelay
    while (!signal.aborted) {
      const token = this.callbacks.getAuthToken?.()?.trim()
      if (!token) return
      const isReconnect = Boolean(cursor)
      try {
        const response = await fetch('/chat/notifications', {
          signal,
          headers: {
            Authorization: 'Bearer ' + token,
            ...(cursor ? { 'Last-Event-ID': cursor } : {}),
          },
        })
        if (response.status === 401 || response.status === 403) {
          this.callbacks.onUnauthorized?.()
          return
        }
        if (response.status === 422 && cursor) {
          cursor = ''
          throw new Error('通知游标已失效')
        }
        if (!response.ok || !response.body) throw new Error('通知连接失败')
        delay = baseDelay
        if (isReconnect) {
          handlers?.onReconnect?.()
        }
        for await (const frame of readSseFrames(response.body)) {
          if (signal.aborted) break
          const id = /^id:\s*([^\r\n]+?)\s*$/m.exec(frame)?.[1]
          const eventName = /^event:\s*([^\r\n]+?)\s*$/m.exec(frame)?.[1]
          if (!id || id === cursor || !eventName) continue
          if (eventName === 'ready') {
            cursor = id
            handlers?.onReady?.()
            continue
          }
          // A broken connection may leave an incomplete event after its id.
          const dataLines = frame
            .split(/\r?\n/)
            .filter((line) => line.startsWith('data:'))
            .map((line) => line.slice(5).trimStart())
          if (dataLines.length === 0) continue
          const data = JSON.parse(dataLines.join('\n')) as Record<string, unknown>
          if (eventName === 'subagent_reply') {
            if (typeof data.session_id !== 'string' || typeof data.message_id !== 'string') continue
            onReply(data.session_id, data.message_id)
            cursor = id
          } else if (eventName === 'approval_changed') {
            if (typeof data.session_id !== 'string' || typeof data.run_id !== 'string') continue
            handlers?.onApprovalChanged?.(data.session_id, data.run_id)
            cursor = id
          }
        }
      } catch {
        if (signal.aborted) return
      }
      await waitWithAbort(delay, signal).catch(() => {})
      delay = Math.min(15000, delay * 2)
    }
  }

  async loadConversationHistory(sessionId: string): Promise<void> {
    const records: ConversationMessageRecord[] = await this.withAuthorizedToken((token) =>
      fetchConversationMessages(sessionId, token),
    )

    const messages: StoredMessage[] = records.map((record) => {
      const meta: ConversationMessageMeta = {
        id: record.id,
        user_id: record.user_id,
        role: record.role,
        thread_id: record.thread_id,
        session_seq: record.session_seq,
        price: record.price,
        usage: record.usage,
        cache_hit: record.cache_hit,
        is_deleted: record.is_deleted,
        created_at: record.created_at,
      }
      this.callbacks.onMessageMeta?.(record.id, meta)
      return {
        id: record.id,
        type: record.role === 0 ? 'human' : 'ai',
        content: parseStoredMessageContent(record.content),
        ...(record.usage ? { usage_metadata: record.usage } : {}),
        additional_kwargs: { conversation_message: meta },
      }
    })

    // Clear stale local stream events so hydrating from server doesn't replay old deltas.
    this.eventBufferByThread.delete(sessionId)
    this.historyByThread.set(sessionId, messages)
    this.sessionSeqByThread.set(
      sessionId,
      records.reduce((max, record) => Math.max(max, record.session_seq), 0),
    )
  }

  async setConversationPinned(sessionId: string, isPinned: boolean): Promise<void> {
    await this.withAuthorizedToken((token) => setConversationPinned(sessionId, isPinned, token))
  }

  async renameConversation(sessionId: string, title: string): Promise<void> {
    await this.withAuthorizedToken((token) => renameConversation(sessionId, title, token))
  }

  async deleteConversation(sessionId: string): Promise<void> {
    await this.withAuthorizedToken((token) => deleteConversation(sessionId, token))
    this.resetConversation(sessionId)
  }

  private getThreadHistory(threadId = this._threadId): StoredMessage[] {
    let list = this.historyByThread.get(threadId)
    if (!list) {
      list = []
      this.historyByThread.set(threadId, list)
    }
    return list
  }

  private getThreadEvents(threadId = this._threadId): Event[] {
    let list = this.eventBufferByThread.get(threadId)
    if (!list) {
      list = []
      this.eventBufferByThread.set(threadId, list)
    }
    return list
  }

  resetConversation(threadId = this._threadId): void {
    this.abortActiveRun()
    this.eventBufferByThread.delete(threadId)
    this.historyByThread.delete(threadId)
    this.pendingInterruptByThread.delete(threadId)
    this.sessionSeqByThread.delete(threadId)
    this.pendingResumeByThread.delete(threadId)
    this.lastEventIdByThread.delete(threadId)
  }

  prepareAutoResume(
    sessionId: string,
    params: { question: string; lastEventId?: string | null; syncHistoryOnComplete?: boolean },
  ): boolean {
    const trimmed = params.question.trim()
    if (!trimmed || trimmed.includes('\0')) return false
    const resolvedCursor = params.lastEventId ?? this.lastEventIdByThread.get(sessionId) ?? null
    this.eventBufferByThread.delete(sessionId)
    this.pendingResumeByThread.set(sessionId, {
      question: trimmed,
      lastEventId: resolvedCursor,
      syncHistoryOnComplete: Boolean(params.syncHistoryOnComplete),
    })
    return true
  }

  private buildStreamBasePath(targetThreadId: string): { basePath: string; existingQuery: string } {
    const rawEndpoint = this.callbacks.getEndpointUrl().trim() || '/chat/stream'
    const [basePathPart, existingQuery = ''] = rawEndpoint.split('?')
    const normalizedBase = basePathPart.replace(/\/+$/, '')
    const encodedStreamId = encodeURIComponent(targetThreadId)
    const basePath = normalizedBase.includes('{streamid}')
      ? normalizedBase.replace('{streamid}', encodedStreamId)
      : `${normalizedBase}/${encodedStreamId}`
    return { basePath, existingQuery }
  }

  private nextSessionSeq(threadId: string): number {
    const next = (this.sessionSeqByThread.get(threadId) ?? 0) + 1
    this.sessionSeqByThread.set(threadId, next)
    return next
  }

  private buildCompositeThreadId(sessionId: string): string {
    const uid = this.callbacks.getUserId?.()?.trim()
    return uid ? `${uid}:${sessionId}` : sessionId
  }

  private createDefaultMeta(
    messageId: string,
    role: 0 | 1,
    sessionId: string,
  ): ConversationMessageMeta {
    return {
      id: messageId,
      user_id: this.callbacks.getUserId?.() ?? null,
      role,
      thread_id: this.buildCompositeThreadId(sessionId),
      session_seq: this.nextSessionSeq(sessionId),
      price: null,
      usage: null,
      cache_hit: null,
      is_deleted: false,
      created_at: new Date().toISOString(),
    }
  }

  abortActiveRun(): void {
    if (this.abortController) {
      this.abortController.abort()
      this.abortController = null
    }
    if (this.activeWebSocket) {
      try {
        this.activeWebSocket.close(1000, 'client_abort')
      } catch {
        // ignore close errors
      }
      this.activeWebSocket = null
    }
  }

  async open(): Promise<void> {
    // No persistent handshake needed for HTTP/SSE
  }

  async close(): Promise<void> {
    this.abortActiveRun()
    for (const sub of this.subscribers) {
      sub.close()
    }
    this.subscribers.clear()
  }

  async getState<StateType = unknown>(): Promise<{
    values: StateType
    next?: unknown
    tasks?: unknown
    metadata?: unknown
  }> {
    const pendingInterrupt = this.pendingInterruptByThread.get(this._threadId)
    return {
      values: {
        messages: this.getThreadHistory().map((m) => ({ ...m })),
      } as StateType,
      next: pendingInterrupt ? ['human_approval'] : [],
      tasks: pendingInterrupt
        ? [
            {
              id: `task-${this._threadId}`,
              interrupts: [pendingInterrupt],
            },
          ]
        : [],
    }
  }

  async getHistory<StateType = unknown>(): Promise<Array<{ values: StateType }>> {
    return []
  }

  openEventStream(params: SubscribeParams): EventStreamHandle {
    const sub = new StreamSubscriberQueue(params)
    this.subscribers.add(sub)
    for (const evt of this.getThreadEvents()) {
      sub.push(evt)
    }
    return {
      events: sub.iterable(),
      ready: Promise.resolve(),
      close: () => {
        sub.close()
        this.subscribers.delete(sub)
      },
    }
  }

  async *events(): AsyncIterable<Message> {
    const handle = this.openEventStream({
      channels: ['values', 'lifecycle', 'messages', 'tools'],
    })
    try {
      for await (const event of handle.events) {
        yield event
      }
    } finally {
      handle.close()
    }
  }

  async send(command: Command): Promise<CommandResponse | ErrorResponse | void> {
    if (command.method === 'input.respond') {
      return this.handleInputRespond(command)
    }
    if (command.method !== 'run.start') {
      return {
        type: 'success',
        id: command.id,
        result: {},
      }
    }

    const targetThreadId = this._threadId
    if (this.pendingInterruptByThread.has(targetThreadId)) {
      this.pendingResumeByThread.delete(targetThreadId)
      return { type: 'error', id: command.id, error: 'invalid_argument', message: '请先处理待审批的操作' }
    }
    this.abortActiveRun()
    const threadHistory = this.getThreadHistory(targetThreadId)
    const runId = crypto.randomUUID()
    const resumeSpec = this.pendingResumeByThread.get(targetThreadId)
    this.pendingResumeByThread.delete(targetThreadId)
    const inputMessages = extractSubmittedMessages(command.params.input)
    const isResume = Boolean(resumeSpec && inputMessages.length === 0)
    const question = isResume ? resumeSpec!.question : extractQuestionText(inputMessages)
    if (!question || question.includes('\0')) {
      return {
        type: 'error',
        id: command.id,
        error: 'invalid_argument',
        message: '问题不能为空或包含空字符',
      }
    }

    const submittedHumanIds: string[] = []
    if (!isResume) {
      this.lastEventIdByThread.delete(targetThreadId)
      for (const msg of inputMessages) {
        if (typeof msg.content === 'string') {
          msg.content = msg.content.trim()
        }
        if (!threadHistory.some((existing) => existing.id === msg.id)) {
          const meta = this.createDefaultMeta(msg.id, 0, targetThreadId)
          msg.additional_kwargs = {
            ...(msg.additional_kwargs ?? {}),
            conversation_message: meta,
          }
          threadHistory.push(msg)
          submittedHumanIds.push(msg.id)
          this.callbacks.onMessageMeta?.(msg.id, meta)
        }
      }
    }

    const channel: ChatTransportChannel =
      !isResume && this.callbacks.getChannel?.() === 'ws' ? 'ws' : 'sse'
    const initialLastEventId = isResume ? (resumeSpec?.lastEventId ?? null) : null
    const { basePath, existingQuery } = this.buildStreamBasePath(targetThreadId)
    const queryPrefix = existingQuery ? `${existingQuery}&` : ''
    const requestUrl =
      channel === 'ws'
        ? '/ws/chat'
        : initialLastEventId
          ? `${basePath}${existingQuery ? `?${existingQuery}` : ''}`
          : `${basePath}?${queryPrefix}question=${encodeURIComponent(question)}`

    const controller = new AbortController()
    this.abortController = controller

    const startedAt = Date.now()
    const authToken = this.callbacks.getAuthToken?.()?.trim() || null
    const authHeader = authToken ? `Bearer ${authToken}` : null
    const summary: StreamRunSummary = {
      runId,
      threadId: targetThreadId,
      question,
      requestUrl,
      authHeader,
      channel,
      mode: 'queued_chat',
      isReconnect: Boolean(initialLastEventId),
      queued: false,
      status: 'streaming',
      startedAt,
      endedAt: null,
      eventCount: 0,
      textChunkCount: 0,
      imageCount: 0,
      toolCallCount: 0,
      keepaliveCount: 0,
      lastKeepaliveAt: null,
      lastEventId: initialLastEventId,
      reconnectAttempt: 0,
      needsHistorySync: Boolean(resumeSpec?.syncHistoryOnComplete),
      httpStatus: null,
      errorMessage: null,
    }
    if (channel === 'sse') {
      this.callbacks.onRunUpdate?.({ ...summary })
    }

    // Emit LangChain protocol lifecycle start events
    this.emitProtocolEvent({
      method: 'lifecycle',
      params: {
        namespace: [],
        timestamp: Date.now(),
        data: { event: 'started', graph_name: channel === 'ws' ? 'chat_ws' : 'chat_sse' },
      },
    }, targetThreadId)
    this.emitProtocolEvent({
      method: 'lifecycle',
      params: {
        namespace: [],
        timestamp: Date.now(),
        data: { event: 'running', graph_name: channel === 'ws' ? 'chat_ws' : 'chat_sse' },
      },
    }, targetThreadId)

    if (channel === 'ws') {
      void this.consumeWebSocketStream(
        runId,
        targetThreadId,
        question,
        startedAt,
        summary,
        controller.signal,
        submittedHumanIds,
      )
    } else {
      // Fire and stream SSE in background so run.start resolves immediately with run_id
      void this.consumeSseStream(
        requestUrl,
        runId,
        targetThreadId,
        startedAt,
        summary,
        controller.signal,
        authHeader,
        undefined,
        { submittedHumanIds, initialLastEventId, basePath, existingQuery },
      )
    }

    return {
      type: 'success',
      id: command.id,
      result: { run_id: runId },
    }
  }

  private async handleInputRespond(command: Command): Promise<CommandResponse | ErrorResponse> {
    const targetThreadId = this._threadId
    const pending = this.pendingInterruptByThread.get(targetThreadId)
    const decisions = extractDecisionFromRespond(command.params)
    if (!pending || (decisions !== 'approve' && decisions !== 'reject')) {
      return { type: 'error', id: command.id, error: 'invalid_argument', message: '缺少待审批操作或有效决定' }
    }
    this.abortActiveRun()
    const runId = crypto.randomUUID()
    const { basePath, existingQuery } = this.buildStreamBasePath(targetThreadId)
    const requestUrl = `${basePath}/resume${existingQuery ? `?${existingQuery}` : ''}`

    const controller = new AbortController()
    this.abortController = controller
    const startedAt = Date.now()
    const authToken = this.callbacks.getAuthToken?.()?.trim() || null
    const authHeader = authToken ? `Bearer ${authToken}` : null
    const summary: StreamRunSummary = {
      runId,
      threadId: targetThreadId,
      question: `resume: ${decisions}`,
      requestUrl,
      authHeader,
      channel: 'sse',
      mode: 'approval_resume',
      isReconnect: false,
      queued: false,
      status: 'streaming',
      startedAt,
      endedAt: null,
      eventCount: 0,
      textChunkCount: 0,
      imageCount: 0,
      toolCallCount: 0,
      keepaliveCount: 0,
      lastKeepaliveAt: null,
      lastEventId: null,
      reconnectAttempt: 0,
      needsHistorySync: false,
      httpStatus: null,
      errorMessage: null,
    }
    this.callbacks.onRunUpdate?.({ ...summary })

    this.emitProtocolEvent({
      method: 'lifecycle',
      params: {
        namespace: [],
        timestamp: Date.now(),
        data: { event: 'started', graph_name: 'chat_sse' },
      },
    }, targetThreadId)
    this.emitProtocolEvent({
      method: 'lifecycle',
      params: {
        namespace: [],
        timestamp: Date.now(),
        data: { event: 'running', graph_name: 'chat_sse' },
      },
    }, targetThreadId)

    void this.consumeSseStream(requestUrl, runId, targetThreadId, startedAt, summary, controller.signal, authHeader, {
      interrupt_id: pending.id,
      decision: decisions,
    })

    return {
      type: 'success',
      id: command.id,
      result: { run_id: runId },
    }
  }

  private createTurnProcessor(
    runId: string,
    targetThreadId: string,
    summary: StreamRunSummary,
    submittedHumanIds?: string[],
  ) {
    const threadHistory = this.getThreadHistory(targetThreadId)
    let activeTurn: ActiveAiTurn | null = null
    let receivedDone = false
    let interruptPayload: { id: string; value: unknown } | null = null

    const rollbackSubmittedMessages = () => {
      if (!submittedHumanIds || submittedHumanIds.length === 0) return
      const rollbackSet = new Set(submittedHumanIds)
      for (let i = threadHistory.length - 1; i >= 0; i -= 1) {
        if (rollbackSet.has(threadHistory[i].id)) {
          threadHistory.splice(i, 1)
        }
      }
      this.emitProtocolEvent({
        method: 'values',
        params: {
          namespace: [],
          timestamp: Date.now(),
          data: {
            messages: threadHistory.map((m) => ({ ...m })),
          },
        },
      }, targetThreadId)
    }

    const ensureAiTurn = (): ActiveAiTurn => {
      if (activeTurn) return activeTurn
      const messageId = `ai-${runId}-${crypto.randomUUID().slice(0, 8)}`
      const meta = this.createDefaultMeta(messageId, 1, targetThreadId)
      activeTurn = {
        messageId,
        blockIndex: -1,
        textOpen: false,
        textBuffer: '',
        blocks: [],
        toolCalls: [],
        meta,
      }
      this.callbacks.onMessageMeta?.(messageId, meta)
      this.emitProtocolEvent({
        method: 'messages',
        params: {
          namespace: [],
          timestamp: Date.now(),
          node: 'agent',
          data: {
            event: 'message-start',
            role: 'ai',
            id: messageId,
            metadata: { run_id: runId, thread_id: targetThreadId },
          },
        },
      }, targetThreadId)
      return activeTurn
    }

    const closeTextBlockIfOpen = (turn: ActiveAiTurn) => {
      if (!turn.textOpen) return
      const finalBlock: ContentBlock = { type: 'text', text: turn.textBuffer }
      turn.blocks.push(finalBlock)
      this.emitProtocolEvent({
        method: 'messages',
        params: {
          namespace: [],
          timestamp: Date.now(),
          node: 'agent',
          data: {
            event: 'content-block-finish',
            index: turn.blockIndex,
            content: finalBlock,
          },
        },
      }, targetThreadId)
      turn.textOpen = false
      turn.textBuffer = ''
    }

    const applyMetaPatch = (patch: IncomingMessageMetaPatch) => {
      if (typeof patch.human_session_seq === 'number') {
        for (let i = threadHistory.length - 1; i >= 0; i -= 1) {
          const histMsg = threadHistory[i]
          if (histMsg.type !== 'human') continue
          const prevMeta = histMsg.additional_kwargs?.conversation_message as
            | ConversationMessageMeta
            | undefined
          if (prevMeta) {
            const updatedHumanMeta: ConversationMessageMeta = {
              ...prevMeta,
              session_seq: patch.human_session_seq,
            }
            histMsg.additional_kwargs = {
              ...(histMsg.additional_kwargs ?? {}),
              conversation_message: updatedHumanMeta,
            }
            this.callbacks.onMessageMeta?.(histMsg.id, updatedHumanMeta)
          }
          break
        }
      }

      const targetTurn = activeTurn
      if (targetTurn) {
        const merged = mergeConversationMeta(targetTurn.meta, patch)
        targetTurn.meta = merged
        this.callbacks.onMessageMeta?.(targetTurn.messageId, merged)
        return
      }

      for (let i = threadHistory.length - 1; i >= 0; i -= 1) {
        const histMsg = threadHistory[i]
        if (histMsg.type !== 'ai') continue
        const prevMeta =
          (histMsg.additional_kwargs?.conversation_message as ConversationMessageMeta | undefined) ??
          this.createDefaultMeta(histMsg.id, 1, targetThreadId)
        const merged = mergeConversationMeta(prevMeta, patch)
        histMsg.additional_kwargs = {
          ...(histMsg.additional_kwargs ?? {}),
          conversation_message: merged,
        }
        if (merged.usage) {
          histMsg.usage_metadata = merged.usage
        }
        this.callbacks.onMessageMeta?.(histMsg.id, merged)
        break
      }
    }

    const finishAiTurn = () => {
      if (!activeTurn) return
      const turn = activeTurn
      closeTextBlockIfOpen(turn)
      this.emitProtocolEvent({
        method: 'messages',
        params: {
          namespace: [],
          timestamp: Date.now(),
          node: 'agent',
          data: {
            event: 'message-finish',
            ...(turn.meta.usage ? { usage: turn.meta.usage } : {}),
          },
        },
      }, targetThreadId)
      this.callbacks.onMessageMeta?.(turn.messageId, turn.meta)
      threadHistory.push({
        id: turn.messageId,
        type: 'ai',
        content: turn.blocks.length > 0 ? turn.blocks : [{ type: 'text', text: '' }],
        ...(turn.toolCalls.length > 0 ? { tool_calls: turn.toolCalls } : {}),
        ...(turn.meta.usage ? { usage_metadata: turn.meta.usage } : {}),
        additional_kwargs: {
          conversation_message: turn.meta,
        },
      })
      activeTurn = null
    }

    const handleEvent = (knownType: FastApiSseEventType, parsedData: unknown) => {
      if (knownType === 'text_delta') {
        const delta =
          typeof parsedData === 'object' &&
          parsedData !== null &&
          'delta' in parsedData &&
          typeof (parsedData as { delta?: unknown }).delta === 'string'
            ? (parsedData as { delta: string }).delta
            : ''
        if (delta) {
          summary.textChunkCount += 1
          const turn = ensureAiTurn()
          if (!turn.textOpen) {
            turn.blockIndex += 1
            turn.textOpen = true
            turn.textBuffer = ''
            this.emitProtocolEvent({
              method: 'messages',
              params: {
                namespace: [],
                timestamp: Date.now(),
                node: 'agent',
                data: {
                  event: 'content-block-start',
                  index: turn.blockIndex,
                  content: { type: 'text', text: '' },
                },
              },
            }, targetThreadId)
          }
          turn.textBuffer += delta
          this.emitProtocolEvent({
            method: 'messages',
            params: {
              namespace: [],
              timestamp: Date.now(),
              node: 'agent',
              data: {
                event: 'content-block-delta',
                index: turn.blockIndex,
                delta: { type: 'text-delta', text: delta },
              },
            },
          }, targetThreadId)
        }
      } else if (knownType === 'content_block') {
        const imageBlock = normalizeImageContentBlock(parsedData)
        if (imageBlock) {
          summary.imageCount += 1
          const turn = ensureAiTurn()
          closeTextBlockIfOpen(turn)
          turn.blockIndex += 1
          turn.blocks.push(imageBlock)

          this.emitProtocolEvent({
            method: 'messages',
            params: {
              namespace: [],
              timestamp: Date.now(),
              node: 'agent',
              data: {
                event: 'content-block-start',
                index: turn.blockIndex,
                content: imageBlock,
              },
            },
          }, targetThreadId)
          this.emitProtocolEvent({
            method: 'messages',
            params: {
              namespace: [],
              timestamp: Date.now(),
              node: 'agent',
              data: {
                event: 'content-block-finish',
                index: turn.blockIndex,
                content: imageBlock,
              },
            },
          }, targetThreadId)
        }
      } else if (knownType === 'tool_start') {
        const payload = (parsedData ?? {}) as { id?: string; name?: string }
        const toolCallId = payload.id || `tool-${crypto.randomUUID().slice(0, 8)}`
        const toolName = payload.name || 'unknown_tool'
        summary.toolCallCount += 1

        const turn = ensureAiTurn()
        closeTextBlockIfOpen(turn)
        turn.blockIndex += 1
        const toolBlock: ContentBlock = {
          type: 'tool_call',
          id: toolCallId,
          name: toolName,
          args: {},
        }
        turn.blocks.push(toolBlock)
        turn.toolCalls.push({
          id: toolCallId,
          name: toolName,
          args: {},
          type: 'tool_call',
        })

        this.emitProtocolEvent({
          method: 'messages',
          params: {
            namespace: [],
            timestamp: Date.now(),
            node: 'agent',
            data: {
              event: 'content-block-start',
              index: turn.blockIndex,
              content: toolBlock,
            },
          },
        }, targetThreadId)
        this.emitProtocolEvent({
          method: 'messages',
          params: {
            namespace: [],
            timestamp: Date.now(),
            node: 'agent',
            data: {
              event: 'content-block-finish',
              index: turn.blockIndex,
              content: toolBlock,
            },
          },
        }, targetThreadId)
        this.emitProtocolEvent({
          method: 'tools',
          params: {
            namespace: [],
            timestamp: Date.now(),
            node: 'tools',
            data: {
              event: 'tool-started',
              tool_call_id: toolCallId,
              tool_name: toolName,
              input: { question: summary.question },
            },
          },
        }, targetThreadId)
      } else if (knownType === 'tool_end') {
        const payload = (parsedData ?? {}) as {
          id?: string
          name?: string
          duration_ms?: number
          status?: 'completed' | 'error'
        }
        const toolCallId = payload.id || ''
        const toolName = payload.name || 'unknown_tool'
        const durationMs = payload.duration_ms ?? 0
        const failed = payload.status === 'error'

        this.emitProtocolEvent({
          method: 'tools',
          params: {
            namespace: [],
            timestamp: Date.now(),
            node: 'tools',
            data: failed
              ? {
                  event: 'tool-error',
                  tool_call_id: toolCallId,
                  message: '工具执行失败',
                }
              : {
                  event: 'tool-finished',
                  tool_call_id: toolCallId,
                  output: {
                    tool: toolName,
                    duration_ms: durationMs,
                    status: 'completed',
                  },
                },
          },
        }, targetThreadId)

        finishAiTurn()
        threadHistory.push({
          id: `tool-msg-${toolCallId || crypto.randomUUID().slice(0, 8)}`,
          type: 'tool',
          name: toolName,
          tool_call_id: toolCallId,
          status: failed ? 'error' : 'success',
          content: JSON.stringify({ duration_ms: durationMs, status: failed ? 'error' : 'completed' }),
        })
      } else if (knownType === 'message_meta' || knownType === 'usage') {
        if (parsedData && typeof parsedData === 'object') {
          const rawObj = parsedData as Record<string, unknown>
          const patch: IncomingMessageMetaPatch =
            knownType === 'usage' && !('usage' in rawObj)
              ? { usage: rawObj as MessageUsage }
              : (rawObj as IncomingMessageMetaPatch)
          applyMetaPatch(patch)
        }
      } else if (knownType === 'interrupted' || knownType === 'interrupt') {
        finishAiTurn()
        const item = (parsedData as { items?: Array<{ id?: unknown; value?: unknown }> } | null)?.items?.[0]
        if (typeof item?.id !== 'string') throw new NonRetryableSseError('审批事件缺少有效 ID')
        const interruptId = item.id
        interruptPayload = {
          id: interruptId,
          value: item.value,
        }
        this.pendingInterruptByThread.set(targetThreadId, interruptPayload)
        this.emitProtocolEvent({
          method: 'input.requested',
          params: {
            namespace: [],
            timestamp: Date.now(),
            data: {
              interrupt_id: interruptId,
              payload: item.value,
            },
          },
        }, targetThreadId)
      } else if (knownType === 'done') {
        receivedDone = true
        if (parsedData && typeof parsedData === 'object') {
          applyMetaPatch(parsedData as IncomingMessageMetaPatch)
        }
        finishAiTurn()
      }
    }

    const finalizeSuccess = (graphName: string, clearInterrupt: boolean, notifySummary: boolean) => {
      this.emitProtocolEvent({
        method: 'values',
        params: {
          namespace: [],
          timestamp: Date.now(),
          data: {
            messages: threadHistory.map((m) => ({ ...m })),
          },
        },
      }, targetThreadId)

      if (interruptPayload) {
        this.emitProtocolEvent({
          method: 'lifecycle',
          params: {
            namespace: [],
            timestamp: Date.now(),
            data: { event: 'interrupted', graph_name: graphName },
          },
        }, targetThreadId)
        summary.status = 'interrupted'
        summary.endedAt = Date.now()
        if (notifySummary) this.callbacks.onRunUpdate?.({ ...summary })
        return
      }

      this.emitProtocolEvent({
        method: 'lifecycle',
        params: {
          namespace: [],
          timestamp: Date.now(),
          data: { event: 'completed', graph_name: graphName },
        },
      }, targetThreadId)

      summary.status = 'completed'
      if (clearInterrupt) this.pendingInterruptByThread.delete(targetThreadId)
      summary.endedAt = Date.now()
      if (notifySummary) this.callbacks.onRunUpdate?.({ ...summary })
    }

    const finalizeAbort = (graphName: string, notifySummary: boolean) => {
      finishAiTurn()
      this.emitProtocolEvent({
        method: 'values',
        params: {
          namespace: [],
          timestamp: Date.now(),
          data: {
            messages: threadHistory.map((m) => ({ ...m })),
          },
        },
      }, targetThreadId)
      this.emitProtocolEvent({
        method: 'lifecycle',
        params: {
          namespace: [],
          timestamp: Date.now(),
          data: { event: 'completed', graph_name: graphName },
        },
      }, targetThreadId)
      summary.status = 'aborted'
      summary.endedAt = Date.now()
      if (notifySummary) this.callbacks.onRunUpdate?.({ ...summary })
    }

    const emitFailed = (graphName: string, errorMessage: string) => {
      finishAiTurn()
      this.emitProtocolEvent({
        method: 'lifecycle',
        params: {
          namespace: [],
          timestamp: Date.now(),
          data: {
            event: 'failed',
            graph_name: graphName,
            error: errorMessage,
          },
        },
      }, targetThreadId)
    }

    return {
      rollbackSubmittedMessages,
      finishAiTurn,
      handleEvent,
      finalizeSuccess,
      finalizeAbort,
      emitFailed,
      isReceivedDone: () => receivedDone,
      hasInterrupt: () => Boolean(interruptPayload),
    }
  }

  private async consumeWebSocketStream(
    runId: string,
    targetThreadId: string,
    question: string,
    startedAt: number,
    summary: StreamRunSummary,
    signal: AbortSignal,
    submittedHumanIds: string[],
  ): Promise<void> {
    const turn = this.createTurnProcessor(runId, targetThreadId, summary, submittedHumanIds)
    const wsProtocol =
      typeof window !== 'undefined' && window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const wsHost = typeof window !== 'undefined' && window.location.host ? window.location.host : '127.0.0.1:8000'
    const wsUrl = `${wsProtocol}//${wsHost}/ws/chat`

    const wsSummary: WsMonitorSummary = {
      threadId: targetThreadId,
      status: 'connecting',
      sentCount: 0,
      receivedCount: 0,
      startedAt,
      endedAt: null,
      closeCode: null,
      closeReason: null,
      errorMessage: null,
    }
    const pushWsLog = (direction: RawWsLogItem['direction'], event: string, data: unknown) => {
      this.callbacks.onWsEvent?.({
        id: `ws-${++this.wsSeqCounter}`,
        seq: this.wsSeqCounter,
        threadId: targetThreadId,
        direction,
        event,
        data,
        timestamp: Date.now(),
        elapsedMs: Date.now() - startedAt,
      })
    }
    const emitWsSummary = () => {
      this.callbacks.onWsUpdate?.({ ...wsSummary })
    }

    emitWsSummary()
    pushWsLog('state', 'connecting', { url: wsUrl })

    let ws: WebSocket
    try {
      ws = new WebSocket(wsUrl)
    } catch (err) {
      const message = err instanceof Error ? err.message : '无法建立 WebSocket 连接'
      turn.rollbackSubmittedMessages()
      wsSummary.status = 'error'
      wsSummary.errorMessage = message
      wsSummary.endedAt = Date.now()
      emitWsSummary()
      pushWsLog('state', 'error', { message })
      turn.emitFailed('chat_ws', message)
      if (this.abortController?.signal === signal) {
        this.abortController = null
      }
      return
    }

    this.activeWebSocket = ws
    let receivedAnyServerFrame = false
    let settled = false

    const onAbort = () => {
      try {
        ws.close(1000, 'client_abort')
      } catch {
        // ignore close errors
      }
    }
    signal.addEventListener('abort', onAbort, { once: true })

    await new Promise<void>((resolve) => {
      const finishResolve = () => {
        signal.removeEventListener('abort', onAbort)
        if (this.activeWebSocket === ws) {
          this.activeWebSocket = null
        }
        if (this.abortController?.signal === signal) {
          this.abortController = null
        }
        resolve()
      }

      ws.onopen = () => {
        wsSummary.status = 'open'
        emitWsSummary()
        pushWsLog('state', 'open', { session_id: targetThreadId })

        const outgoing = { session_id: targetThreadId, question }
        ws.send(JSON.stringify(outgoing))
        wsSummary.sentCount += 1
        emitWsSummary()
        pushWsLog('send', 'chat_request', outgoing)
      }

      ws.onmessage = (ev) => {
        let parsed: { type?: unknown; data?: unknown } | null = null
        try {
          parsed = JSON.parse(String(ev.data)) as { type?: unknown; data?: unknown }
        } catch {
          pushWsLog('recv', 'raw', String(ev.data))
          return
        }
        const rawType = typeof parsed?.type === 'string' ? parsed.type : 'unknown'
        const knownType = toKnownSseEventType(rawType)
        const payload = parsed?.data ?? {}

        receivedAnyServerFrame = true
        wsSummary.receivedCount += 1
        emitWsSummary()
        pushWsLog('recv', rawType, payload)

        if (knownType === 'error') {
          const msg = (payload as { message?: unknown } | null)?.message
          const errText = typeof msg === 'string' && msg.trim() ? msg : 'WebSocket 请求失败'
          settled = true
          if (wsSummary.receivedCount <= 1) {
            turn.rollbackSubmittedMessages()
          }
          wsSummary.status = 'error'
          wsSummary.errorMessage = errText
          wsSummary.endedAt = Date.now()
          emitWsSummary()
          turn.emitFailed('chat_ws', errText)
          try {
            ws.close(1000, 'error_received')
          } catch {
            // ignore
          }
          finishResolve()
          return
        }

        try {
          turn.handleEvent(knownType, payload)
        } catch (err) {
          const errText = err instanceof Error ? err.message : String(err)
          settled = true
          wsSummary.status = 'error'
          wsSummary.errorMessage = errText
          wsSummary.endedAt = Date.now()
          emitWsSummary()
          pushWsLog('state', 'error', { message: errText })
          turn.emitFailed('chat_ws', errText)
          try {
            ws.close(1000, 'client_error')
          } catch {
            // ignore
          }
          finishResolve()
          return
        }

        if (turn.isReceivedDone() || turn.hasInterrupt()) {
          settled = true
          turn.finalizeSuccess('chat_ws', false, false)
          wsSummary.status = 'closed'
          wsSummary.endedAt = Date.now()
          emitWsSummary()
          try {
            ws.close(1000, 'completed')
          } catch {
            // ignore
          }
          finishResolve()
        }
      }

      ws.onerror = () => {
        pushWsLog('state', 'error', { message: 'WebSocket 传输发生异常' })
      }

      ws.onclose = (closeEv) => {
        wsSummary.closeCode = closeEv.code
        wsSummary.closeReason = closeEv.reason || null
        wsSummary.endedAt = Date.now()
        pushWsLog('state', 'close', {
          code: closeEv.code,
          reason: closeEv.reason,
          wasClean: closeEv.wasClean,
        })

        if (settled) {
          emitWsSummary()
          finishResolve()
          return
        }

        if (signal.aborted) {
          wsSummary.status = 'closed'
          emitWsSummary()
          turn.finalizeAbort('chat_ws', false)
          finishResolve()
          return
        }

        if (!receivedAnyServerFrame) {
          turn.rollbackSubmittedMessages()
        }
        const errText =
          closeEv.code === 4401
            ? '浏览器 WebSocket 握手无法携带 Authorization 请求头（后端返回 4401），已记录在监控面板，请切换至 SSE 通道使用'
            : closeEv.reason || `WebSocket 连接已关闭 (code=${closeEv.code})`
        wsSummary.status = 'error'
        wsSummary.errorMessage = errText
        emitWsSummary()
        turn.emitFailed('chat_ws', errText)
        finishResolve()
      }
    })
  }

  private async consumeSseStream(
    requestUrl: string,
    runId: string,
    targetThreadId: string,
    startedAt: number,
    summary: StreamRunSummary,
    signal: AbortSignal,
    authHeader: string | null,
    approval?: { interrupt_id: string; decision: 'approve' | 'reject' },
    streamOptions?: {
      submittedHumanIds?: string[]
      initialLastEventId?: string | null
      basePath?: string
      existingQuery?: string
    },
  ): Promise<void> {
    const turn = this.createTurnProcessor(
      runId,
      targetThreadId,
      summary,
      streamOptions?.submittedHumanIds,
    )

    let currentLastEventId: string | null = streamOptions?.initialLastEventId ?? null
    let consecutiveRetries = 0
    const maxRetries = this.callbacks.maxReconnectAttempts ?? 5
    const baseDelayMs = this.callbacks.reconnectBaseDelayMs ?? 500
    let finishedByCursor = false
    const cursorUrl = streamOptions?.basePath
      ? `${streamOptions.basePath}${streamOptions.existingQuery ? `?${streamOptions.existingQuery}` : ''}`
      : requestUrl

    try {
      while (!turn.isReceivedDone() && !turn.hasInterrupt() && !finishedByCursor) {
        const usingCursor = !approval && Boolean(currentLastEventId)
        const attemptUrl = usingCursor ? cursorUrl : requestUrl
        if (attemptUrl !== summary.requestUrl) {
          summary.requestUrl = attemptUrl
        }

        let framesInAttempt = 0

        try {
          const headers: Record<string, string> = {
            Accept: 'text/event-stream',
          }
          if (approval) {
            headers['Content-Type'] = 'application/json'
          }
          if (authHeader) {
            headers.Authorization = authHeader
          }
          if (usingCursor && currentLastEventId) {
            headers['Last-Event-ID'] = currentLastEventId
          }

          const response = await fetch(attemptUrl, {
            method: approval ? 'POST' : 'GET',
            headers,
            body: approval ? JSON.stringify(approval) : undefined,
            signal,
          })

          if (response.status === 401) {
            summary.httpStatus = 401
            if (!summary.queued && !usingCursor) {
              turn.rollbackSubmittedMessages()
            }
            const detail = await readFastApiDetail(response, '登录已过期或 Token 无效')
            this.callbacks.onUnauthorized?.(detail)
            throw new NonRetryableSseError(detail)
          }
          if (usingCursor && (response.status === 410 || response.status === 404)) {
            const detail = await readFastApiDetail(response, '聊天任务已过期或不存在')
            if (response.status === 404 && detail.includes('会话不存在')) {
              summary.httpStatus = 404
              throw new NonRetryableSseError(detail)
            }
            finishedByCursor = true
            summary.needsHistorySync = true
            break
          }
          if (!response.ok) {
            summary.httpStatus = response.status
            if (!summary.queued && !usingCursor) {
              turn.rollbackSubmittedMessages()
            }
            const detail = await readFastApiDetail(response, `HTTP ${response.status} ${response.statusText}`)
            if (response.status >= 500 && usingCursor) {
              throw new Error(detail)
            }
            throw new NonRetryableSseError(detail)
          }
          if (!response.body) {
            throw new Error('SSE 响应体为空 (ReadableStream 不可用)')
          }
          if (!approval) {
            summary.queued = true
            summary.status = 'streaming'
            summary.httpStatus = null
            this.callbacks.onRunUpdate?.({ ...summary })
          }

          const processFrame = (rawFrame: string) => {
            const trimmed = rawFrame.trim()
            if (!trimmed) return

            let eventName = 'message'
            let frameId: string | null = null
            let hasEventField = false
            let hasComment = false
            const dataLines: string[] = []

            for (const line of rawFrame.split(/\r?\n/)) {
              if (!line) continue
              if (line.startsWith(':')) {
                hasComment = true
                continue
              }
              if (line.startsWith('id:')) {
                const val = line.slice(3).trim()
                if (val && !val.includes('\0')) {
                  frameId = val
                }
              } else if (line.startsWith('event:')) {
                hasEventField = true
                eventName = line.slice(6).trim()
              } else if (line.startsWith('data:')) {
                dataLines.push(line.slice(5).trimStart())
              }
            }

            if (frameId) {
              currentLastEventId = frameId
              summary.lastEventId = frameId
              this.lastEventIdByThread.set(targetThreadId, frameId)
            }

            if (!hasEventField && dataLines.length === 0) {
              if (hasComment) {
                framesInAttempt += 1
                consecutiveRetries = 0
                summary.keepaliveCount += 1
                summary.lastKeepaliveAt = Date.now()
                this.callbacks.onRunUpdate?.({ ...summary })
              }
              return
            }

            framesInAttempt += 1
            consecutiveRetries = 0

            const dataText = dataLines.join('\n')
            let parsedData: unknown = dataText
            if (dataText) {
              try {
                parsedData = JSON.parse(dataText)
              } catch {
                parsedData = dataText
              }
            } else {
              parsedData = {}
            }

            if (eventName === 'error') {
              const message = (parsedData as { message?: unknown } | null)?.message
              throw new NonRetryableSseError(typeof message === 'string' ? message : 'SSE 请求失败')
            }

            const knownType = toKnownSseEventType(eventName)

            summary.eventCount += 1
            this.callbacks.onRawEvent?.({
              id: `raw-${++this.rawSeqCounter}`,
              ...(frameId ? { eventId: frameId } : {}),
              seq: summary.eventCount,
              runId,
              threadId: targetThreadId,
              event: knownType,
              data: parsedData,
              rawText: rawFrame,
              timestamp: Date.now(),
              elapsedMs: Date.now() - startedAt,
            })

            turn.handleEvent(knownType, parsedData)
            this.callbacks.onRunUpdate?.({ ...summary })
          }

          for await (const frame of readSseFrames(response.body)) {
            processFrame(frame)
            if (turn.isReceivedDone() || turn.hasInterrupt()) break
          }

          if (turn.isReceivedDone() || turn.hasInterrupt()) {
            break
          }
          if (signal.aborted) {
            throw new DOMException('Aborted', 'AbortError')
          }
          if (usingCursor && framesInAttempt === 0) {
            finishedByCursor = true
            summary.needsHistorySync = true
            break
          }
          if (!approval && consecutiveRetries < maxRetries) {
            consecutiveRetries += 1
            summary.reconnectAttempt = (summary.reconnectAttempt ?? 0) + 1
            summary.isReconnect = Boolean(currentLastEventId)
            summary.status = 'reconnecting'
            this.callbacks.onRunUpdate?.({ ...summary })
            await waitWithAbort(Math.min(baseDelayMs * 2 ** (consecutiveRetries - 1), 5000), signal)
            continue
          }
          throw new NonRetryableSseError('SSE 连接在收到完成事件前已断开')
        } catch (attemptErr) {
          const isAbortErr =
            signal.aborted ||
            (attemptErr instanceof DOMException && attemptErr.name === 'AbortError') ||
            (attemptErr instanceof Error && attemptErr.name === 'AbortError')
          if (isAbortErr || attemptErr instanceof NonRetryableSseError) {
            throw attemptErr
          }
          const canRetry = !approval && (summary.queued || usingCursor) && consecutiveRetries < maxRetries
          if (!canRetry) {
            if (!summary.queued && !usingCursor) {
              turn.rollbackSubmittedMessages()
            }
            throw attemptErr
          }
          consecutiveRetries += 1
          summary.reconnectAttempt = (summary.reconnectAttempt ?? 0) + 1
          summary.isReconnect = Boolean(currentLastEventId)
          summary.status = 'reconnecting'
          this.callbacks.onRunUpdate?.({ ...summary })
          await waitWithAbort(Math.min(baseDelayMs * 2 ** (consecutiveRetries - 1), 5000), signal)
        }
      }

      if (finishedByCursor) {
        turn.finishAiTurn()
      }

      turn.finalizeSuccess('chat_sse', Boolean(approval), true)
    } catch (err) {
      const isAbort =
        signal.aborted ||
        (err instanceof DOMException && err.name === 'AbortError') ||
        (err instanceof Error && err.name === 'AbortError')

      if (isAbort) {
        turn.finalizeAbort('chat_sse', true)
        return
      }

      const errorMessage = err instanceof Error ? err.message : String(err)
      summary.errorMessage = errorMessage
      summary.eventCount += 1
      this.callbacks.onRawEvent?.({
        id: `raw-${++this.rawSeqCounter}`,
        seq: summary.eventCount,
        runId,
        threadId: targetThreadId,
        event: 'error',
        data: { message: errorMessage },
        rawText: `event: error\ndata: ${JSON.stringify({ message: errorMessage })}`,
        timestamp: Date.now(),
        elapsedMs: Date.now() - startedAt,
      })

      turn.emitFailed('chat_sse', errorMessage)

      summary.status = 'error'
      summary.endedAt = Date.now()
      this.callbacks.onRunUpdate?.({ ...summary })
    } finally {
      if (this.abortController?.signal === signal) {
        this.abortController = null
      }
    }
  }

  private emitProtocolEvent(
    payload: Omit<Event, 'type' | 'event_id' | 'seq'>,
    threadId = this._threadId,
  ): void {
    const seq = ++this.seqCounter
    const event: Event = {
      ...payload,
      type: 'event',
      event_id: `evt-${seq}`,
      seq,
    } as Event

    const buffer = this.getThreadEvents(threadId)
    buffer.push(event)
    if (buffer.length > 1000) {
      buffer.shift()
    }
    if (threadId === this._threadId) {
      for (const sub of this.subscribers) {
        sub.push(event)
      }
    }
  }
}

function extractSubmittedMessages(input: unknown): StoredMessage[] {
  if (!input || typeof input !== 'object') return []
  const raw = (input as { messages?: unknown }).messages
  const list = Array.isArray(raw) ? raw : raw ? [raw] : []
  const out: StoredMessage[] = []

  for (const item of list) {
    if (!item || typeof item !== 'object') continue
    const record = item as Record<string, unknown>
    const id = typeof record.id === 'string' && record.id ? record.id : `human-${crypto.randomUUID()}`
    const content =
      typeof record.content === 'string'
        ? record.content
        : Array.isArray(record.content)
          ? (record.content as ContentBlock[])
          : String(record.content ?? '')
    out.push({
      id,
      type: 'human',
      content,
    })
  }
  return out
}

function normalizeImageContentBlock(parsedData: unknown): ContentBlock | null {
  if (!parsedData || typeof parsedData !== 'object') return null
  const outer = parsedData as Record<string, unknown>
  const candidate =
    outer.block && typeof outer.block === 'object'
      ? (outer.block as Record<string, unknown>)
      : outer
  return normalizeImageBlockRecord(candidate)
}

function mergeConversationMeta(
  base: ConversationMessageMeta,
  patch: IncomingMessageMetaPatch,
): ConversationMessageMeta {
  const nextUsage = patch.usage !== undefined ? patch.usage : base.usage
  const nextSeq =
    typeof patch.session_seq === 'number' ? patch.session_seq : base.session_seq
  return {
    ...base,
    id:
      typeof patch.message_id === 'string' && patch.message_id
        ? patch.message_id
        : typeof patch.id === 'string' && patch.id
          ? patch.id
          : base.id,
    user_id: patch.user_id !== undefined ? patch.user_id : base.user_id,
    role: patch.role === 0 || patch.role === 1 ? patch.role : base.role,
    thread_id:
      typeof patch.thread_id === 'string' && patch.thread_id ? patch.thread_id : base.thread_id,
    session_seq: nextSeq,
    price: patch.price !== undefined ? patch.price : base.price,
    usage: nextUsage,
    cache_hit: patch.cache_hit !== undefined ? patch.cache_hit : base.cache_hit,
    is_deleted: typeof patch.is_deleted === 'boolean' ? patch.is_deleted : base.is_deleted,
    created_at:
      typeof patch.created_at === 'string' && patch.created_at
        ? patch.created_at
        : base.created_at,
  }
}

async function readFastApiDetail(response: Response, fallback: string): Promise<string> {
  try {
    const text = await response.text()
    if (!text) return fallback
    const parsed = JSON.parse(text) as { detail?: unknown }
    if (typeof parsed.detail === 'string' && parsed.detail.trim()) {
      return parsed.detail
    }
    return text
  } catch {
    return fallback
  }
}

function extractDecisionFromRespond(params: unknown): string {
  if (!params || typeof params !== 'object') return ''
  const record = params as Record<string, unknown>
  let rawResponse: unknown = record.response
  if (rawResponse === undefined && Array.isArray(record.responses) && record.responses.length > 0) {
    const first = record.responses[0] as Record<string, unknown> | undefined
    rawResponse = first?.response
  }
  if (typeof rawResponse === 'string') return rawResponse.trim()
  if (rawResponse && typeof rawResponse === 'object') {
    const respObj = rawResponse as Record<string, unknown>
    if (typeof respObj.decision === 'string') return respObj.decision
    if (typeof respObj.type === 'string') return respObj.type
    if (respObj.approved === true) return 'approve'
    if (respObj.approved === false) return 'reject'
    return JSON.stringify(rawResponse)
  }
  return ''
}

class NonRetryableSseError extends Error {}

function toKnownSseEventType(eventName: string): FastApiSseEventType {
  if (
    eventName === 'text_delta' ||
    eventName === 'content_block' ||
    eventName === 'tool_start' ||
    eventName === 'tool_end' ||
    eventName === 'message_meta' ||
    eventName === 'usage' ||
    eventName === 'interrupted' ||
    eventName === 'interrupt' ||
    eventName === 'done' ||
    eventName === 'error'
  ) {
    return eventName
  }
  return 'unknown'
}

function waitWithAbort(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) {
    return Promise.reject(new DOMException('Aborted', 'AbortError'))
  }
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      clearTimeout(timer)
      reject(new DOMException('Aborted', 'AbortError'))
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

function extractSingleMessageText(msg: StoredMessage): string {
  if (typeof msg.content === 'string') return msg.content.trim()
  if (Array.isArray(msg.content)) {
    return msg.content
      .map((b) => (b.type === 'text' && typeof b.text === 'string' ? b.text : ''))
      .join('')
      .trim()
  }
  return ''
}

function extractQuestionText(messages: StoredMessage[]): string {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const msg = messages[i]
    if (msg.type !== 'human') continue
    return extractSingleMessageText(msg)
  }
  return ''
}
