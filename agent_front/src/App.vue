<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { HumanMessage } from '@langchain/core/messages'
import { provideStream, useMessages, useStream, useToolCalls } from '@langchain/vue'
import {
  AlertTriangle,
  PanelRightClose,
  PanelRightOpen,
  RotateCcw,
  Send,
  Sparkles,
  Square,
} from 'lucide-vue-next'
import MessageItem from './components/MessageItem.vue'
import SseInspector from './components/SseInspector.vue'
import ConversationSidebar, { type ConversationItem } from './components/ConversationSidebar.vue'
import { FastApiSseTransport } from './adapters/fastApiSseTransport'
import type { RawSseLogItem, StreamRunSummary } from './types/stream'

const CONVS_STORAGE_KEY = 'agent_front_conversations_v1'
const ACTIVE_CONV_STORAGE_KEY = 'agent_front_active_conv_v1'

function createConversationItem(indexHint = 1): ConversationItem {
  return {
    id: crypto.randomUUID(),
    title: `新对话 ${indexHint}`,
    createdAt: Date.now(),
  }
}

function loadInitialConversations(): { list: ConversationItem[]; activeId: string } {
  try {
    const rawList = localStorage.getItem(CONVS_STORAGE_KEY)
    const parsed = rawList ? (JSON.parse(rawList) as ConversationItem[]) : []
    if (Array.isArray(parsed) && parsed.length > 0) {
      const savedActive = localStorage.getItem(ACTIVE_CONV_STORAGE_KEY)
      const activeId = parsed.some((c) => c.id === savedActive)
        ? (savedActive as string)
        : parsed[0].id
      return { list: parsed, activeId }
    }
  } catch {
    // ignore storage parse error
  }
  const initial = createConversationItem(1)
  return { list: [initial], activeId: initial.id }
}

const initialState = loadInitialConversations()
const conversations = ref<ConversationItem[]>(initialState.list)
const endpointUrl = ref('/chat/stream')
const threadId = ref<string>(initialState.activeId)
const questionInput = ref('')
const showInspector = ref(true)
const rawEventsByThread = ref<Record<string, RawSseLogItem[]>>({})
const runSummaryByThread = ref<Record<string, StreamRunSummary>>({})
const chatScrollRef = ref<HTMLElement | null>(null)

function persistConversations(): void {
  try {
    localStorage.setItem(CONVS_STORAGE_KEY, JSON.stringify(conversations.value))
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
  onRawEvent: (item) => {
    const list = rawEventsByThread.value[item.threadId] ?? []
    list.push(item)
    rawEventsByThread.value[item.threadId] = list
  },
  onRunUpdate: (summary) => {
    runSummaryByThread.value[summary.threadId] = summary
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

const activeError = computed(() => {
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

const statusBadgeText = computed(() => {
  if (activeError.value) return '请求异常'
  if (hasRunningTool.value) return '正在调用工具'
  if (isLoading.value) return '流式响应中'
  return '就绪'
})

const statusBadgeClass = computed(() => {
  if (activeError.value) return 'badge-error'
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
  () => [messages.value, toolCalls.value, isLoading.value],
  () => {
    void scrollToBottom()
  },
  { deep: false },
)

async function handleSend(customPrompt?: string): Promise<void> {
  const text = (customPrompt ?? questionInput.value).trim()
  if (!text || isLoading.value) return

  if (!customPrompt) {
    questionInput.value = ''
  }

  const currentConv = conversations.value.find((c) => c.id === threadId.value)
  if (currentConv && currentConv.title.startsWith('新对话')) {
    currentConv.title = text.length > 22 ? `${text.slice(0, 22)}…` : text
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

function handleSelectConversation(id: string): void {
  if (isLoading.value || id === threadId.value) return
  transport.setThreadId(id)
  threadId.value = id
  persistConversations()
}

function handleCreateConversation(): void {
  if (isLoading.value) return
  const next = createConversationItem(conversations.value.length + 1)
  conversations.value.unshift(next)
  transport.setThreadId(next.id)
  threadId.value = next.id
  persistConversations()
}

function handleRemoveConversation(id: string): void {
  if (isLoading.value) return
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
      transport.setThreadId(remaining[0].id)
      threadId.value = remaining[0].id
    }
  }
  persistConversations()
}

function handleClearCurrentChat(): void {
  if (isLoading.value) return
  transport.resetConversation(threadId.value)
  rawEventsByThread.value[threadId.value] = []
  delete runSummaryByThread.value[threadId.value]
  // Trigger hydrate for the same fixed threadId to clear UI messages while keeping its fixed UUID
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
            :disabled="isLoading"
          />
        </label>

        <span class="session-pill" :title="`会话唯一标识 (streamid): ${threadId}`">
          会话 {{ threadId?.slice(0, 8) }}
        </span>

        <span class="status-badge" :class="statusBadgeClass">
          <span class="status-dot" />
          {{ statusBadgeText }}
        </span>

        <button
          type="button"
          class="header-btn"
          title="清空当前对话展示（保留固定会话 ID）"
          :disabled="isLoading"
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
      </div>
    </header>

    <main class="workspace" :class="{ 'with-inspector': showInspector }">
      <ConversationSidebar
        class="sidebar-pane"
        :conversations="conversations"
        :active-id="threadId"
        :disabled="isLoading"
        @select="handleSelectConversation"
        @create="handleCreateConversation"
        @remove="handleRemoveConversation"
      />

      <section class="chat-pane">
        <div ref="chatScrollRef" class="chat-scroll">
          <div v-if="messages.length === 0" class="empty-state">
            <div class="empty-card">
              <div class="empty-icon">
                <Sparkles :size="22" />
              </div>
              <h2>FastAPI 流式接口 &amp; LangChain UI 适配器</h2>
              <p>
                左侧使用 <code>@langchain/vue</code> 的 <code>useStream</code>、
                <code>useMessages</code> 与 <code>useToolCalls</code> 渲染对话消息与工具调用卡片；
                右侧实时展示 <code>GET /chat/stream</code> 的原始 SSE 事件流。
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
            <MessageItem
              v-for="(msg, idx) in messages"
              :key="msg.id ?? idx"
              :message="msg"
              :tool-calls="toolCalls"
              :is-streaming-last="isLoading && idx === messages.length - 1 && msg.getType() === 'ai'"
            />

            <!-- When waiting before first AI chunk arrives -->
            <div
              v-if="isLoading && messages.length > 0 && messages[messages.length - 1].getType() === 'human'"
              class="pending-ai-row"
            >
              <span class="pending-spinner" />
              <span>已连接 SSE，等待模型首包输出...</span>
            </div>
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
              placeholder="输入问题测试流式接口（Enter 发送，Shift + Enter 换行）..."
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
                :disabled="!questionInput.trim()"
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
  gap: 16px;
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
  gap: 10px;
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
  width: 145px;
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
