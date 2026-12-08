export type FastApiSseEventType = 'text_delta' | 'tool_start' | 'tool_end' | 'done' | 'error' | 'unknown'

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
  status: 'idle' | 'streaming' | 'completed' | 'error' | 'aborted'
  startedAt: number | null
  endedAt: number | null
  eventCount: number
  textChunkCount: number
  toolCallCount: number
}
