export type ChatTransportChannel = 'sse' | 'ws'

export type WsConnectionStatus = 'idle' | 'connecting' | 'open' | 'closed' | 'error'

export type FastApiSseEventType =
  | 'text_delta'
  | 'content_block'
  | 'tool_start'
  | 'tool_end'
  | 'message_meta'
  | 'usage'
  | 'interrupted'
  | 'interrupt'
  | 'done'
  | 'error'
  | 'unknown'

export interface TextDeltaPayload {
  delta: string
}

export interface ToolStartPayload {
  id: string
  name: string
}

export interface ToolEndPayload {
  id: string
  name: string
  duration_ms: number
}

export interface ContentBlockPayload {
  block: Record<string, unknown>
}

export interface RawSseLogItem {
  id: string
  eventId?: string
  seq: number
  runId: string
  threadId: string
  event: FastApiSseEventType
  data: unknown
  rawText: string
  timestamp: number
  elapsedMs: number
}

export interface RawWsLogItem {
  id: string
  seq: number
  threadId: string
  direction: 'send' | 'recv' | 'state'
  event: string
  data: unknown
  timestamp: number
  elapsedMs: number
}

export interface WsMonitorSummary {
  threadId: string
  status: WsConnectionStatus
  sentCount: number
  receivedCount: number
  startedAt: number | null
  endedAt: number | null
  closeCode?: number | null
  closeReason?: string | null
  errorMessage?: string | null
}

export interface StreamRunSummary {
  runId: string
  threadId: string
  question: string
  requestUrl: string
  authHeader: string | null
  channel?: ChatTransportChannel
  mode: 'queued_chat' | 'approval_resume'
  isReconnect?: boolean
  queued?: boolean
  status: 'idle' | 'streaming' | 'reconnecting' | 'interrupted' | 'completed' | 'error' | 'aborted'
  startedAt: number | null
  endedAt: number | null
  eventCount: number
  textChunkCount: number
  imageCount: number
  toolCallCount: number
  keepaliveCount: number
  lastKeepaliveAt: number | null
  lastEventId?: string | null
  reconnectAttempt?: number
  needsHistorySync?: boolean
  httpStatus?: number | null
  errorMessage?: string | null
}
