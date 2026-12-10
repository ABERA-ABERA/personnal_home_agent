<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { HumanMessage } from '@langchain/core/messages'
import { provideStream, useMessages, useStream, useToolCalls } from '@langchain/vue'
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
  PanelRightClose,
  PanelRightOpen,
  Pin,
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

const userScope = currentUser.value?.id ?? 'guest'
const ACTIVE_CONV_STORAGE_KEY = `agent_front_active_conv_v1_${userScope}`

function createConversationItem(indexHint = 1): ConversationItem {
  return {
    id: crypto.randomUUID(),
    title: `新对话 ${indexHint}`,
    createdAt: Date.now(),
    isDraft: true,
  }
}

function loadSavedActiveConversationId(): string | null {
  try {
    return localStorage.getItem(ACTIVE_CONV_STORAGE_KEY)
  } catch {
    return null
  }
}

const conversations = ref<ConversationItem[]>([])
const endpointUrl = ref('/chat/stream')
// 先用临时 ID 初始化 useStream，登录后的会话 ID 从服务端加载。
const threadId = ref<string>(`pending-${crypto.randomUUID()}`)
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
const onlyPinned = ref(false)
const showDeleted = ref(false)
const chatScrollRef = ref<HTMLElement | null>(null)

watch(token, (next) => {
  editableToken.value = next ?? ''
})

function persistConversations(): void {
  try {
    localStorage.setItem(ACTIVE_CONV_STORAGE_KEY, threadId.value)
  } catch {
    // ignore storage errors
  }
}

const rawEvents = computed(() => rawEventsByThread.value[threadId.value] ?? [])
const runSummary = computed(() => runSummaryByThread.value[threadId.value] ?? null)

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
    if (summary.status === 'completed') {
      const target = conversations.value.find((c) => c.id === summary.threadId)
      if (target) {
        target.isDraft = false
        target.updatedAt = Date.now()
      }
      void refreshServerConversations({ silent: true })
    }
  },
  onMessageMeta: (messageId, meta) => {
    const prev = messageMetaById.value[messageId]
    messageMetaById.value[messageId] = prev
      ? {
          ...meta,
          is_pinned: prev.is_pinned || meta.is_pinned,
          is_deleted: prev.is_deleted || meta.is_deleted,
        }
      : meta
  },
})

transport.setThreadId(threadId.value)

const stream = useStream({
  transport,
  threadId,
})

provideStream(stream)

const messages = useMessages(stream)
const toolCalls = useToolCalls(stream)
const isLoading = stream.isLoading
const activeInterrupt = stream.interrupt

async function selectAndLoadConversation(sessionId: string): Promise<void> {
  // 先填充适配器缓存，再切换 threadId 触发 useStream 的 getState hydration。
  await transport.loadConversationHistory(sessionId)
  if (threadId.value === sessionId) {
    // 加载失败后的重试需要让 useStream 重新触发一次状态读取。
    const refreshId = `refresh-${crypto.randomUUID()}`
    transport.setThreadId(refreshId)
    threadId.value = refreshId
    await nextTick()
  }
  transport.setThreadId(sessionId)
  threadId.value = sessionId
  conversationLoadError.value = null
  persistConversations()
  await nextTick()
  await stream.hydrationPromise.value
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
    if (options?.reloadActiveMessages) {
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
  if (isLoading.value || isLoadingConversations.value) return
  await refreshServerConversations({ reloadActiveMessages: true })
}

async function initializeConversations(): Promise<void> {
  try {
    const validSession = await validateSession()
    if (!validSession || !token.value) return

    const serverSessions = await transport.listConversations()
    conversations.value = mergeServerAndDraftConversations(serverSessions)

    if (conversations.value.length === 0) {
      // 新用户尚无落库会话，首条提问发送时再创建数据库记录。
      const fresh = createConversationItem(1)
      conversations.value = [fresh]
      transport.setThreadId(fresh.id)
      threadId.value = fresh.id
      persistConversations()
      return
    }

    const savedId = loadSavedActiveConversationId()
    const selected = conversations.value.find((item) => item.id === savedId) ?? conversations.value[0]
    try {
      await selectAndLoadConversation(selected.id)
    } catch (error) {
      conversationLoadError.value = error instanceof Error ? error.message : String(error)
      // 保留服务端会话列表和选中项，用户之后可以再次点击重试。
      transport.setThreadId(selected.id)
      threadId.value = selected.id
    }
  } catch (error) {
    conversationLoadError.value = error instanceof Error ? error.message : String(error)
    const fresh = createConversationItem(1)
    conversations.value = [fresh]
    transport.setThreadId(fresh.id)
    threadId.value = fresh.id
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
    thread_id: uid ? `${uid}:${threadId.value}` : threadId.value,
    session_seq: 0,
    price: null,
    usage: null,
    cache_hit: null,
    is_pinned: false,
    is_deleted: false,
    created_at: new Date().toISOString(),
  }
}

const chatStats = computed(() => {
  let activeCount = 0
  let pinnedCount = 0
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
    if (meta.is_pinned) pinnedCount += 1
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
    pinnedCount,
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
    if (onlyPinned.value && !meta.is_pinned) return false
    return true
  }),
)

const statusBadgeText = computed(() => {
  if (activeError.value) return '请求异常'
  if (isLoadingConversations.value) return '正在加载会话'
  if (activeInterrupt.value && !isLoading.value) return '等待人工审批'
  if (hasRunningTool.value) return '正在调用工具'
  if (isLoading.value) return '流式响应中'
  return '就绪'
})

