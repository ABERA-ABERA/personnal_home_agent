<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { HumanMessage, type BaseMessage } from '@langchain/core/messages'
import { STREAM_CONTROLLER, provideStream, useMessages, useStream, useToolCalls } from '@langchain/vue'
import {
  AlertTriangle,
  Check,
  Coins,
  Copy,
  Cpu,
  Eye,
  EyeOff,
  KeyRound,
  LogOut,
  MessageSquare,
  PanelRightClose,
  PanelRightOpen,
  Plus,
  RotateCcw,
  Send,
  Sparkles,
  Square,
  UserCheck,
} from 'lucide-vue-next'
import MessageItem from './MessageItem.vue'
import SseInspector from './SseInspector.vue'
import ConversationSidebar, { type ConversationItem } from './ConversationSidebar.vue'
import InterruptApprovalCard from './InterruptApprovalCard.vue'
import { FastApiSseTransport } from '../adapters/fastApiSseTransport'
import { useAuth } from '../composables/useAuth'
import {
  formatMessagePrice,
  parseNumericPrice,
  type ConversationMessageMeta,
} from '../types/message'
import type { ConversationSessionRecord } from '../types/conversation'
import type { RawSseLogItem, StreamRunSummary } from '../types/stream'

const { session, currentUser, token, validateSession, updateToken, logout } = useAuth()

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
const endpointUrl = ref('/chat/stream')
// 首次进入页面时仿照微信默认不选中任何会话，待用户点击后再加载。
const threadId = ref<string | null>(null)
const busyConversationId = ref<string | null>(null)
const questionInput = ref('')
const isLoadingConversations = ref(true)
const conversationLoadError = ref<string | null>(null)
const showInspector = ref(true)
const showTokenPopover = ref(false)
const editableToken = ref(token.value ?? '')
const copiedToken = ref(false)
const rawEventsByThread = ref<Record<string, RawSseLogItem[]>>({})
const runSummaryByThread = ref<Record<string, StreamRunSummary>>({})
const messageMetaById = ref<Record<string, ConversationMessageMeta>>({})
const showDeleted = ref(false)
const chatScrollRef = ref<HTMLElement | null>(null)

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

watch(token, (next) => {
  editableToken.value = next ?? ''
})

const rawEvents = computed(() => (threadId.value ? rawEventsByThread.value[threadId.value] ?? [] : []))
const runSummary = computed(() => (threadId.value ? runSummaryByThread.value[threadId.value] ?? null : null))

const quickPrompts = [
  '今天英伟达5090ti价格多少?',
  '最近有哪些值得关注的 AI Agent 框架更新？',
  '用一句话解释什么是 SSE 流式响应',
]

