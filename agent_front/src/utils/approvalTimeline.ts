import type { ToolApprovalRecord } from '../types/approval'

export interface AnchoredApprovalPartition {
  byMessageIndex: Map<number, ToolApprovalRecord[]>
  trailing: ToolApprovalRecord[]
}

export function compareApprovals(a: ToolApprovalRecord, b: ToolApprovalRecord): number {
  const timeA = Date.parse(a.created_at)
  const timeB = Date.parse(b.created_at)
  if (!Number.isNaN(timeA) && !Number.isNaN(timeB) && timeA !== timeB) {
    return timeA - timeB
  }
  const strDiff = a.created_at.localeCompare(b.created_at)
  if (strDiff !== 0) return strDiff
  return a.id.localeCompare(b.id)
}

export function dedupeAndSortApprovals(
  records: readonly ToolApprovalRecord[],
): ToolApprovalRecord[] {
  const byId = new Map<string, ToolApprovalRecord>()
  for (const record of records) {
    byId.set(record.id, record)
  }
  return Array.from(byId.values()).sort(compareApprovals)
}

export function formatToolArgsPlainText(args: Record<string, unknown> | unknown): string {
  try {
    return JSON.stringify(args ?? {}, null, 2)
  } catch {
    return String(args)
  }
}

export function partitionAnchoredApprovals(
  messages: ReadonlyArray<{ id?: string; additional_kwargs?: Record<string, unknown> }>,
  approvals: readonly ToolApprovalRecord[],
  serverIdByLocalId?: Readonly<Record<string, string>>,
): AnchoredApprovalPartition {
  const indexByMessageId = new Map<string, number>()

  messages.forEach((msg, index) => {
    if (typeof msg.id === 'string' && msg.id) {
      indexByMessageId.set(msg.id, index)
      const mappedId = serverIdByLocalId?.[msg.id]
      if (typeof mappedId === 'string' && mappedId) {
        indexByMessageId.set(mappedId, index)
      }
    }
    const meta = msg.additional_kwargs?.conversation_message as { id?: unknown } | undefined
    if (meta && typeof meta.id === 'string' && meta.id) {
      indexByMessageId.set(meta.id, index)
    }
  })

  const byMessageIndex = new Map<number, ToolApprovalRecord[]>()
  const trailing: ToolApprovalRecord[] = []

  for (const approval of dedupeAndSortApprovals(approvals)) {
    const anchor = approval.after_message_id
    const targetIdx = anchor ? indexByMessageId.get(anchor) : undefined
    if (targetIdx !== undefined) {
      const bucket = byMessageIndex.get(targetIdx)
      if (bucket) {
        bucket.push(approval)
      } else {
        byMessageIndex.set(targetIdx, [approval])
      }
    } else {
      trailing.push(approval)
    }
  }

  return { byMessageIndex, trailing }
}
