<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { HumanMessage, type BaseMessage } from '@langchain/core/messages'
import { STREAM_CONTROLLER, provideStream, useMessages, useStream, useToolCalls } from '@langchain/vue'
import {
  Activity,
  AlertTriangle,
  ArrowUp,
  PanelLeft,
  Plus,
  Square,
} from 'lucide-vue-next'
import MessageItem from './MessageItem.vue'
import SseInspector from './SseInspector.vue'
import ConversationSidebar, { type ConversationItem } from './ConversationSidebar.vue'
import InterruptApprovalCard from './InterruptApprovalCard.vue'
import SubagentApprovalBar from './SubagentApprovalBar.vue'
import { FastApiSseTransport } from '../adapters/fastApiSseTransport'
import { useAuth } from '../composables/useAuth'
import { useToolApprovals } from '../composables/useToolApprovals'
import { partitionAnchoredApprovals } from '../utils/approvalTimeline'
import type { ConversationSessionRecord } from '../types/conversation'
import type {
  ChatTransportChannel,
  RawSseLogItem,
  RawWsLogItem,
  StreamRunSummary,
  WsMonitorSummary,
} from '../types/stream'

const { currentUser, token, validateSession, logout } = useAuth()

function createConversationItem(indexHint = 1): ConversationItem {
  return {
    id: crypto.randomUUID(),
    title: `新对话 ${indexHint}`,
    createdAt: Date.now(),
    isDraft: true,
    isPinned: false,
  }
}

const conversations = ref<ConversationItem[]>([])
// 首次进入页面时仿照微信/Claude 首页默认不选中任何历史会话，等待用户点击或发起新对话。
const threadId = ref<string | null>(null)
const busyConversationId = ref<string | null>(null)
const questionInput = ref('')
const isLoadingConversations = ref(true)
const conversationLoadError = ref<string | null>(null)
const sidebarOpen = ref(true)
const showInspector = ref(false)
const activeChannel = ref<ChatTransportChannel>('sse')
const rawEventsByThread = ref<Record<string, RawSseLogItem[]>>({})
const runSummaryByThread = ref<Record<string, StreamRunSummary>>({})
const wsEventsByThread = ref<Record<string, RawWsLogItem[]>>({})
const wsSummaryByThread = ref<Record<string, WsMonitorSummary>>({})
const chatScrollRef = ref<HTMLElement | null>(null)
const pendingReplies = ref(new Map<string, string>())
const messageServerIdByLocalId = ref<Record<string, string>>({})

const INFLIGHT_TTL_MS = 10 * 60 * 1000

interface InflightTaskRecord {
  question: string
  lastEventId: string | null
  startedAt: number
}

function getInflightStorageKey(): string {
  return `agent_front_inflight_tasks_v1_${currentUser.value?.id ?? 'guest'}`
}

function pruneExpiredInflightTasks(
  tasks: Record<string, InflightTaskRecord>,
): Record<string, InflightTaskRecord> {
  const now = Date.now()
  const active: Record<string, InflightTaskRecord> = {}
  for (const [sid, rec] of Object.entries(tasks)) {
    if (
      rec &&
      typeof rec.question === 'string' &&
      typeof rec.startedAt === 'number' &&
      now - rec.startedAt < INFLIGHT_TTL_MS
    ) {
      active[sid] = {
        question: rec.question,
        lastEventId: typeof rec.lastEventId === 'string' && rec.lastEventId ? rec.lastEventId : null,
        startedAt: rec.startedAt,
      }
    }
  }
  return active
}

function persistInflightTasks(tasks: Record<string, InflightTaskRecord>): void {
  try {
    if (typeof sessionStorage === 'undefined') return
    if (Object.keys(tasks).length === 0) {
      sessionStorage.removeItem(getInflightStorageKey())
      return
    }
    sessionStorage.setItem(getInflightStorageKey(), JSON.stringify(tasks))
  } catch {
    // ignore storage errors
  }
}

function loadInflightTasks(): Record<string, InflightTaskRecord> {
  try {
    if (typeof sessionStorage === 'undefined') return {}
    const raw = sessionStorage.getItem(getInflightStorageKey())
    if (!raw) return {}
    const parsed = JSON.parse(raw) as Record<string, InflightTaskRecord>
    if (!parsed || typeof parsed !== 'object') return {}
    return pruneExpiredInflightTasks(parsed)
  } catch {
    return {}
  }
}

const inflightTasksByThread = ref<Record<string, InflightTaskRecord>>(loadInflightTasks())

function saveInflightTask(
  sessionId: string,
  question: string,
  startedAt: number,
  lastEventId?: string | null,
): void {
  const prev = inflightTasksByThread.value[sessionId]
  const next = {
    ...pruneExpiredInflightTasks(inflightTasksByThread.value),
    [sessionId]: {
      question,
      lastEventId: lastEventId !== undefined ? lastEventId : (prev?.lastEventId ?? null),
      startedAt,
    },
  }
  inflightTasksByThread.value = next
  persistInflightTasks(next)
}

function clearInflightTask(sessionId: string): void {
  if (!(sessionId in inflightTasksByThread.value)) return
  const next = { ...inflightTasksByThread.value }
  delete next[sessionId]
  inflightTasksByThread.value = next
  persistInflightTasks(next)
}

function clearAllInflightTasks(): void {
  inflightTasksByThread.value = {}
  try {
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.removeItem(getInflightStorageKey())
    }
  } catch {
    // ignore storage errors
  }
}