const transport = new FastApiSseTransport({
  getEndpointUrl: () => endpointUrl.value,
  getUserId: () => currentUser.value?.id ?? null,
  getAuthToken: () => token.value,
  onUnauthorized: (detail) => {
    void handleSessionExpired(detail)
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
  onMessageMeta: (messageId, meta) => {
    const prev = messageMetaById.value[messageId]
    messageMetaById.value[messageId] = prev
      ? {
          ...meta,
          is_deleted: prev.is_deleted || meta.is_deleted,
        }
      : meta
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
  await controller.hydrate(sessionId)
}

async function deactivateConversationThread(): Promise<void> {
  const controller = stream[STREAM_CONTROLLER]
  threadId.value = null
  showDeleted.value = false
  await controller.hydrate(null)
}

async function selectAndLoadConversation(sessionId: string): Promise<InflightTaskRecord | null> {
  await transport.loadConversationHistory(sessionId)
  await activateConversationThread(sessionId, { forceReset: true })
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
    // Ignore silent sync errors; user can manually refresh if needed.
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
  await refreshServerConversations({ reloadActiveMessages: Boolean(threadId.value) })
}

async function initializeConversations(): Promise<void> {
  try {
    const validSession = await validateSession()
    if (!validSession || !token.value) return

    const serverSessions = await transport.listConversations()
    conversations.value = mergeServerAndDraftConversations(serverSessions)
    threadId.value = null
  } catch (error) {
    conversationLoadError.value = error instanceof Error ? error.message : String(error)
    threadId.value = null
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

function getResolvedMeta(msgId: string | undefined, role: 0 | 1): ConversationMessageMeta {
  if (msgId && messageMetaById.value[msgId]) {
    return messageMetaById.value[msgId]
  }
  const uid = currentUser.value?.id ?? null
  return {
    id: msgId || 'pending',
    user_id: uid,
    role,
    thread_id: uid ? `${uid}:${threadId.value ?? ''}` : (threadId.value ?? ''),
    session_seq: 0,
    price: null,
    usage: null,
    cache_hit: null,
    is_deleted: false,
    created_at: new Date().toISOString(),
  }
}

const chatStats = computed(() => {
  let activeCount = 0
  let deletedCount = 0
  let totalTokens = 0
  let totalPrice = 0

  for (const msg of displayMessages.value) {
    const role = msg.getType() === 'human' ? 0 : 1
    const meta = getResolvedMeta(msg.id, role)
    if (meta.is_deleted) {
      deletedCount += 1
      continue
    }
    activeCount += 1
    if (meta.usage) {
      const t =
        typeof meta.usage.total_tokens === 'number'
          ? meta.usage.total_tokens
          : (meta.usage.input_tokens ?? 0) + (meta.usage.output_tokens ?? 0)
      totalTokens += t
    }
    totalPrice += parseNumericPrice(meta.price)
  }

  return {
    activeCount,
    deletedCount,
    totalTokens,
    totalPriceText: totalPrice > 0 ? formatMessagePrice(totalPrice) : null,
  }
})

const filteredMessages = computed(() =>
  displayMessages.value.filter((msg) => {
    const role = msg.getType() === 'human' ? 0 : 1
    const meta = getResolvedMeta(msg.id, role)
    if (!showDeleted.value && meta.is_deleted) return false
    return true
  }),
)

const statusBadgeText = computed(() => {
  if (activeError.value) return '请求异常'
  if (isLoadingConversations.value) return '正在加载会话'
  if (activeInterrupt.value && !isLoading.value) return '等待人工审批'
  if (runSummary.value?.status === 'reconnecting') return '游标自动重连中'
  if (hasRunningTool.value) return '正在调用工具'
  if (isLoading.value) return '流式响应中'
  if (!threadId.value) return '未选择会话'
  return '就绪'
})

const statusBadgeClass = computed(() => {
  if (activeError.value) return 'badge-error'
  if (runSummary.value?.status === 'reconnecting') return 'badge-tool'
  if (activeInterrupt.value && !isLoading.value) return 'badge-tool'
  if (hasRunningTool.value) return 'badge-tool'
  if (isLoading.value) return 'badge-streaming'
  return 'badge-idle'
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

async function handleSend(customPrompt?: string): Promise<void> {
  const text = (customPrompt ?? questionInput.value).trim()
  if (!text || isLoading.value || isLoadingConversations.value || busyConversationId.value) return
  if (text.includes('\0')) {
    conversationLoadError.value = '问题不能包含空字符'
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
    await selectAndLoadConversation(current)
  } catch (error) {
    conversationLoadError.value = error instanceof Error ? error.message : String(error)
  } finally {
    isLoadingConversations.value = false
  }
}

async function handleStop(): Promise<void> {
  const isQueuedChat = runSummary.value?.mode === 'queued_chat'
  transport.abortActiveRun()
  if (isQueuedChat) {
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
  showDeleted.value = false

  const target = conversations.value.find((item) => item.id === id)
  if (target?.isDraft) {
    await activateConversationThread(id)
    conversationLoadError.value = null
    return
  }

  isLoadingConversations.value = true
  conversationLoadError.value = null
  let autoResumeTask: InflightTaskRecord | null = null
  try {
    autoResumeTask = await selectAndLoadConversation(id)
  } catch (error) {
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
  showDeleted.value = false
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
  clearInflightTask(id)
  delete rawEventsByThread.value[id]
  delete runSummaryByThread.value[id]
  conversations.value = conversations.value.filter((c) => c.id !== id)

  if (threadId.value === id) {
    await deactivateConversationThread()
  }
}

async function handleClearCurrentChat(): Promise<void> {
  if (!threadId.value || isLoading.value || isLoadingConversations.value || busyConversationId.value) return
  const current = threadId.value
  transport.resetConversation(current)
  clearInflightTask(current)
  rawEventsByThread.value[current] = []
  delete runSummaryByThread.value[current]
  await activateConversationThread(current, { forceReset: true })
}

function handleClearLogs(): void {
  if (!threadId.value) return
  rawEventsByThread.value[threadId.value] = []
}

function handleApplyToken(): void {
  if (!editableToken.value.trim()) return
  updateToken(editableToken.value)
  showTokenPopover.value = false
}

async function handleCopyToken(): Promise<void> {
  if (!token.value) return
  try {
    await navigator.clipboard.writeText(token.value)
    copiedToken.value = true
    setTimeout(() => {
      copiedToken.value = false
    }, 1500)
  } catch {
    // ignore clipboard errors
  }
}

async function handleSessionExpired(detail?: string): Promise<void> {
  transport.abortActiveRun()
  clearAllInflightTasks()
  await transport.close()
  logout(detail || '登录已过期或 Token 无效，请重新登录')
}

async function handleLogout(): Promise<void> {
  transport.abortActiveRun()
  clearAllInflightTasks()
  await transport.close()
  logout()
}

const formattedExpiry = computed(() => {
  const exp = session.value?.expiresAt
  if (!exp) return '未知'
  return new Date(exp).toLocaleString('zh-CN', { hour12: false })
})

function handleToggleDelete(messageId: string): void {
  const msg = displayMessages.value.find((m) => m.id === messageId)
  const role = msg?.getType() === 'human' ? 0 : 1
  const existing = getResolvedMeta(messageId, role)
  messageMetaById.value[messageId] = {
    ...existing,
    is_deleted: !existing.is_deleted,
  }
}

function handleKeydown(e: KeyboardEvent): void {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    void handleSend()
  }
}
</script>

<template>
  <div class="app-shell">
    <header class="top-bar">
      <div class="brand-group">
        <div class="brand-logo">
          <Sparkles :size="16" />
        </div>
        <div>
          <div class="brand-title">LangChain Vue · Agent Stream</div>
          <div class="brand-subtitle">
            <code>@langchain/vue</code> (useStream / useMessages / useToolCalls) 适配 FastAPI SSE
          </div>
        </div>
      </div>

      <div class="toolbar-right">
        <label class="endpoint-box">
          <span class="endpoint-label">SSE 接口</span>
          <input
            v-model="endpointUrl"
            type="text"
            class="endpoint-input"
            placeholder="/chat/stream"
            :disabled="isLoading || isLoadingConversations"
          />
        </label>

        <span v-if="threadId" class="session-pill" :title="`会话唯一标识 (streamid): ${threadId}`">
          会话 {{ threadId.slice(0, 8) }}
        </span>
        <span v-else class="session-pill muted">未选择会话</span>

        <span class="status-badge" :class="statusBadgeClass">
          <span class="status-dot" />
          {{ statusBadgeText }}
        </span>

        <div class="user-menu-wrap">
          <button
            type="button"
            class="user-pill"
            :title="`当前登录用户: ${currentUser?.nickname} | 点击查看用户信息与 JWT Token`"
            @click="showTokenPopover = !showTokenPopover"
          >
            <UserCheck :size="14" />
            <span>{{ currentUser?.nickname || currentUser?.phone || currentUser?.email }}</span>
            <KeyRound :size="12" class="token-key-icon" />
          </button>

          <div v-if="showTokenPopover" class="token-popover">
            <div class="popover-header">
              <div>
                <div class="popover-user">{{ currentUser?.nickname }}</div>
                <div class="popover-email">{{ currentUser?.phone || currentUser?.email || currentUser?.id }}</div>
                <div class="popover-exp">有效期至：{{ formattedExpiry }}</div>
              </div>
              <span class="jwt-tag">JWT 已认证</span>
            </div>

            <label class="token-field">
              <span class="token-label">Bearer Token（随 SSE 请求头发送）</span>
              <div class="token-input-row">
                <input v-model="editableToken" type="text" class="token-input" />
                <button type="button" class="token-copy-btn" title="复制 Token" @click="handleCopyToken">
                  <Check v-if="copiedToken" :size="14" />
                  <Copy v-else :size="14" />
                </button>
              </div>
            </label>

            <div class="popover-actions">
              <button type="button" class="popover-save-btn" @click="handleApplyToken">
                更新 Token
              </button>
              <button type="button" class="popover-close-btn" @click="showTokenPopover = false">
                关闭
              </button>
            </div>
          </div>
        </div>

        <button
          type="button"
          class="header-btn"
          title="清空当前对话展示（保留固定会话 ID）"
          :disabled="!threadId || isLoading || isLoadingConversations || Boolean(busyConversationId)"
          @click="handleClearCurrentChat"
        >
          <RotateCcw :size="14" />
          <span>清屏</span>
        </button>

        <button
          type="button"
          class="header-btn"
          :title="showInspector ? '隐藏 SSE 监控面板' : '显示 SSE 监控面板'"
          @click="showInspector = !showInspector"
        >
          <PanelRightClose v-if="showInspector" :size="15" />
          <PanelRightOpen v-else :size="15" />
          <span>{{ showInspector ? '收起监控' : 'SSE 监控' }}</span>
        </button>

        <button
          type="button"
          class="header-btn logout-btn"
          title="退出登录"
          @click="handleLogout"
        >
          <LogOut :size="14" />
          <span>退出</span>
        </button>
      </div>
    </header>

    <main class="workspace" :class="{ 'with-inspector': showInspector }">
      <ConversationSidebar
        class="sidebar-pane"
        :conversations="conversations"
        :active-id="threadId"
        :disabled="isLoading || isLoadingConversations || Boolean(busyConversationId)"
        :loading="isLoadingConversations"
        :error="conversationLoadError"
        :busy-id="busyConversationId"
        @select="handleSelectConversation"
        @create="handleCreateConversation"
        @remove="handleRemoveConversation"
        @toggle-pin="handleTogglePinConversation"
        @rename="handleRenameConversation"
        @refresh="handleRefreshConversations"
      />

      <section class="chat-pane">
        <div v-if="threadId && displayMessages.length > 0" class="chat-subbar">
          <div class="subbar-stats">
            <span class="subbar-chip">消息 {{ chatStats.activeCount }}</span>
            <span v-if="chatStats.totalTokens > 0" class="subbar-chip">
              <Cpu :size="12" />
              累计 {{ chatStats.totalTokens.toLocaleString() }} tokens
            </span>
            <span v-if="chatStats.totalPriceText" class="subbar-chip price-chip">
              <Coins :size="12" />
              费用 {{ chatStats.totalPriceText }}
            </span>
          </div>

          <div class="subbar-filters">
            <button
              v-if="chatStats.deletedCount > 0 || showDeleted"
              type="button"
              class="filter-pill"
              :class="{ active: showDeleted }"
              @click="showDeleted = !showDeleted"
            >
              <Eye v-if="showDeleted" :size="12" />
              <EyeOff v-else :size="12" />
              <span>显示已删除 ({{ chatStats.deletedCount }})</span>
            </button>
          </div>
        </div>

        <div ref="chatScrollRef" class="chat-scroll">
          <div v-if="!threadId" class="empty-state">
            <div class="empty-card wechat-unselected-card">
              <div class="empty-icon">
                <MessageSquare :size="26" />
              </div>
              <h2>请选择一个会话</h2>
              <p>
                从左侧会话列表点击任意历史对话即可拉取聊天记录；也可以点击下方按钮发起一个全新对话。
              </p>

              <button
                type="button"
                class="start-chat-btn"
                :disabled="isLoadingConversations || Boolean(busyConversationId)"
                @click="handleCreateConversation"
              >
                <Plus :size="15" />
                <span>新建对话</span>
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

          <div v-else-if="isLoadingConversations && displayMessages.length === 0" class="empty-state">
            <div class="empty-card loading-card">
              <span class="loading-history-spinner" />
              <p>正在加载会话与历史消息...</p>
            </div>
          </div>

          <div v-else-if="displayMessages.length === 0" class="empty-state">
            <div class="empty-card">
              <div class="empty-icon">
                <Sparkles :size="22" />
              </div>
              <h2>FastAPI 流式接口 &amp; LangChain UI 适配器</h2>
              <p>
                左侧使用 <code>@langchain/vue</code> 的 <code>useStream</code>、
                <code>useMessages</code> 与 <code>useToolCalls</code> 渲染对话消息与工具调用卡片；
                每次请求都会自动携带当前用户的 <code>Authorization: Bearer</code> Token。
              </p>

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

          <div v-else class="messages-container">
            <div v-if="filteredMessages.length === 0" class="empty-filter-hint">
              当前筛选条件下暂无消息（可开启“显示已删除”查看）
            </div>

            <MessageItem
              v-for="(msg, idx) in filteredMessages"
              :key="msg.id ?? idx"
              :message="msg"
              :tool-calls="toolCalls"
              :meta="msg.id ? messageMetaById[msg.id] : undefined"
              :user-label="currentUser?.nickname"
              :is-streaming-last="
                isLoading &&
                idx === filteredMessages.length - 1 &&
                msg.getType() === 'ai'
              "
              @toggle-delete="handleToggleDelete"
            />

            <!-- When waiting before first AI chunk arrives -->
            <div
              v-if="isLoading && messages.length > 0 && messages[messages.length - 1].getType() === 'human'"
              class="pending-ai-row"
            >
              <span class="pending-spinner" />
              <span v-if="runSummary?.mode === 'queued_chat'">
                {{ runSummary.queued ? '任务已落库入队，等待后台 Agent 输出...' : '正在提交问题到任务队列...' }}
              </span>
              <span v-else-if="runSummary?.mode === 'approval_resume'">
                已连接审批恢复 SSE，等待模型输出...
              </span>
              <span v-else>已连接 SSE，等待模型首包输出...</span>
              <span
                v-if="runSummary?.keepaliveCount"
                class="keepalive-pill"
                title="后端每 15 秒发送一次 : keepalive 保活注释"
              >
                保活心跳 {{ runSummary.keepaliveCount }}
              </span>
            </div>

            <div
              v-if="isLoading && runSummary?.status === 'reconnecting'"
              class="pending-ai-row reconnecting-row"
            >
              <span class="pending-spinner" />
              <span>
                SSE 连接中断，正在通过游标自动续传（第 {{ runSummary.reconnectAttempt ?? 1 }} 次）...
              </span>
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
          <AlertTriangle :size="16" />
          <span class="error-banner-text">
            请求失败：{{ activeError }}
            <template v-if="!runSummary?.httpStatus && !runSummary?.queued">
              （请确认 FastAPI 已在 <code>127.0.0.1:8000</code> 启动）
            </template>
          </span>
          <button
            v-if="threadId && runSummary?.httpStatus === 409"
            type="button"
            class="banner-action-btn error-sync-btn"
            :disabled="isLoading || isLoadingConversations"
            @click="handleSyncCurrentConversation"
          >
            同步历史记录
          </button>
        </div>

        <footer v-if="threadId" class="composer-wrap">
          <div class="composer-box">
            <textarea
              v-model="questionInput"
              class="composer-input"
              rows="2"
              :placeholder="activeInterrupt && !isLoading ? '当前对话等待人工审批中，请先点击上方「批准执行」或「拒绝执行」...' : '输入问题测试流式接口（Enter 发送，Shift + Enter 换行）...'"
              :disabled="isLoadingConversations || Boolean(activeInterrupt && !isLoading)"
              @keydown="handleKeydown"
            />
            <div class="composer-actions">
              <button
                v-if="isLoading"
                type="button"
                class="action-btn stop-btn"
                :title="
                  runSummary?.mode === 'queued_chat'
                    ? '仅断开当前 SSE 连接，后台 Agent 任务仍会继续完成并落库'
                    : '中断当前审批恢复流'
                "
                @click="handleStop"
              >
                <Square :size="14" />
                <span>{{ runSummary?.mode === 'queued_chat' ? '断开监听' : '停止' }}</span>
              </button>
              <button
                v-else
                type="button"
                class="action-btn send-btn"
                :disabled="!questionInput.trim() || isLoadingConversations || Boolean(activeInterrupt)"
                @click="handleSend()"
              >
                <Send :size="14" />
                <span>发送</span>
              </button>
            </div>
          </div>
        </footer>
      </section>

      <SseInspector
        v-if="showInspector"
        class="inspector-pane"
        :raw-events="rawEvents"
        :run-summary="runSummary"
        :messages="messages"
        :tool-calls="toolCalls"
        :interrupt="activeInterrupt"
        :is-loading="isLoading"
        :thread-id="stream.threadId.value"
        @clear-logs="handleClearLogs"
      />
    </main>
  </div>
</template>

<style scoped>
.app-shell {
  display: flex;
  flex-direction: column;
  height: 100vh;
  width: 100vw;
  overflow: hidden;
  background: var(--bg-app);
}

.top-bar {
  height: 58px;
  padding: 0 16px;
  background: var(--bg-surface);
  border-bottom: 1px solid var(--border-subtle);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-shrink: 0;
}

.brand-group {
  display: flex;
  align-items: center;
  gap: 11px;
  min-width: 0;
}

.brand-logo {
  width: 34px;
  height: 34px;
  border-radius: 10px;
  background: linear-gradient(135deg, #0f172a, #1c64f2);
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.brand-title {
  font-size: 14.5px;
  font-weight: 700;
  color: var(--text-primary);
  line-height: 1.2;
}

.brand-subtitle {
  font-size: 11.5px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.brand-subtitle code {
  font-family: var(--font-mono);
  color: var(--brand-primary);
}

.toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.endpoint-box {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px;
  border-radius: 8px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-app);
}

.endpoint-label {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-muted);
}

.endpoint-input {
  border: none;
  background: transparent;
  outline: none;
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--text-primary);
  width: 130px;
}

.session-pill {
  font-family: var(--font-mono);
  font-size: 11.5px;
  padding: 4px 9px;
  border-radius: 7px;
  background: var(--bg-muted);
  border: 1px solid var(--border-subtle);
  color: var(--text-secondary);
  white-space: nowrap;
}

.session-pill.muted {
  color: var(--text-muted);
}

.status-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
}

.status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
}

.badge-idle {
  background: var(--bg-muted);
  color: var(--text-secondary);
}

.badge-streaming {
  background: var(--brand-soft);
  color: var(--brand-primary);
}

.badge-tool {
  background: var(--warning-soft);
  color: var(--warning);
}

.badge-error {
  background: var(--danger-soft);
  color: var(--danger);
}

.user-menu-wrap {
  position: relative;
}

.user-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 999px;
  border: 1px solid #bfdbfe;
  background: var(--brand-soft);
  color: #1d4ed8;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.token-key-icon {
  opacity: 0.75;
}

.token-popover {
  position: absolute;
  top: calc(100% + 8px);
  right: 0;
  width: 340px;
  padding: 14px;
  border-radius: 12px;
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  box-shadow: 0 12px 30px rgba(15, 23, 42, 0.14);
  z-index: 40;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.popover-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.popover-user {
  font-size: 13px;
  font-weight: 700;
  color: var(--text-primary);
}

.popover-email {
  font-size: 11.5px;
  color: var(--text-muted);
}

.popover-exp {
  margin-top: 2px;
  font-size: 11px;
  color: var(--text-muted);
}

.jwt-tag {
  font-size: 10.5px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--success-soft);
  color: var(--success);
  white-space: nowrap;
}

.token-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.token-label {
  font-size: 11px;
  font-weight: 600;
  color: var(--text-secondary);
}

.token-input-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.token-input {
  flex: 1;
  min-width: 0;
  padding: 6px 8px;
  border-radius: 7px;
  border: 1px solid var(--border-strong);
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--text-primary);
}

.token-copy-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: 7px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-app);
  color: var(--text-secondary);
  cursor: pointer;
}

.popover-actions {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
}

.popover-save-btn {
  padding: 5px 10px;
  border-radius: 7px;
  border: none;
  background: var(--brand-primary);
  color: #ffffff;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.popover-close-btn {
  padding: 5px 10px;
  border-radius: 7px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-size: 12px;
  cursor: pointer;
}

.header-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
}

.header-btn:hover {
  background: var(--bg-muted);
  color: var(--text-primary);
}

.logout-btn:hover {
  border-color: #fecaca;
  background: var(--danger-soft);
  color: var(--danger);
}

.workspace {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 240px minmax(0, 1fr);
}

.workspace.with-inspector {
  grid-template-columns: 240px minmax(0, 1fr) 410px;
}

.sidebar-pane {
  min-height: 0;
}

.chat-pane {
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
}

.chat-subbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 24px;
  background: var(--bg-surface);
  border-bottom: 1px solid var(--border-subtle);
  flex-wrap: wrap;
}

