import { computed, ref } from 'vue'
import type { ToolApprovalChoice, ToolApprovalRecord } from '../types/approval'
import { dedupeAndSortApprovals } from '../utils/approvalTimeline'

export interface ToolApprovalClient {
  listPendingApprovals(): Promise<ToolApprovalRecord[]>
  listSessionApprovals(sessionId: string): Promise<ToolApprovalRecord[]>
  getApproval(approvalId: string): Promise<ToolApprovalRecord>
  decideApproval(approvalId: string, decision: ToolApprovalChoice): Promise<ToolApprovalRecord>
}

function getHttpStatus(error: unknown): number | undefined {
  if (error && typeof error === 'object' && 'status' in error) {
    const status = (error as { status?: unknown }).status
    if (typeof status === 'number') return status
  }
  return undefined
}

export function useToolApprovals(client: ToolApprovalClient) {
  const pendingById = ref<Record<string, ToolApprovalRecord>>({})
  const sessionApprovalsById = ref<Record<string, Record<string, ToolApprovalRecord>>>({})
  const activeSessionId = ref<string | null>(null)
  const submittingById = ref<Record<string, boolean>>({})
  const errorById = ref<Record<string, string>>({})
  const noticeById = ref<Record<string, string>>({})

  let accountEpoch = 0
  let pendingSyncSeq = 0
  const sessionSyncSeq = new Map<string, number>()

  const pendingCountBySession = computed<ReadonlyMap<string, number>>(() => {
    const counts = new Map<string, number>()
    for (const record of Object.values(pendingById.value)) {
      if (record.status !== 'pending') continue
      counts.set(record.session_id, (counts.get(record.session_id) ?? 0) + 1)
    }
    return counts
  })

  const activeSessionApprovals = computed<ToolApprovalRecord[]>(() => {
    const sid = activeSessionId.value
    if (!sid) return []
    const combined: ToolApprovalRecord[] = []
    const sessionMap = sessionApprovalsById.value[sid]
    if (sessionMap) {
      combined.push(...Object.values(sessionMap))
    }
    for (const pending of Object.values(pendingById.value)) {
      if (pending.session_id === sid && !sessionMap?.[pending.id]) {
        combined.push(pending)
      }
    }
    return dedupeAndSortApprovals(combined)
  })

  const activePendingCount = computed(() =>
    activeSessionApprovals.value.filter((item) => item.status === 'pending').length,
  )

  function setActiveSession(sessionId: string | null): void {
    activeSessionId.value = sessionId
  }

  function removePending(approvalId: string): void {
    if (!(approvalId in pendingById.value)) return
    const next = { ...pendingById.value }
    delete next[approvalId]
    pendingById.value = next
  }

  function clearFeedback(approvalId: string): void {
    if (approvalId in errorById.value) {
      const next = { ...errorById.value }
      delete next[approvalId]
      errorById.value = next
    }
    if (approvalId in noticeById.value) {
      const next = { ...noticeById.value }
      delete next[approvalId]
      noticeById.value = next
    }
  }

  function setError(approvalId: string, message: string): void {
    errorById.value = {
      ...errorById.value,
      [approvalId]: message,
    }
  }

  function setNotice(approvalId: string, message: string): void {
    noticeById.value = {
      ...noticeById.value,
      [approvalId]: message,
    }
  }

  function applySingleApproval(record: ToolApprovalRecord): void {
    const prevSession = sessionApprovalsById.value[record.session_id] ?? {}
    sessionApprovalsById.value = {
      ...sessionApprovalsById.value,
      [record.session_id]: {
        ...prevSession,
        [record.id]: record,
      },
    }

    if (record.status === 'pending') {
      pendingById.value = {
        ...pendingById.value,
        [record.id]: record,
      }
    } else {
      removePending(record.id)
    }
  }

  async function syncPendingApprovals(): Promise<void> {
    const epoch = accountEpoch
    const seq = ++pendingSyncSeq
    try {
      const records = await client.listPendingApprovals()
      if (epoch !== accountEpoch || seq !== pendingSyncSeq) return

      const nextPending: Record<string, ToolApprovalRecord> = {}
      for (const record of dedupeAndSortApprovals(records)) {
        if (record.status === 'pending') {
          nextPending[record.id] = record
        }
      }
      pendingById.value = nextPending

      const sid = activeSessionId.value
      if (sid) {
        const existingSessionMap = sessionApprovalsById.value[sid] ?? {}
        const updatedSessionMap = { ...existingSessionMap }
        let changed = false
        for (const record of Object.values(nextPending)) {
          if (record.session_id === sid) {
            updatedSessionMap[record.id] = record
            changed = true
          }
        }
        if (changed) {
          sessionApprovalsById.value = {
            ...sessionApprovalsById.value,
            [sid]: updatedSessionMap,
          }
        }
      }
    } catch (error) {
      if (getHttpStatus(error) === 401) return
      // Keep existing state on transient errors; caller or reconnect will retry.
    }
  }

  async function syncSessionApprovals(sessionId: string): Promise<void> {
    const epoch = accountEpoch
    const seq = (sessionSyncSeq.get(sessionId) ?? 0) + 1
    sessionSyncSeq.set(sessionId, seq)

    try {
      const records = await client.listSessionApprovals(sessionId)
      if (
        epoch !== accountEpoch ||
        seq !== sessionSyncSeq.get(sessionId) ||
        activeSessionId.value !== sessionId
      ) {
        return
      }

      const nextSessionMap: Record<string, ToolApprovalRecord> = {}
      for (const record of dedupeAndSortApprovals(records)) {
        nextSessionMap[record.id] = record
      }
      sessionApprovalsById.value = {
        ...sessionApprovalsById.value,
        [sessionId]: nextSessionMap,
      }

      const nextPending: Record<string, ToolApprovalRecord> = {}
      for (const [id, item] of Object.entries(pendingById.value)) {
        if (item.session_id !== sessionId) {
          nextPending[id] = item
        }
      }
      for (const record of Object.values(nextSessionMap)) {
        if (record.status === 'pending') {
          nextPending[record.id] = record
        }
      }
      pendingById.value = nextPending
    } catch (error) {
      if (getHttpStatus(error) === 401) return
    }
  }

  async function refreshApproval(approvalId: string): Promise<ToolApprovalRecord | null> {
    const epoch = accountEpoch
    clearFeedback(approvalId)
    try {
      const record = await client.getApproval(approvalId)
      if (epoch !== accountEpoch) return null
      applySingleApproval(record)
      return record
    } catch (error) {
      if (epoch !== accountEpoch) return null
      const status = getHttpStatus(error)
      if (status === 401) return null
      if (status === 404) {
        removePending(approvalId)
        setError(approvalId, '审批记录不存在或会话已删除')
        return null
      }
      setError(
        approvalId,
        error instanceof Error ? error.message : '查询最新审批状态失败，请稍后重试',
      )
      return null
    }
  }

  async function handleNotificationReady(): Promise<void> {
    const sid = activeSessionId.value
    await Promise.all([
      syncPendingApprovals(),
      sid ? syncSessionApprovals(sid) : Promise.resolve(),
    ])
  }

  async function handleNotificationReconnect(): Promise<void> {
    const sid = activeSessionId.value
    await Promise.all([
      syncPendingApprovals(),
      sid ? syncSessionApprovals(sid) : Promise.resolve(),
    ])
  }

  async function handleApprovalChanged(sessionId: string, _runId?: string): Promise<void> {
    const shouldSyncActive = sessionId === activeSessionId.value
    await Promise.all([
      syncPendingApprovals(),
      shouldSyncActive ? syncSessionApprovals(sessionId) : Promise.resolve(),
    ])
  }

  async function submitDecision(
    approvalId: string,
    decision: ToolApprovalChoice,
  ): Promise<ToolApprovalRecord | null> {
    if (submittingById.value[approvalId]) return null

    const epoch = accountEpoch
    submittingById.value = {
      ...submittingById.value,
      [approvalId]: true,
    }
    clearFeedback(approvalId)

    try {
      const updated = await client.decideApproval(approvalId, decision)
      if (epoch !== accountEpoch) return null
      applySingleApproval(updated)
      return updated
    } catch (error) {
      if (epoch !== accountEpoch) return null
      const status = getHttpStatus(error)
      if (status === 401) return null

      if (status === 409 || status === undefined) {
        try {
          const latest = await client.getApproval(approvalId)
          if (epoch !== accountEpoch) return null
          applySingleApproval(latest)
          if (latest.status === 'pending') {
            setError(
              approvalId,
              status === 409
                ? '审批状态发生冲突，已重新查询最新状态（仍待审批），请确认是否重试。'
                : '网络中断，已重新查询最新状态（仍待审批），请决定是否重试。',
            )
          } else {
            setNotice(approvalId, '审批状态已同步为最新结果')
          }
          return latest
        } catch (refetchError) {
          if (epoch !== accountEpoch) return null
          const refetchStatus = getHttpStatus(refetchError)
          if (refetchStatus === 401) return null
          if (refetchStatus === 404) {
            removePending(approvalId)
            setError(approvalId, '审批记录不存在或会话已删除')
            return null
          }
          setError(
            approvalId,
            '网络中断，暂无法查询最新状态，请稍后重新查询后再决定是否重试。',
          )
          return null
        }
      }

      if (status === 404) {
        removePending(approvalId)
        setError(
          approvalId,
          error instanceof Error ? error.message : '审批记录不存在或会话已删除',
        )
        return null
      }

      setError(
        approvalId,
        error instanceof Error ? error.message : '提交审批失败，请重试',
      )
      return null
    } finally {
      if (epoch === accountEpoch) {
        const nextSubmitting = { ...submittingById.value }
        delete nextSubmitting[approvalId]
        submittingById.value = nextSubmitting
      }
    }
  }

  function clearSession(sessionId: string): void {
    const existingSession = sessionApprovalsById.value[sessionId]
    const removedIds = new Set<string>(existingSession ? Object.keys(existingSession) : [])

    if (sessionId in sessionApprovalsById.value) {
      const nextSessions = { ...sessionApprovalsById.value }
      delete nextSessions[sessionId]
      sessionApprovalsById.value = nextSessions
    }

    const nextPending: Record<string, ToolApprovalRecord> = {}
    for (const [id, item] of Object.entries(pendingById.value)) {
      if (item.session_id === sessionId) {
        removedIds.add(id)
      } else {
        nextPending[id] = item
      }
    }
    pendingById.value = nextPending

    if (removedIds.size > 0) {
      const nextSubmitting = { ...submittingById.value }
      const nextErrors = { ...errorById.value }
      const nextNotices = { ...noticeById.value }
      for (const id of removedIds) {
        delete nextSubmitting[id]
        delete nextErrors[id]
        delete nextNotices[id]
      }
      submittingById.value = nextSubmitting
      errorById.value = nextErrors
      noticeById.value = nextNotices
    }

    sessionSyncSeq.delete(sessionId)
    if (activeSessionId.value === sessionId) {
      activeSessionId.value = null
    }
  }

  function resetAll(): void {
    accountEpoch += 1
    pendingSyncSeq = 0
    sessionSyncSeq.clear()
    pendingById.value = {}
    sessionApprovalsById.value = {}
    activeSessionId.value = null
    submittingById.value = {}
    errorById.value = {}
    noticeById.value = {}
  }

  return {
    pendingById,
    sessionApprovalsById,
    activeSessionId,
    submittingById,
    errorById,
    noticeById,
    pendingCountBySession,
    activeSessionApprovals,
    activePendingCount,
    setActiveSession,
    applySingleApproval,
    syncPendingApprovals,
    syncSessionApprovals,
    refreshApproval,
    handleNotificationReady,
    handleNotificationReconnect,
    handleApprovalChanged,
    submitDecision,
    clearSession,
    resetAll,
  }
}