function extractMessageText(msg: BaseMessage): string {
  const content = msg.content
  if (typeof content === 'string') return content.trim()
  if (Array.isArray(content)) {
    return content
      .map((block) => {
        if (typeof block === 'string') return block
        if (block && typeof block === 'object' && 'type' in block && block.type === 'text') {
          return typeof (block as { text?: unknown }).text === 'string'
            ? (block as { text: string }).text
            : ''
        }
        return ''
      })
      .join('')
      .trim()
  }
  return ''
}

const rawEvents = computed(() => (threadId.value ? rawEventsByThread.value[threadId.value] ?? [] : []))
const runSummary = computed(() => (threadId.value ? runSummaryByThread.value[threadId.value] ?? null : null))
const wsEvents = computed(() => (threadId.value ? wsEventsByThread.value[threadId.value] ?? [] : []))
const wsSummary = computed(() => (threadId.value ? wsSummaryByThread.value[threadId.value] ?? null : null))

const activeConversationTitle = computed(() => {
  if (!threadId.value) return ''
  return conversations.value.find((c) => c.id === threadId.value)?.title ?? '新对话'
})

const greetingText = computed(() => {
  const hour = new Date().getHours()
  const prefix = hour < 12 ? '早上好' : hour < 18 ? '下午好' : '晚上好'
  const name = currentUser.value?.nickname?.trim()
  return name ? `${prefix}，${name}` : prefix
})

const quickPrompts = [
  '今天英伟达5090ti价格多少?',
  '最近有哪些值得关注的 AI Agent 框架更新？',
  '用一句话解释什么是 SSE 流式响应',
]

const transport = new FastApiSseTransport({
  getEndpointUrl: () => '/chat/stream',
  getChannel: () => activeChannel.value,
  getUserId: () => currentUser.value?.id ?? null,
  getAuthToken: () => token.value,
  onUnauthorized: (detail) => {
    void handleSessionExpired(detail)
  },
  onMessageMeta: (messageId, meta) => {
    if (meta.id && messageId !== meta.id) {
      messageServerIdByLocalId.value = {
        ...messageServerIdByLocalId.value,
        [messageId]: meta.id,
      }
    }
  },
  onRawEvent: (item) => {
    const list = rawEventsByThread.value[item.threadId] ?? []
    list.push(item)
    rawEventsByThread.value[item.threadId] = list
  },
  onRunUpdate: (summary) => {
    runSummaryByThread.value[summary.threadId] = summary
    if (
      summary.mode === 'queued_chat' &&
      summary.queued &&
      (summary.status === 'streaming' || summary.status === 'reconnecting')
    ) {
      saveInflightTask(
        summary.threadId,
        summary.question,
        summary.startedAt ?? Date.now(),
        summary.lastEventId ?? null,
      )
      const target = conversations.value.find((c) => c.id === summary.threadId)
      if (target?.isDraft) {
        target.isDraft = false
        target.updatedAt = Date.now()
        void refreshServerConversations({ silent: true })
      }
      return
    }
    if (summary.status === 'completed') {
      clearInflightTask(summary.threadId)
      const target = conversations.value.find((c) => c.id === summary.threadId)
      if (target) {
        target.isDraft = false
        target.updatedAt = Date.now()
      }
      void refreshServerConversations({ silent: true })
      if (summary.needsHistorySync && summary.threadId === threadId.value && !isLoadingConversations.value) {
        void syncActiveConversationSilently(summary.threadId)
      }
    } else if (summary.status === 'interrupted') {
      clearInflightTask(summary.threadId)
    } else if (summary.status === 'error') {
      if (summary.httpStatus === 404 || (!summary.queued && !summary.isReconnect && summary.httpStatus)) {
        clearInflightTask(summary.threadId)
      }
      if (summary.httpStatus === 404) {
        void refreshServerConversations({ silent: true })
      }
    }
  },
  onWsEvent: (item) => {
    const list = wsEventsByThread.value[item.threadId] ?? []
    list.push(item)
    wsEventsByThread.value[item.threadId] = list
  },
  onWsUpdate: (summary) => {
    wsSummaryByThread.value[summary.threadId] = summary
  },
})

const stream = useStream({
  transport,
  threadId: null,
})
stream.client.threads.getHistory = (async () => []) as typeof stream.client.threads.getHistory
stream.client.runs.cancel = (async () => {}) as typeof stream.client.runs.cancel

provideStream(stream)

const messages = useMessages(stream)
const toolCalls = useToolCalls(stream)
const isLoading = stream.isLoading
const activeInterrupt = stream.interrupt
const approvals = useToolApprovals(transport)

watch(
  () => currentUser.value?.id ?? null,
  (nextId, prevId) => {
    if (prevId !== undefined && nextId !== prevId) {
      approvals.resetAll()
      pendingReplies.value.clear()
      messageServerIdByLocalId.value = {}
    }
  },
)

watch(token, (value, _, onCleanup) => {
  if (!value) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  void transport.listenForReplies(
    controller.signal,
    (sessionId, messageId) => {
      pendingReplies.value.set(sessionId, messageId)
      void refreshServerConversations({ silent: true })
    },
    {
      onReady: () => {
        void approvals.handleNotificationReady()
      },
      onReconnect: () => {
        void approvals.handleNotificationReconnect()
        void refreshServerConversations({ silent: true })
      },
      onApprovalChanged: (sessionId, runId) => {
        void approvals.handleApprovalChanged(sessionId, runId)
      },
    },
  )
}, { immediate: true })

