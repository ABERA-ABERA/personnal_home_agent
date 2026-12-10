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
  seq: number
  runId: string
  threadId: string
  event: FastApiSseEventType
  data: unknown
  rawText: string
  timestamp: number
  elapsedMs: number
}

export interface StreamRunSummary {
  runId: string
  threadId: string
  question: string
  requestUrl: string
  authHeader: string | null
  status: 'idle' | 'streaming' | 'interrupted' | 'completed' | 'error' | 'aborted'
  startedAt: number | null
  endedAt: number | null
  eventCount: number
  textChunkCount: number
  imageCount: number
  toolCallCount: number
}