.subbar-stats,
.subbar-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
}

.subbar-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 9px;
  border-radius: 999px;
  background: var(--bg-app);
  border: 1px solid var(--border-subtle);
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-secondary);
}

.subbar-chip.price-chip {
  background: #fffbeb;
  border-color: #fde68a;
  color: #b45309;
}

.filter-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 10px;
  border-radius: 999px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-size: 11.5px;
  font-weight: 500;
  cursor: pointer;
}

.filter-pill.active {
  background: var(--brand-soft);
  border-color: #bfdbfe;
  color: var(--brand-primary);
  font-weight: 600;
}

.empty-filter-hint {
  margin: 24px auto;
  padding: 14px 18px;
  border-radius: 10px;
  border: 1px dashed var(--border-strong);
  color: var(--text-muted);
  font-size: 13px;
  text-align: center;
}

.chat-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 20px 24px;
}

.empty-state {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
}

.empty-card {
  max-width: 620px;
  width: 100%;
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-radius: 16px;
  padding: 28px;
  text-align: center;
  box-shadow: 0 4px 16px rgba(15, 23, 42, 0.04);
}

.empty-icon {
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background: var(--brand-soft);
  color: var(--brand-primary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 12px;
}

.empty-card h2 {
  margin: 0 0 8px;
  font-size: 18px;
  color: var(--text-primary);
}

.empty-card p {
  margin: 0 0 20px;
  font-size: 13.5px;
  line-height: 1.65;
  color: var(--text-secondary);
}

.loading-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  padding: 36px 28px;
}