// Queue a history refresh if the original answer is still streaming or awaiting approval.
watch(
  () => {
    const id = threadId.value
    if (!id || isLoading.value || isLoadingConversations.value || busyConversationId.value ||
        activeInterrupt.value || conversationLoadError.value) return null
    return pendingReplies.value.get(id) ?? null
  },
  async (messageId) => {
    const id = threadId.value
    if (!id || !messageId) return
    busyConversationId.value = id
    try {
      await transport.loadConversationHistory(id)
      if (id === threadId.value) await activateConversationThread(id, { forceReset: true })
      if (pendingReplies.value.get(id) === messageId) pendingReplies.value.delete(id)
      if (id === threadId.value) void approvals.syncSessionApprovals(id)
    } catch (error) {
      conversationLoadError.value = error instanceof Error ? error.message : String(error)
    } finally {
      busyConversationId.value = null
    }
  },
)

async function activateConversationThread(
  sessionId: string,
  options?: { forceReset?: boolean },
): Promise<void> {
  const controller = stream[STREAM_CONTROLLER]
  if (options?.forceReset && stream.threadId.value === sessionId) {
    await controller.hydrate(null)
  }
  transport.setThreadId(sessionId)
  threadId.value = sessionId
  approvals.setActiveSession(sessionId)
  await controller.hydrate(sessionId)
}

async function deactivateConversationThread(): Promise<void> {
  const controller = stream[STREAM_CONTROLLER]
  threadId.value = null
  approvals.setActiveSession(null)
  await controller.hydrate(null)
}

async function selectAndLoadConversation(sessionId: string): Promise<InflightTaskRecord | null> {
  const pending = pendingReplies.value.get(sessionId)
  await transport.loadConversationHistory(sessionId)
  await activateConversationThread(sessionId, { forceReset: true })
  if (pending && pendingReplies.value.get(sessionId) === pending) pendingReplies.value.delete(sessionId)
  conversationLoadError.value = null
  const lastMsg = displayMessages.value[displayMessages.value.length - 1]
  if (lastMsg?.getType() === 'ai') {
    clearInflightTask(sessionId)
    return null
  }
  const inflight = pruneExpiredInflightTasks(inflightTasksByThread.value)[sessionId]
  if (inflight && lastMsg?.getType() === 'human' && extractMessageText(lastMsg) === inflight.question.trim()) {
    return inflight
  }
  return null
}

async function syncActiveConversationSilently(sessionId: string): Promise<void> {
  try {
    await transport.loadConversationHistory(sessionId)
    if (threadId.value === sessionId && !isLoading.value) {
      await activateConversationThread(sessionId, { forceReset: true })
      const lastMsg = displayMessages.value[displayMessages.value.length - 1]
      if (lastMsg?.getType() === 'ai') {
        clearInflightTask(sessionId)
      }
    }
  } catch {
    // Ignore silent sync errors; user can refresh manually if needed.
  }
}

function sortConversations(items: ConversationItem[]): ConversationItem[] {
  const rank = (item: ConversationItem): number => {
    if (item.isDraft) return 0
    if (item.isPinned) return 1
    return 2
  }
  return [...items].sort((a, b) => {
    const rankDiff = rank(a) - rank(b)
    if (rankDiff !== 0) return rankDiff
    const tsA = a.isDraft ? a.createdAt : (a.updatedAt ?? a.createdAt)
    const tsB = b.isDraft ? b.createdAt : (b.updatedAt ?? b.createdAt)
    if (tsB !== tsA) return tsB - tsA
    return a.id.localeCompare(b.id)
  })
}

function mergeServerAndDraftConversations(
  serverSessions: ConversationSessionRecord[],
): ConversationItem[] {
  const serverIds = new Set(serverSessions.map((item) => item.session_id))
  const remainingDrafts = conversations.value.filter(
    (item) => item.isDraft && !serverIds.has(item.id),
  )
  const serverItems: ConversationItem[] = serverSessions.map((item) => ({
    id: item.session_id,
    title: item.title,
    createdAt: Date.parse(item.created_at) || Date.now(),
    updatedAt: Date.parse(item.updated_at) || Date.now(),
    isDraft: false,
    isPinned: Boolean(item.is_pinned),
  }))
  return [...remainingDrafts, ...serverItems]
}

async function refreshServerConversations(options?: {
  silent?: boolean
  reloadActiveMessages?: boolean
}): Promise<void> {
  if (!token.value) return
  if (!options?.silent) {
    isLoadingConversations.value = true
    conversationLoadError.value = null
  }
  try {
    const serverSessions = await transport.listConversations()
    conversations.value = mergeServerAndDraftConversations(serverSessions)
    if (threadId.value && !conversations.value.some((c) => c.id === threadId.value)) {
      await deactivateConversationThread()
      return
    }
    if (options?.reloadActiveMessages && threadId.value) {
      const active = conversations.value.find((c) => c.id === threadId.value)
      if (active && !active.isDraft) {
        await selectAndLoadConversation(active.id)
      }
    }
  } catch (error) {
    if (!options?.silent) {
      conversationLoadError.value = error instanceof Error ? error.message : String(error)
    }
  } finally {
    if (!options?.silent) {
      isLoadingConversations.value = false
    }
  }
}

async function handleRefreshConversations(): Promise<void> {
  if (isLoading.value || isLoadingConversations.value || busyConversationId.value) return
  await Promise.all([
    refreshServerConversations({ reloadActiveMessages: Boolean(threadId.value) }),
    approvals.syncPendingApprovals(),
    threadId.value ? approvals.syncSessionApprovals(threadId.value) : Promise.resolve(),
  ])
}

