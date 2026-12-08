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
import type { FastApiSseEventType, RawSseLogItem, StreamRunSummary } from '../types/stream'

export interface FastApiSseTransportCallbacks {
  getEndpointUrl: () => string
  onRawEvent?: (item: RawSseLogItem) => void
  onRunUpdate?: (summary: StreamRunSummary) => void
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
    return this.filter.channels.includes(event.method as SubscribeParams['channels'][number])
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
  private abortController: AbortController | null = null
  private historyByThread = new Map<string, StoredMessage[]>()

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
  }

  abortActiveRun(): void {
    if (this.abortController) {
      this.abortController.abort()
      this.abortController = null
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
    return {
      values: {
        messages: this.getThreadHistory().map((m) => ({ ...m })),
      } as StateType,
      next: [],
      tasks: [],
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
    if (command.method !== 'run.start') {
      return {
        type: 'success',
        id: command.id,
        result: {},
      }
    }

    this.abortActiveRun()
    const targetThreadId = this._threadId
    const threadHistory = this.getThreadHistory(targetThreadId)
    const runId = crypto.randomUUID()
    const inputMessages = extractSubmittedMessages(command.params.input)
    for (const msg of inputMessages) {
      if (!threadHistory.some((existing) => existing.id === msg.id)) {
        threadHistory.push(msg)
      }
    }

    const question = extractQuestionText(inputMessages)
    if (!question) {
      return {
        type: 'error',
        id: command.id,
        error: 'invalid_argument',
        message: '请输入有效的问题内容',
      }
    }

    const rawEndpoint = this.callbacks.getEndpointUrl().trim() || '/chat/stream'
    const [basePathPart, existingQuery] = rawEndpoint.split('?')
    const normalizedBase = basePathPart.replace(/\/+$/, '')
    const encodedStreamId = encodeURIComponent(targetThreadId)
    const pathWithStreamId = normalizedBase.includes('{streamid}')
      ? normalizedBase.replace('{streamid}', encodedStreamId)
      : `${normalizedBase}/${encodedStreamId}`
    const queryPrefix = existingQuery ? `${existingQuery}&` : ''
    const requestUrl = `${pathWithStreamId}?${queryPrefix}question=${encodeURIComponent(question)}`

    const controller = new AbortController()
    this.abortController = controller

    const startedAt = Date.now()
    const summary: StreamRunSummary = {
      runId,
      threadId: targetThreadId,
      question,
      requestUrl,
      status: 'streaming',
      startedAt,
      endedAt: null,
      eventCount: 0,
      textChunkCount: 0,
      toolCallCount: 0,
    }
    this.callbacks.onRunUpdate?.({ ...summary })

    // Emit LangChain protocol lifecycle start events
    this.emitProtocolEvent({
      method: 'lifecycle',
      params: {
        namespace: [],
        timestamp: Date.now(),
        data: { event: 'started', graph_name: 'chat_sse' },
      },
    })
    this.emitProtocolEvent({
      method: 'lifecycle',
      params: {
        namespace: [],
        timestamp: Date.now(),
        data: { event: 'running', graph_name: 'chat_sse' },
      },
    })

    // Fire and stream SSE in background so run.start resolves immediately with run_id
    void this.consumeSseStream(requestUrl, runId, targetThreadId, startedAt, summary, controller.signal)

    return {
      type: 'success',
      id: command.id,
      result: { run_id: runId },
    }
  }

  private async consumeSseStream(
    requestUrl: string,
    runId: string,
    targetThreadId: string,
    startedAt: number,
    summary: StreamRunSummary,
    signal: AbortSignal,
  ): Promise<void> {
    const threadHistory = this.getThreadHistory(targetThreadId)
    let activeTurn: ActiveAiTurn | null = null
    let receivedDone = false

    const ensureAiTurn = (): ActiveAiTurn => {
      if (activeTurn) return activeTurn
      const messageId = `ai-${runId}-${crypto.randomUUID().slice(0, 8)}`
      activeTurn = {
        messageId,
        blockIndex: -1,
        textOpen: false,
        textBuffer: '',
        blocks: [],
        toolCalls: [],
      }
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
      })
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
      })
      turn.textOpen = false
      turn.textBuffer = ''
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
          data: { event: 'message-finish' },
        },
      })
      threadHistory.push({
        id: turn.messageId,
        type: 'ai',
        content: turn.blocks.length > 0 ? turn.blocks : [{ type: 'text', text: '' }],
        ...(turn.toolCalls.length > 0 ? { tool_calls: turn.toolCalls } : {}),
      })
      activeTurn = null
    }

    try {
      const response = await fetch(requestUrl, {
        method: 'GET',
        headers: { Accept: 'text/event-stream' },
        signal,
      })

      if (!response.ok) {
        throw new Error(`HTTP ${response.status} ${response.statusText}`)
      }
      if (!response.body) {
        throw new Error('SSE 响应体为空 (ReadableStream 不可用)')
      }

      const reader = response.body.getReader()
      const decoder = new TextDecoder('utf-8')
      let buffer = ''

      const processFrame = (rawFrame: string) => {
        const trimmed = rawFrame.trim()
        if (!trimmed) return

        let eventName = 'message'
        const dataLines: string[] = []

        for (const line of rawFrame.split(/\r?\n/)) {
          if (!line || line.startsWith(':')) continue
          if (line.startsWith('event:')) {
            eventName = line.slice(6).trim()
          } else if (line.startsWith('data:')) {
            dataLines.push(line.slice(5).trimStart())
          }
        }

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
          throw new Error(typeof message === 'string' ? message : 'SSE 请求失败')
        }

        const knownType: FastApiSseEventType =
          eventName === 'text_delta' ||
          eventName === 'tool_start' ||
          eventName === 'tool_end' ||
          eventName === 'done'
            ? eventName
            : 'unknown'

        summary.eventCount += 1
        this.callbacks.onRawEvent?.({
          id: `raw-${++this.rawSeqCounter}`,
          seq: summary.eventCount,
          runId,
          threadId: targetThreadId,
          event: knownType,
          data: parsedData,
          rawText: rawFrame,
          timestamp: Date.now(),
          elapsedMs: Date.now() - startedAt,
        })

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
              })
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
            })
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
          })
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
          })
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
          })
        } else if (knownType === 'tool_end') {
          const payload = (parsedData ?? {}) as {
            id?: string
            name?: string
            duration_ms?: number
          }
          const toolCallId = payload.id || ''
          const toolName = payload.name || 'unknown_tool'
          const durationMs = payload.duration_ms ?? 0

          this.emitProtocolEvent({
            method: 'tools',
            params: {
              namespace: [],
              timestamp: Date.now(),
              node: 'tools',
              data: {
                event: 'tool-finished',
                tool_call_id: toolCallId,
                output: {
                  tool: toolName,
                  duration_ms: durationMs,
                  status: 'completed',
                },
              },
            },
          })

          // Close pre-tool AI message so post-tool model response starts cleanly
          finishAiTurn()
          threadHistory.push({
            id: `tool-msg-${toolCallId || crypto.randomUUID().slice(0, 8)}`,
            type: 'tool',
            name: toolName,
            tool_call_id: toolCallId,
            content: JSON.stringify({ duration_ms: durationMs, status: 'completed' }),
          })
        } else if (knownType === 'done') {
          receivedDone = true
          finishAiTurn()
        }

        this.callbacks.onRunUpdate?.({ ...summary })
      }

      try {
        while (!receivedDone) {
          const { done, value } = await reader.read()
          if (done) break
          buffer += decoder.decode(value, { stream: true })
          const parts = buffer.split(/\r?\n\r?\n/)
          buffer = parts.pop() ?? ''
          for (const frame of parts) {
            processFrame(frame)
            if (receivedDone) break
          }
        }

        if (!receivedDone && buffer.trim()) {
          processFrame(buffer)
        }
      } finally {
        void reader.cancel().catch(() => {})
        reader.releaseLock()
      }

      if (!receivedDone) {
        throw new Error('SSE 连接在收到完成事件前已断开')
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
      this.emitProtocolEvent({
        method: 'lifecycle',
        params: {
          namespace: [],
          timestamp: Date.now(),
          data: { event: 'completed', graph_name: 'chat_sse' },
        },
      }, targetThreadId)

      summary.status = 'completed'
      summary.endedAt = Date.now()
      this.callbacks.onRunUpdate?.({ ...summary })
    } catch (err) {
      finishAiTurn()
      const isAbort =
        signal.aborted ||
        (err instanceof DOMException && err.name === 'AbortError') ||
        (err instanceof Error && err.name === 'AbortError')

      if (isAbort) {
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
            data: { event: 'completed', graph_name: 'chat_sse' },
          },
        }, targetThreadId)
        summary.status = 'aborted'
        summary.endedAt = Date.now()
        this.callbacks.onRunUpdate?.({ ...summary })
        return
      }

      const errorMessage = err instanceof Error ? err.message : String(err)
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

      this.emitProtocolEvent({
        method: 'lifecycle',
        params: {
          namespace: [],
          timestamp: Date.now(),
          data: {
            event: 'failed',
            graph_name: 'chat_sse',
            error: errorMessage,
          },
        },
      })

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

function extractQuestionText(messages: StoredMessage[]): string {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const msg = messages[i]
    if (msg.type !== 'human') continue
    if (typeof msg.content === 'string') return msg.content.trim()
    if (Array.isArray(msg.content)) {
      return msg.content
        .map((b) => (b.type === 'text' && typeof b.text === 'string' ? b.text : ''))
        .join('')
        .trim()
    }
  }
  return ''
}