const statusBadgeClass = computed(() => {
  if (activeError.value) return 'badge-error'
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
  if (!text || isLoading.value || isLoadingConversations.value) return

  if (!customPrompt) {
    questionInput.value = ''
  }

  const currentConv = conversations.value.find((c) => c.id === threadId.value)
  if (currentConv) {
    currentConv.isDraft = false
    if (currentConv.title.startsWith('新对话')) {
      currentConv.title = text.length > 22 ? `${text.slice(0, 22)}…` : text
    }
    persistConversations()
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

async function handleStop(): Promise<void> {
  transport.abortActiveRun()
  await stream.stop()
}

async function handleRespond(decision: 'approve' | 'reject'): Promise<void> {
  if (isLoading.value) return
  await stream.respond(decision)
}

async function handleSelectConversation(id: string): Promise<void> {
  if (isLoading.value || isLoadingConversations.value) return
  if (id === threadId.value && !conversationLoadError.value) return
  onlyPinned.value = false
  showDeleted.value = false

  const target = conversations.value.find((item) => item.id === id)
  if (target?.isDraft) {
    transport.setThreadId(id)
    threadId.value = id
    conversationLoadError.value = null
    persistConversations()
    return
  }

  isLoadingConversations.value = true
  conversationLoadError.value = null
  try {
    await selectAndLoadConversation(id)
  } catch (error) {
    conversationLoadError.value = error instanceof Error ? error.message : String(error)
  } finally {
    isLoadingConversations.value = false
  }
}

function handleCreateConversation(): void {
  if (isLoading.value || isLoadingConversations.value) return
  const next = createConversationItem(conversations.value.length + 1)
  conversations.value.unshift(next)
  transport.setThreadId(next.id)
  threadId.value = next.id
  conversationLoadError.value = null
  persistConversations()
}

function handleRemoveConversation(id: string): void {
  if (isLoading.value || isLoadingConversations.value) return
  transport.resetConversation(id)
  delete rawEventsByThread.value[id]
  delete runSummaryByThread.value[id]

  const remaining = conversations.value.filter((c) => c.id !== id)
  if (remaining.length === 0) {
    const fresh = createConversationItem(1)
    conversations.value = [fresh]
    transport.setThreadId(fresh.id)
    threadId.value = fresh.id
  } else {
    conversations.value = remaining
    if (threadId.value === id) {
      void handleSelectConversation(remaining[0].id)
    }
  }
  persistConversations()
}

function handleClearCurrentChat(): void {
  if (isLoading.value || isLoadingConversations.value) return
  transport.resetConversation(threadId.value)
  rawEventsByThread.value[threadId.value] = []
  delete runSummaryByThread.value[threadId.value]
  const current = threadId.value
  threadId.value = ''
  void nextTick(() => {
    transport.setThreadId(current)
    threadId.value = current
  })
}

function handleClearLogs(): void {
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
  await transport.close()
  logout(detail || '登录已过期或 Token 无效，请重新登录')
}

async function handleLogout(): Promise<void> {
  transport.abortActiveRun()
  await transport.close()
  logout()
}

const formattedExpiry = computed(() => {
  const exp = session.value?.expiresAt
  if (!exp) return '未知'
  return new Date(exp).toLocaleString('zh-CN', { hour12: false })
})

function handleTogglePin(messageId: string): void {
  const msg = displayMessages.value.find((m) => m.id === messageId)
  const role = msg?.getType() === 'human' ? 0 : 1
  const existing = getResolvedMeta(messageId, role)
  messageMetaById.value[messageId] = {
    ...existing,
    is_pinned: !existing.is_pinned,
  }
}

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

        <span class="session-pill" :title="`会话唯一标识 (streamid): ${threadId}`">
          会话 {{ threadId?.slice(0, 8) }}
        </span>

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
          :disabled="isLoading || isLoadingConversations"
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
        :disabled="isLoading || isLoadingConversations"
        :loading="isLoadingConversations"
        :error="conversationLoadError"
        @select="handleSelectConversation"
        @create="handleCreateConversation"
        @remove="handleRemoveConversation"
        @refresh="handleRefreshConversations"
      />

      <section class="chat-pane">
        <div v-if="displayMessages.length > 0" class="chat-subbar">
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
              type="button"
              class="filter-pill"
              :class="{ active: onlyPinned }"
              @click="onlyPinned = !onlyPinned"
            >
              <Pin :size="12" />
              <span>只看置顶 ({{ chatStats.pinnedCount }})</span>
            </button>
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
          <div v-if="isLoadingConversations && displayMessages.length === 0" class="empty-state">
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
              当前筛选条件下暂无消息（可取消“只看置顶”或开启“显示已删除”查看）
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
              @toggle-pin="handleTogglePin"
              @toggle-delete="handleToggleDelete"
            />

            <!-- When waiting before first AI chunk arrives -->
            <div
              v-if="isLoading && messages.length > 0 && messages[messages.length - 1].getType() === 'human'"
              class="pending-ai-row"
            >
              <span class="pending-spinner" />
              <span>已连接 SSE，等待模型首包输出...</span>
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
          <span>请求失败：{{ activeError }}（请确认 FastAPI 已在 <code>127.0.0.1:8000</code> 启动）</span>
        </div>

        <footer class="composer-wrap">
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
                @click="handleStop"
              >
                <Square :size="14" />
                <span>停止</span>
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
  gap: 8px;
  font-size: 13px;
  color: var(--text-muted);
  padding: 8px 12px;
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
  margin: 0 24px 10px;
  padding: 10px 14px;
  border-radius: 10px;
  background: var(--danger-soft);
  border: 1px solid #fecaca;
  color: var(--danger);
  font-size: 13px;
  display: flex;
  align-items: center;
  gap: 8px;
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