async function initializeConversations(): Promise<void> {
  try {
    const validSession = await validateSession()
    if (!validSession || !token.value) return

    const [serverSessions] = await Promise.all([
      transport.listConversations(),
      approvals.syncPendingApprovals(),
    ])
    conversations.value = mergeServerAndDraftConversations(serverSessions)
    threadId.value = null
    approvals.setActiveSession(null)
  } catch (error) {
    conversationLoadError.value = error instanceof Error ? error.message : String(error)
    threadId.value = null
    approvals.setActiveSession(null)
  } finally {
    isLoadingConversations.value = false
  }
}

onMounted(() => {
  void initializeConversations()
})

const activeError = computed(() => {
  if (conversationLoadError.value) return conversationLoadError.value
  if (stream.error.value) {
    return stream.error.value instanceof Error
      ? stream.error.value.message
      : String(stream.error.value)
  }
  return null
})

const hasRunningTool = computed(() =>
  toolCalls.value.some((tc) => tc.status === 'running'),
)

const displayMessages = computed(() =>
  messages.value.filter((m) => m.getType() !== 'tool'),
)

const anchoredApprovals = computed(() =>
  partitionAnchoredApprovals(
    displayMessages.value,
    approvals.activeSessionApprovals.value,
    messageServerIdByLocalId.value,
  ),
)

const subtleStatus = computed<{ text: string; cls: string } | null>(() => {
  if (activeError.value) return { text: '请求异常', cls: 'badge-error' }
  if (runSummary.value?.status === 'reconnecting') return { text: '正在重连', cls: 'badge-warn' }
  if (activeInterrupt.value && !isLoading.value) return { text: '等待确认', cls: 'badge-warn' }
  if (hasRunningTool.value) return { text: '调用工具中', cls: 'badge-warn' }
  if (isLoading.value) return { text: '回复中', cls: 'badge-live' }
  if (approvals.activePendingCount.value > 0) {
    return { text: `待审批 ${approvals.activePendingCount.value}`, cls: 'badge-warn' }
  }
  return null
})

async function scrollToBottom(): Promise<void> {
  await nextTick()
  const el = chatScrollRef.value
  if (el) {
    el.scrollTop = el.scrollHeight
  }
}

watch(
  () => [messages.value, toolCalls.value, activeInterrupt.value, isLoading.value],
  () => {
    void scrollToBottom()
  },
  { deep: false },
)

watch(
  () => approvals.activeSessionApprovals.value.length,
  (nextLen, prevLen) => {
    if (nextLen > (prevLen ?? 0)) {
      void scrollToBottom()
    }
  },
)

async function handleSend(customPrompt?: string): Promise<void> {
  const text = (customPrompt ?? questionInput.value).trim()
  if (!text || isLoading.value || isLoadingConversations.value || busyConversationId.value) return
  if (text.includes('\0')) {
    conversationLoadError.value = '输入内容包含不支持的字符'
    return
  }

  if (!threadId.value) {
    if (!customPrompt) return
    await handleCreateConversation()
  }
  if (!threadId.value) return

  if (!customPrompt) {
    questionInput.value = ''
  }

  const currentConv = conversations.value.find((c) => c.id === threadId.value)
  if (currentConv) {
    currentConv.isDraft = false
    if (currentConv.title.startsWith('新对话')) {
      currentConv.title = text.length > 22 ? `${text.slice(0, 22)}…` : text
    }
  }

  await stream.submit({
    messages: [
      new HumanMessage({
        id: `human-${crypto.randomUUID()}`,
        content: text,
      }),
    ],
  })
}

async function handleSyncCurrentConversation(): Promise<void> {
  const current = threadId.value
  if (!current || isLoading.value || isLoadingConversations.value || busyConversationId.value) return
  isLoadingConversations.value = true
  conversationLoadError.value = null
  try {
    await Promise.all([
      selectAndLoadConversation(current),
      approvals.syncSessionApprovals(current),
      approvals.syncPendingApprovals(),
    ])
  } catch (error) {
    conversationLoadError.value = error instanceof Error ? error.message : String(error)
  } finally {
    isLoadingConversations.value = false
  }
}

async function handleStop(): Promise<void> {
  const isQueuedSse =
    activeChannel.value === 'sse' && runSummary.value?.mode === 'queued_chat'
  transport.abortActiveRun()
  if (isQueuedSse) {
    await stream.disconnect()
  } else {
    await stream.stop()
  }
}

async function handleRespond(decision: 'approve' | 'reject'): Promise<void> {
  if (isLoading.value) return
  await stream.respond(decision)
}

async function handleSelectConversation(id: string): Promise<void> {
  if (isLoading.value || isLoadingConversations.value || busyConversationId.value) return
  if (id === threadId.value && !conversationLoadError.value) return

  const target = conversations.value.find((item) => item.id === id)
  if (target?.isDraft) {
    await activateConversationThread(id)
    conversationLoadError.value = null
    return
  }

  isLoadingConversations.value = true
  conversationLoadError.value = null
  approvals.setActiveSession(id)
  let autoResumeTask: InflightTaskRecord | null = null
  try {
    const [resumeTask] = await Promise.all([
      selectAndLoadConversation(id),
      approvals.syncSessionApprovals(id),
    ])
    autoResumeTask = resumeTask
  } catch (error) {
    approvals.setActiveSession(threadId.value)
    conversationLoadError.value = error instanceof Error ? error.message : String(error)
  } finally {
    isLoadingConversations.value = false
  }

  if (
    autoResumeTask &&
    threadId.value === id &&
    transport.prepareAutoResume(id, {
      question: autoResumeTask.question,
      lastEventId: autoResumeTask.lastEventId,
      syncHistoryOnComplete: Boolean(autoResumeTask.lastEventId),
    })
  ) {
    void stream.submit(null)
  }
}