.loading-card p {
  margin: 0;
}

.loading-history-spinner {
  width: 24px;
  height: 24px;
  border: 3px solid var(--border-subtle);
  border-top-color: var(--brand-primary);
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}

.empty-card code {
  font-family: var(--font-mono);
  font-size: 12px;
  background: var(--bg-muted);
  padding: 2px 5px;
  border-radius: 5px;
  color: var(--brand-primary);
}

.wechat-unselected-card {
  display: flex;
  flex-direction: column;
  align-items: center;
}

.start-chat-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 9px 18px;
  margin-bottom: 18px;
  border-radius: 10px;
  border: none;
  background: var(--brand-primary);
  color: #ffffff;
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  transition: opacity 0.15s ease;
}

.start-chat-btn:hover:not(:disabled) {
  opacity: 0.92;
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
  padding: 8px 13px;
  border-radius: 999px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-app);
  color: var(--text-primary);
  font-size: 12.5px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.prompt-chip:hover {
  border-color: var(--brand-primary);
  background: var(--brand-soft);
  color: var(--brand-primary);
}

.messages-container {
  max-width: 860px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.pending-ai-row {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 13px;
  color: var(--text-muted);
  padding: 8px 12px;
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

.reconnecting-row {
  color: #b45309;
  background: #fffbeb;
  border: 1px solid #fde68a;
  border-radius: 9px;
}

.banner-action-btn {
  padding: 4px 10px;
  border-radius: 7px;
  border: 1px solid #bfdbfe;
  background: #ffffff;
  color: #1d4ed8;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.banner-action-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.error-banner {
  margin: 0 24px 10px;
  padding: 10px 14px;
  border-radius: 10px;
  background: var(--danger-soft);
  border: 1px solid #fecaca;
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
  border-color: #fecaca;
  color: var(--danger);
}

.error-banner code {
  font-family: var(--font-mono);
  font-weight: 600;
}

.composer-wrap {
  padding: 12px 24px 18px;
  background: linear-gradient(to top, var(--bg-app) 80%, transparent);
}

.composer-box {
  max-width: 860px;
  margin: 0 auto;
  background: var(--bg-surface);
  border: 1px solid var(--border-strong);
  border-radius: 14px;
  padding: 10px 12px;
  display: flex;
  align-items: flex-end;
  gap: 10px;
  box-shadow: 0 2px 10px rgba(15, 23, 42, 0.05);
}

.composer-box:focus-within {
  border-color: var(--brand-primary);
  box-shadow: 0 0 0 3px rgba(28, 100, 242, 0.12);
}

.composer-input {
  flex: 1;
  border: none;
  outline: none;
  resize: none;
  font-size: 14px;
  line-height: 1.5;
  color: var(--text-primary);
  background: transparent;
}

.composer-actions {
  display: flex;
  align-items: center;
}

.action-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 8px 14px;
  border-radius: 9px;
  border: none;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.send-btn {
  background: var(--brand-primary);
  color: #ffffff;
}

.send-btn:disabled {
  background: var(--bg-subtle);
  color: var(--text-muted);
  cursor: not-allowed;
}

.stop-btn {
  background: var(--danger);
  color: #ffffff;
}

.inspector-pane {
  min-height: 0;
}

@media (max-width: 1120px) {
  .workspace.with-inspector {
    grid-template-columns: 200px minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr) 300px;
  }

  .inspector-pane {
    grid-column: 1 / -1;
  }
}

@media (max-width: 780px) {
  .workspace,
  .workspace.with-inspector {
    grid-template-columns: 1fr;
    grid-template-rows: 170px minmax(0, 1fr) 260px;
  }

  .brand-subtitle,
  .endpoint-box {
    display: none;
  }
}
</style>
