import { parseFastApiError } from '../composables/useAuth'
import type { HttpApiError } from './conversations'
import type {
  ToolApprovalChoice,
  ToolApprovalRecord,
  ToolApprovalStatus,
} from '../types/approval'

function createApiError(message: string, status: number): HttpApiError {
  const error = new Error(message) as HttpApiError
  error.status = status
  return error
}

const VALID_STATUSES = new Set<ToolApprovalStatus>([
  'pending',
  'approved',
  'rejected',
  'cancelled',
])

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value))
}

export function normalizeToolApprovalRecord(raw: unknown): ToolApprovalRecord {
  if (!isPlainObject(raw)) {
    throw createApiError('审批记录格式无效', 500)
  }
  if (raw.type !== undefined && raw.type !== 'tool_approval') {
    throw createApiError('不支持的审批记录类型', 500)
  }
  const id = typeof raw.id === 'string' ? raw.id.trim() : ''
  const sessionId = typeof raw.session_id === 'string' ? raw.session_id.trim() : ''
  const runId = typeof raw.run_id === 'string' ? raw.run_id.trim() : ''
  const agentName = typeof raw.agent_name === 'string' ? raw.agent_name : ''
  const toolName = typeof raw.tool_name === 'string' ? raw.tool_name : ''
  const status = raw.status as ToolApprovalStatus

  if (!id || !sessionId || !runId || !toolName || !VALID_STATUSES.has(status)) {
    throw createApiError('审批记录字段缺失或无效', 500)
  }

  const rawChoices = Array.isArray(raw.choices) ? raw.choices : []
  const choices = rawChoices.filter(
    (choice): choice is ToolApprovalChoice => choice === 'approve' || choice === 'reject',
  )

  const afterMessageId =
    typeof raw.after_message_id === 'string' && raw.after_message_id.trim()
      ? raw.after_message_id.trim()
      : null

  return {
    type: 'tool_approval',
    id,
    session_id: sessionId,
    run_id: runId,
    agent_name: agentName,
    tool_name: toolName,
    tool_args: isPlainObject(raw.tool_args) ? raw.tool_args : {},
    after_message_id: afterMessageId,
    status,
    choices,
    created_at: typeof raw.created_at === 'string' ? raw.created_at : '',
    resolved_at: typeof raw.resolved_at === 'string' ? raw.resolved_at : null,
  }
}

export async function fetchPendingApprovals(token: string): Promise<ToolApprovalRecord[]> {
  const response = await fetch('/chat/approvals', {
    method: 'GET',
    headers: {
      Authorization: `Bearer ${token}`,
    },
  })
  if (!response.ok) {
    const detail = await parseFastApiError(response, '加载待审批列表失败')
    throw createApiError(detail, response.status)
  }
  const data = (await response.json()) as unknown
  if (!Array.isArray(data)) {
    throw createApiError('审批列表接口返回格式无效', 500)
  }
  return data.map(normalizeToolApprovalRecord)
}

export async function fetchSessionApprovals(
  sessionId: string,
  token: string,
): Promise<ToolApprovalRecord[]> {
  const response = await fetch(
    `/chat/approvals?session_id=${encodeURIComponent(sessionId)}&pending_only=false`,
    {
      method: 'GET',
      headers: {
        Authorization: `Bearer ${token}`,
      },
    },
  )
  if (!response.ok) {
    const detail = await parseFastApiError(response, '加载会话审批历史失败')
    throw createApiError(detail, response.status)
  }
  const data = (await response.json()) as unknown
  if (!Array.isArray(data)) {
    throw createApiError('会话审批接口返回格式无效', 500)
  }
  return data.map(normalizeToolApprovalRecord)
}

export async function fetchApprovalById(
  approvalId: string,
  token: string,
): Promise<ToolApprovalRecord> {
  const response = await fetch(`/chat/approvals/${encodeURIComponent(approvalId)}`, {
    method: 'GET',
    headers: {
      Authorization: `Bearer ${token}`,
    },
  })
  if (!response.ok) {
    const detail = await parseFastApiError(response, '查询审批详情失败')
    throw createApiError(detail, response.status)
  }
  const data = (await response.json()) as unknown
  return normalizeToolApprovalRecord(data)
}

export async function submitApprovalDecision(
  approvalId: string,
  decision: ToolApprovalChoice,
  token: string,
): Promise<ToolApprovalRecord> {
  const response = await fetch(
    `/chat/approvals/${encodeURIComponent(approvalId)}/decision`,
    {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ decision }),
    },
  )
  if (!response.ok) {
    const detail = await parseFastApiError(response, '提交审批决定失败')
    throw createApiError(detail, response.status)
  }
  const data = (await response.json()) as unknown
  return normalizeToolApprovalRecord(data)
}