async function handleCreateConversation(): Promise<void> {
  if (isLoading.value || isLoadingConversations.value || busyConversationId.value) return
  const next = createConversationItem(conversations.value.length + 1)
  conversations.value.unshift(next)
  await activateConversationThread(next.id)
  conversationLoadError.value = null
}

async function handleTogglePinConversation(id: string): Promise<void> {
  if (isLoading.value || isLoadingConversations.value || busyConversationId.value) return
  const target = conversations.value.find((c) => c.id === id)
  if (!target || target.isDraft) return

  const nextPinned = !Boolean(target.isPinned)
  busyConversationId.value = id
  conversationLoadError.value = null
  try {
    await transport.setConversationPinned(id, nextPinned)
    target.isPinned = nextPinned
    conversations.value = sortConversations(conversations.value)
    void refreshServerConversations({ silent: true })
  } catch (error) {
    conversationLoadError.value = error instanceof Error ? error.message : String(error)
  } finally {
    busyConversationId.value = null
  }
}

async function handleRenameConversation(id: string, nextTitle: string): Promise<void> {
  if (isLoading.value || isLoadingConversations.value || busyConversationId.value) return
  const trimmed = nextTitle.replace(/\0/g, '').trim().slice(0, 80)
  if (!trimmed) return
  const target = conversations.value.find((c) => c.id === id)
  if (!target || target.isDraft || target.title === trimmed) return

  busyConversationId.value = id
  conversationLoadError.value = null
  try {
    await transport.renameConversation(id, trimmed)
    target.title = trimmed
    void refreshServerConversations({ silent: true })
  } catch (error) {
    conversationLoadError.value = error instanceof Error ? error.message : String(error)
  } finally {
    busyConversationId.value = null
  }
}

async function handleRemoveConversation(id: string): Promise<void> {
  if (isLoading.value || isLoadingConversations.value || busyConversationId.value) return
  const target = conversations.value.find((c) => c.id === id)
  if (!target) return

  if (!target.isDraft) {
    busyConversationId.value = id
    conversationLoadError.value = null
    try {
      await transport.deleteConversation(id)
    } catch (error) {
      if ((error as { status?: number }).status !== 404) {
        conversationLoadError.value = error instanceof Error ? error.message : String(error)
        return
      }
    } finally {
      busyConversationId.value = null
    }
  }

  transport.resetConversation(id)
  approvals.clearSession(id)
  pendingReplies.value.delete(id)
  clearInflightTask(id)
  delete rawEventsByThread.value[id]
  delete runSummaryByThread.value[id]
  delete wsEventsByThread.value[id]
  delete wsSummaryByThread.value[id]
  conversations.value = conversations.value.filter((c) => c.id !== id)

  if (threadId.value === id) {
    await deactivateConversationThread()
  }
}

function handleClearSseLogs(): void {
  if (!threadId.value) return
  rawEventsByThread.value[threadId.value] = []
}

function handleClearWsLogs(): void {
  if (!threadId.value) return
  wsEventsByThread.value[threadId.value] = []
}

async function handleSessionExpired(detail?: string): Promise<void> {
  transport.abortActiveRun()
  approvals.resetAll()
  pendingReplies.value.clear()
  messageServerIdByLocalId.value = {}
  clearAllInflightTasks()
  await transport.close()
  logout(detail || '登录状态已过期，请重新登录')
}

async function handleLogout(): Promise<void> {
  transport.abortActiveRun()
  approvals.resetAll()
  pendingReplies.value.clear()
  messageServerIdByLocalId.value = {}
  clearAllInflightTasks()
  await transport.close()
  logout()
}

function handleKeydown(e: KeyboardEvent): void {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    void handleSend()
  }
}
</script>

