export type ToolApprovalStatus = 'pending' | 'approved' | 'rejected' | 'cancelled'

export type ToolApprovalChoice = 'approve' | 'reject'

export interface ToolApprovalRecord {
  type: 'tool_approval'
  id: string
  session_id: string
  run_id: string
  agent_name: string
  tool_name: string
  tool_args: Record<string, unknown>
  after_message_id: string | null
  status: ToolApprovalStatus
  choices: ToolApprovalChoice[]
  created_at: string
  resolved_at: string | null
}

export interface NotificationStreamHandlers {
  onReady?: () => void
  onReconnect?: () => void
  onApprovalChanged?: (sessionId: string, runId: string) => void
}