<template>
  <div
    class="workspace"
    :class="{
      'sidebar-collapsed': !sidebarOpen,
      'with-monitor': showInspector,
    }"
  >
    <ConversationSidebar
      v-if="sidebarOpen"
      class="sidebar-pane"
      :conversations="conversations"
      :active-id="threadId"
      :pending-replies="pendingReplies"
      :pending-approvals="approvals.pendingCountBySession.value"
      :disabled="isLoading || isLoadingConversations || Boolean(busyConversationId)"
      :loading="isLoadingConversations"
      :error="conversationLoadError"
      :busy-id="busyConversationId"
      :user-name="currentUser?.nickname"
      :user-subtitle="currentUser?.phone || currentUser?.email || ''"
      @select="handleSelectConversation"
      @create="handleCreateConversation"
      @remove="handleRemoveConversation"
      @toggle-pin="handleTogglePinConversation"
      @rename="handleRenameConversation"
      @refresh="handleRefreshConversations"
      @logout="handleLogout"
    />

    <section class="main-stage">
      <header class="stage-header">
        <div class="header-left">
          <button
            type="button"
            class="icon-toggle-btn"
            :title="sidebarOpen ? '收起侧边栏' : '展开侧边栏'"
            @click="sidebarOpen = !sidebarOpen"
          >
            <PanelLeft :size="17" />
          </button>
          <span class="header-title">
            {{ threadId ? activeConversationTitle : 'Personal Agent' }}
          </span>
        </div>

        <div class="header-right">
          <span v-if="subtleStatus" class="status-pill" :class="subtleStatus.cls">
            <span class="status-dot" />
            {{ subtleStatus.text }}
          </span>

          <button
            type="button"
            class="monitor-toggle-btn"
            :class="{ active: showInspector }"
            title="打开或关闭 SSE / WebSocket 监控"
            @click="showInspector = !showInspector"
          >
            <Activity :size="14" />
            <span>SSE / WS 监控</span>
            <span v-if="isLoading" class="live-indicator" />
          </button>
        </div>
      </header>

      <div ref="chatScrollRef" class="chat-scroll">
        <!-- Unselected Claude Home Greeting -->
        <div v-if="!threadId" class="welcome-stage">
          <div class="welcome-inner">
            <div class="welcome-emblem" aria-hidden="true">
              <svg viewBox="0 0 24 24" width="28" height="28" fill="none">
                <path
                  d="M12 2.5v5.2m0 8.6v5.2M2.5 12h5.2m8.6 0h5.2M5.28 5.28l3.68 3.68m6.08 6.08 3.68 3.68M18.72 5.28l-3.68 3.68M8.96 15.04l-3.68 3.68"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                />
              </svg>
            </div>
            <h1 class="welcome-heading">{{ greetingText }}</h1>
            <p class="welcome-sub">
              选择左侧历史对话继续，或发起一个新的对话。
            </p>

            <button
              type="button"
              class="start-chat-btn"
              :disabled="isLoadingConversations || Boolean(busyConversationId)"
              @click="handleCreateConversation"
            >
              <Plus :size="16" />
              <span>开始新对话</span>
            </button>

            <div class="quick-prompts">
              <button
                v-for="prompt in quickPrompts"
                :key="prompt"
                type="button"
                class="prompt-chip"
                :disabled="isLoadingConversations || Boolean(busyConversationId)"
                @click="handleSend(prompt)"
              >
                {{ prompt }}
              </button>
            </div>
          </div>
        </div>

        <!-- Loading selected history -->
        <div v-else-if="isLoadingConversations && displayMessages.length === 0" class="welcome-stage">
          <div class="loading-history-box">
            <span class="loading-history-spinner" />
            <span>正在加载对话记录...</span>
          </div>
        </div>

        <!-- Empty newly created conversation -->
        <div v-else-if="displayMessages.length === 0 && approvals.activeSessionApprovals.value.length === 0" class="welcome-stage">
          <div class="welcome-inner compact">
            <div class="welcome-emblem small" aria-hidden="true">
              <svg viewBox="0 0 24 24" width="22" height="22" fill="none">
                <path
                  d="M12 2.5v5.2m0 8.6v5.2M2.5 12h5.2m8.6 0h5.2M5.28 5.28l3.68 3.68m6.08 6.08 3.68 3.68M18.72 5.28l-3.68 3.68M8.96 15.04l-3.68 3.68"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                />
              </svg>
            </div>
            <h2 class="empty-conv-heading">有什么可以帮你的？</h2>
            <div class="quick-prompts">
              <button
                v-for="prompt in quickPrompts"
                :key="prompt"
                type="button"
                class="prompt-chip"
                @click="handleSend(prompt)"
              >
                {{ prompt }}
              </button>
            </div>
          </div>
        </div>

        <!-- Conversation Thread -->
        <div v-else class="messages-container">
          <template v-for="(msg, idx) in displayMessages" :key="msg.id ?? idx">
            <MessageItem
              :message="msg"
              :tool-calls="toolCalls"
              :user-label="currentUser?.nickname"
              :is-streaming-last="
                isLoading &&
                idx === displayMessages.length - 1 &&
                msg.getType() === 'ai'
              "
            />
            <SubagentApprovalBar
              v-for="approval in anchoredApprovals.byMessageIndex.get(idx) ?? []"
              :key="approval.id"
              :approval="approval"
              :submitting="Boolean(approvals.submittingById.value[approval.id])"
              :error="approvals.errorById.value[approval.id] ?? null"
              :notice="approvals.noticeById.value[approval.id] ?? null"
              @decide="approvals.submitDecision"
              @refresh="approvals.refreshApproval"
            />
          </template>

          <SubagentApprovalBar
            v-for="approval in anchoredApprovals.trailing"
            :key="approval.id"
            :approval="approval"
            :submitting="Boolean(approvals.submittingById.value[approval.id])"
            :error="approvals.errorById.value[approval.id] ?? null"
            :notice="approvals.noticeById.value[approval.id] ?? null"
            @decide="approvals.submitDecision"
            @refresh="approvals.refreshApproval"
          />

          <div
            v-if="isLoading && messages.length > 0 && messages[messages.length - 1].getType() === 'human'"
            class="pending-ai-row"
          >
            <span class="pending-spinner" />
            <span v-if="activeChannel === 'ws'">WebSocket 实时连接中，等待回复...</span>
            <span v-else-if="runSummary?.mode === 'queued_chat'">
              {{ runSummary.queued ? '正在生成回复...' : '正在提交请求...' }}
            </span>
            <span v-else-if="runSummary?.mode === 'approval_resume'">正在继续执行...</span>
            <span v-else>正在思考...</span>
            <span
              v-if="runSummary?.keepaliveCount"
              class="keepalive-pill"
              title="连接保活心跳"
            >
              保活 {{ runSummary.keepaliveCount }}
            </span>
          </div>

          <div
            v-if="isLoading && runSummary?.status === 'reconnecting'"
            class="reconnecting-row"
          >
            <span class="pending-spinner" />
            <span>连接短暂中断，正在自动续传（第 {{ runSummary.reconnectAttempt ?? 1 }} 次）...</span>
          </div>

          <InterruptApprovalCard
            v-if="activeInterrupt && !isLoading"
            :interrupt="activeInterrupt"
            :disabled="isLoading || isLoadingConversations"
            @respond="handleRespond"
          />
        </div>
      </div>

      <div v-if="activeError" class="error-banner">
        <AlertTriangle :size="15" />
        <span class="error-banner-text">{{ activeError }}</span>
        <button
          v-if="threadId && runSummary?.httpStatus === 409"
          type="button"
          class="error-sync-btn"
          :disabled="isLoading || isLoadingConversations"
          @click="handleSyncCurrentConversation"
        >
          刷新对话
        </button>
      </div>

      <footer v-if="threadId" class="composer-wrap">
        <div class="composer-card">
          <textarea
            v-model="questionInput"
            class="composer-input"
            rows="2"
            :placeholder="activeInterrupt && !isLoading ? '请先在上方确认或拒绝当前操作...' : '给 Personal Agent 发送消息...'"
            :disabled="isLoadingConversations || Boolean(activeInterrupt && !isLoading)"
            @keydown="handleKeydown"
          />

          <div class="composer-toolbar">
            <div class="channel-switch" role="group" aria-label="传输通道">
              <button
                type="button"
                class="channel-btn"
                :class="{ active: activeChannel === 'sse' }"
                :disabled="isLoading"
                @click="activeChannel = 'sse'"
              >
                SSE
              </button>
              <button
                type="button"
                class="channel-btn"
                :class="{ active: activeChannel === 'ws' }"
                :disabled="isLoading"
                @click="activeChannel = 'ws'"
              >
                WebSocket
              </button>
            </div>

            <div class="composer-actions">
              <button
                v-if="isLoading"
                type="button"
                class="stop-btn"
                :title="
                  activeChannel === 'sse' && runSummary?.mode === 'queued_chat'
                    ? '断开当前 SSE 监听（后台任务仍会继续完成）'
                    : '停止当前生成'
                "
                @click="handleStop"
              >
                <Square :size="12" />
                <span>{{ activeChannel === 'sse' && runSummary?.mode === 'queued_chat' ? '断开监听' : '停止' }}</span>
              </button>
              <button
                v-else
                type="button"
                class="send-circle-btn"
                title="发送 (Enter)"
                :disabled="!questionInput.trim() || isLoadingConversations || Boolean(activeInterrupt)"
                @click="handleSend()"
              >
                <ArrowUp :size="16" />
              </button>
            </div>
          </div>
        </div>
      </footer>
    </section>

    <SseInspector
      v-if="showInspector"
      class="monitor-pane"
      :raw-events="rawEvents"
      :run-summary="runSummary"
      :ws-events="wsEvents"
      :ws-summary="wsSummary"
      :active-channel="activeChannel"
      :is-loading="isLoading"
      @clear-sse-logs="handleClearSseLogs"
      @clear-ws-logs="handleClearWsLogs"
      @close="showInspector = false"
    />
  </div>
</template>

<style scoped>
.workspace {
  display: grid;
  grid-template-columns: 260px minmax(0, 1fr);
  height: 100vh;
  width: 100vw;
  overflow: hidden;
  background: var(--bg-app);
}

.workspace.sidebar-collapsed {
  grid-template-columns: minmax(0, 1fr);
}

.workspace.with-monitor {
  grid-template-columns: 260px minmax(0, 1fr) 390px;
}

.workspace.sidebar-collapsed.with-monitor {
  grid-template-columns: minmax(0, 1fr) 390px;
}

.sidebar-pane,
.monitor-pane {
  min-height: 0;
}

.main-stage {
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  background: var(--bg-app);
}

.stage-header {
  height: 52px;
  padding: 0 18px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-shrink: 0;
}

.header-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.icon-toggle-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: 8px;
  border: none;
  background: transparent;
  color: var(--text-secondary);
  cursor: pointer;
  flex-shrink: 0;
}

.icon-toggle-btn:hover {
  background: var(--bg-muted);
  color: var(--text-primary);
}

.header-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
}

.status-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

.badge-live {
  background: var(--brand-soft);
  color: var(--brand-hover);
}

.badge-warn {
  background: var(--warning-soft);
  color: var(--warning);
}

.badge-error {
  background: var(--danger-soft);
  color: var(--danger);
}

.monitor-toggle-btn {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 11px;
  border-radius: 999px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.monitor-toggle-btn:hover {
  background: var(--bg-muted);
  color: var(--text-primary);
}

.monitor-toggle-btn.active {
  background: var(--brand-soft);
  border-color: var(--brand-border);
  color: var(--brand-hover);
}

.live-indicator {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--brand-primary);
}

.chat-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 18px 24px 24px;
}

.welcome-stage {
  min-height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
}

.welcome-inner {
  max-width: 600px;
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: 20px 12px;
}

.welcome-emblem {
  width: 52px;
  height: 52px;
  border-radius: 16px;
  background: var(--brand-soft);
  border: 1px solid var(--brand-border);
  color: var(--brand-primary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 18px;
}

.welcome-emblem.small {
  width: 42px;
  height: 42px;
  border-radius: 13px;
  margin-bottom: 14px;
}

.welcome-heading {
  margin: 0 0 10px;
  font-family: var(--font-serif);
  font-size: 28px;
  font-weight: 500;
  color: var(--text-primary);
  letter-spacing: -0.02em;
}

.empty-conv-heading {
  margin: 0 0 18px;
  font-family: var(--font-serif);
  font-size: 22px;
  font-weight: 500;
  color: var(--text-primary);
}

.welcome-sub {
  margin: 0 0 22px;
  font-size: 14px;
  color: var(--text-secondary);
}

.start-chat-btn {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 10px 20px;
  margin-bottom: 24px;
  border-radius: 999px;
  border: none;
  background: var(--brand-primary);
  color: #ffffff;
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.15s ease;
}

.start-chat-btn:hover:not(:disabled) {
  background: var(--brand-hover);
}

.start-chat-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.quick-prompts {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}

.prompt-chip {
  padding: 8px 14px;
  border-radius: 999px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-size: 12.5px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.prompt-chip:hover:not(:disabled) {
  border-color: var(--brand-border);
  background: var(--brand-soft);
  color: var(--brand-hover);
}

.prompt-chip:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.loading-history-box {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  padding: 12px 18px;
  border-radius: 999px;
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  font-size: 13px;
  color: var(--text-secondary);
}

.loading-history-spinner {
  width: 16px;
  height: 16px;
  border: 2px solid var(--border-subtle);
  border-top-color: var(--brand-primary);
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}

.messages-container {
  max-width: 760px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.pending-ai-row {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 13px;
  color: var(--text-muted);
  padding: 4px 2px 4px 42px;
}

.reconnecting-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--warning);
  background: var(--warning-soft);
  border: 1px solid #f0d7a3;
  border-radius: 10px;
  padding: 8px 12px;
  margin-left: 42px;
}

.keepalive-pill {
  font-family: var(--font-mono);
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--success-soft);
  color: var(--success);
}

.pending-spinner {
  width: 14px;
  height: 14px;
  border: 2px solid var(--border-strong);
  border-top-color: var(--brand-primary);
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}

.error-banner {
  max-width: 760px;
  width: calc(100% - 48px);
  margin: 0 auto 10px;
  padding: 10px 14px;
  border-radius: 12px;
  background: var(--danger-soft);
  border: 1px solid #f2ccc8;
  color: var(--danger);
  font-size: 13px;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.error-banner-text {
  flex: 1;
  min-width: 0;
}

.error-sync-btn {
  padding: 4px 10px;
  border-radius: 8px;
  border: 1px solid #f2ccc8;
  background: #ffffff;
  color: var(--danger);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.composer-wrap {
  padding: 6px 24px 20px;
  flex-shrink: 0;
}

.composer-card {
  max-width: 760px;
  margin: 0 auto;
  background: var(--bg-surface);
  border: 1px solid var(--border-strong);
  border-radius: 20px;
  padding: 12px 14px 10px;
  box-shadow: 0 4px 20px rgba(20, 20, 19, 0.05);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.composer-card:focus-within {
  border-color: var(--brand-primary);
  box-shadow: 0 4px 22px rgba(217, 119, 87, 0.14);
}

.composer-input {
  width: 100%;
  border: none;
  outline: none;
  resize: none;
  font-size: 14.5px;
  line-height: 1.55;
  color: var(--text-primary);
  background: transparent;
}

.composer-input::placeholder {
  color: var(--text-muted);
}

.composer-toolbar {
  margin-top: 8px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.channel-switch {
  display: inline-flex;
  align-items: center;
  padding: 3px;
  border-radius: 10px;
  background: var(--bg-muted);
  gap: 2px;
}

.channel-btn {
  padding: 4px 10px;
  border-radius: 7px;
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.14s ease;
}

.channel-btn.active {
  background: var(--bg-surface);
  color: var(--text-primary);
  box-shadow: 0 1px 2px rgba(20, 20, 19, 0.08);
}

.channel-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.composer-actions {
  display: flex;
  align-items: center;
}

.send-circle-btn {
  width: 34px;
  height: 34px;
  border-radius: 999px;
  border: none;
  background: var(--brand-primary);
  color: #ffffff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: background-color 0.15s ease, transform 0.12s ease;
}

.send-circle-btn:hover:not(:disabled) {
  background: var(--brand-hover);
}

.send-circle-btn:disabled {
  background: var(--bg-subtle);
  color: var(--text-muted);
  cursor: not-allowed;
}

.stop-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 7px 13px;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--bg-muted);
  color: var(--text-primary);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}

.stop-btn:hover {
  background: var(--danger-soft);
  border-color: #f2ccc8;
  color: var(--danger);
}

@media (max-width: 1120px) {
  .workspace.with-monitor {
    grid-template-columns: 240px minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr) 300px;
  }

  .workspace.sidebar-collapsed.with-monitor {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr) 300px;
  }

  .monitor-pane {
    grid-column: 1 / -1;
  }
}

@media (max-width: 780px) {
  .workspace {
    grid-template-columns: 1fr;
    grid-template-rows: 170px minmax(0, 1fr);
  }

  .workspace.with-monitor {
    grid-template-columns: 1fr;
    grid-template-rows: 170px minmax(0, 1fr) 260px;
  }

  .workspace.sidebar-collapsed {
    grid-template-rows: minmax(0, 1fr);
  }

  .workspace.sidebar-collapsed.with-monitor {
    grid-template-rows: minmax(0, 1fr) 260px;
  }
}
</style>
