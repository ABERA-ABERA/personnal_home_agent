<script setup lang="ts">
import { computed, ref } from 'vue'
import type { BaseMessage } from '@langchain/core/messages'
import type { AssembledToolCall } from '@langchain/vue'
import { Activity, Code2, Layers, Trash2 } from 'lucide-vue-next'
import type { RawSseLogItem, StreamRunSummary } from '../types/stream'

const props = defineProps<{
  rawEvents: RawSseLogItem[]
  runSummary: StreamRunSummary | null
  messages: BaseMessage[]
  toolCalls: AssembledToolCall[]
  interrupt?: { id?: string; value?: unknown }
  isLoading: boolean
  threadId: string | null
}>()

const emit = defineEmits<{
  clearLogs: []
}>()

const activeTab = ref<'sse' | 'langchain'>('sse')
const mergeTextDeltas = ref(false)

interface DisplayLogItem {
  id: string
  seqLabel: string
  event: RawSseLogItem['event']
  elapsedMs: number
  mergedCount: number
  dataPreview: string
}

function safeJsonStringify(value: unknown, space?: number): string {
  return JSON.stringify(
    value,
    (key, val) => {
      if (
        typeof val === 'string' &&
        (key === 'base64' || key === 'data' || val.startsWith('data:image/')) &&
        val.length > 160
      ) {
        return `[image data omitted: ${val.length} chars]`
      }
      return val
    },
    space,
  )
}

const runModeLabel = computed(() => {
  const summary = props.runSummary
  if (!summary) return ''
  if (summary.mode === 'approval_resume') return '审批恢复 SSE'
  return summary.isReconnect ? '游标自动续传' : 'MQ 队列 SSE'
})

function formatKeepaliveTime(ts: number | null): string {
  if (!ts) return ''
  return `最近心跳：${new Date(ts).toLocaleTimeString('zh-CN', { hour12: false })}`
}

const displayEvents = computed<DisplayLogItem[]>(() => {
  if (!mergeTextDeltas.value) {
    return props.rawEvents.map((item) => ({
      id: item.id,
      seqLabel: `#${item.seq}`,
      event: item.event,
      elapsedMs: item.elapsedMs,
      mergedCount: 1,
      dataPreview: safeJsonStringify(item.data),
    }))
  }

  const grouped: DisplayLogItem[] = []
  for (const item of props.rawEvents) {
    const prev = grouped[grouped.length - 1]
    if (
      item.event === 'text_delta' &&
      prev &&
      prev.event === 'text_delta'
    ) {
      const prevObj = JSON.parse(prev.dataPreview) as { delta?: string }
      const currDelta =
        typeof item.data === 'object' &&
        item.data !== null &&
        'delta' in item.data &&
        typeof (item.data as { delta?: unknown }).delta === 'string'
          ? (item.data as { delta: string }).delta
          : ''
      prev.mergedCount += 1
      prev.elapsedMs = item.elapsedMs
      prev.dataPreview = safeJsonStringify({
        delta: `${prevObj.delta ?? ''}${currDelta}`,
      })
      continue
    }

    grouped.push({
      id: item.id,
      seqLabel: `#${item.seq}`,
      event: item.event,
      elapsedMs: item.elapsedMs,
      mergedCount: 1,
      dataPreview: safeJsonStringify(item.data),
    })
  }
  return grouped
})

const langchainStateSnapshot = computed(() => {
  return safeJsonStringify(
    {
      threadId: props.threadId,
      isLoading: props.isLoading,
      messagesCount: props.messages.length,
      messages: props.messages.map((msg) => ({
        id: msg.id,
        class: msg.constructor?.name ?? msg.getType(),
        type: msg.getType(),
        content: msg.content,
        ...('usage_metadata' in msg && msg.usage_metadata
          ? { usage_metadata: msg.usage_metadata }
          : {}),
        ...(msg.additional_kwargs?.conversation_message
          ? { conversation_message: msg.additional_kwargs.conversation_message }
          : {}),
        ...('tool_calls' in msg && Array.isArray(msg.tool_calls) && msg.tool_calls.length > 0
          ? { tool_calls: msg.tool_calls }
          : {}),
      })),
      toolCallsCount: props.toolCalls.length,
      toolCalls: props.toolCalls.map((tc) => ({
        callId: tc.callId,
        name: tc.name,
        status: tc.status,
        input: tc.input,
        output: tc.output,
      })),
      interrupt: props.interrupt ?? null,
    },
    2,
  )
})
</script>

<template>
  <aside class="inspector-panel">
    <div class="inspector-header">
      <div class="inspector-tabs">
        <button
          type="button"
          class="tab-btn"
          :class="{ active: activeTab === 'sse' }"
          @click="activeTab = 'sse'"
        >
          <Activity :size="14" />
          <span>原始 SSE 流</span>
          <span class="tab-count">{{ rawEvents.length }}</span>
        </button>
        <button
          type="button"
          class="tab-btn"
          :class="{ active: activeTab === 'langchain' }"
          @click="activeTab = 'langchain'"
        >
          <Layers :size="14" />
          <span>LangChain UI 状态</span>
          <span class="tab-count">{{ messages.length }}</span>
        </button>
      </div>

      <button
        v-if="activeTab === 'sse' && rawEvents.length > 0"
        type="button"
        class="icon-btn"
        title="清空 SSE 日志"
        @click="emit('clearLogs')"
      >
        <Trash2 :size="14" />
      </button>
    </div>

    <div v-if="runSummary" class="run-summary-card">
      <div class="summary-row">
        <span class="summary-label">请求地址</span>
        <code class="summary-url">{{ runSummary.requestUrl }}</code>
      </div>
      <div class="summary-row">
        <span class="summary-label">Authorization 请求头</span>
        <code class="summary-auth" :class="{ missing: !runSummary.authHeader }">
          {{ runSummary.authHeader || '未携带 Token' }}
        </code>
      </div>
      <div v-if="runSummary.lastEventId" class="summary-row">
        <span class="summary-label">SSE 游标 (Last-Event-ID)</span>
        <code class="summary-url">{{ runSummary.lastEventId }}</code>
      </div>
      <div class="summary-metrics">
        <span class="metric-pill mode-pill">{{ runModeLabel }}</span>
        <span class="metric-pill" :class="`state-${runSummary.status}`">
          {{ runSummary.status }}
        </span>
        <span v-if="runSummary.reconnectAttempt" class="metric-text keepalive-text">
          自动重连 {{ runSummary.reconnectAttempt }} 次
        </span>
        <span v-if="runSummary.httpStatus" class="metric-pill http-err-pill">
          HTTP {{ runSummary.httpStatus }}
        </span>
        <span class="metric-text">事件 {{ runSummary.eventCount }}</span>
        <span
          v-if="runSummary.keepaliveCount > 0"
          class="metric-text keepalive-text"
          :title="formatKeepaliveTime(runSummary.lastKeepaliveAt)"
        >
          保活心跳 {{ runSummary.keepaliveCount }}
        </span>
        <span class="metric-text">文本块 {{ runSummary.textChunkCount }}</span>
        <span v-if="runSummary.imageCount > 0" class="metric-text">图片 {{ runSummary.imageCount }}</span>
        <span class="metric-text">工具 {{ runSummary.toolCallCount }}</span>
      </div>
    </div>

    <div v-if="activeTab === 'sse'" class="inspector-toolbar">
      <label class="checkbox-label">
        <input v-model="mergeTextDeltas" type="checkbox" />
        <span>合并连续 <code>text_delta</code> 分片便于阅读</span>
      </label>
    </div>

    <div v-if="activeTab === 'sse'" class="inspector-scroll">
      <div v-if="displayEvents.length === 0" class="empty-inspector">
        <Code2 :size="24" />
        <p>发送一条消息后，这里会实时打印 FastAPI <code>/chat/stream</code> 返回的每一帧 SSE 事件（<code>text_delta</code>、<code>content_block</code>、<code>tool_start</code>、<code>tool_end</code>、<code>done</code>）。</p>
      </div>

      <div v-else class="event-list">
        <div
          v-for="item in displayEvents"
          :key="item.id"
          class="event-item"
          :class="`evt-${item.event}`"
        >
          <div class="event-item-top">
            <div class="event-badges">
              <span class="event-seq">{{ item.seqLabel }}</span>
              <span class="event-type-badge">{{ item.event }}</span>
              <span v-if="item.mergedCount > 1" class="merged-badge">
                ×{{ item.mergedCount }}
              </span>
            </div>
            <span class="event-time">+{{ item.elapsedMs }}ms</span>
          </div>
          <pre class="event-data">{{ item.dataPreview }}</pre>
        </div>
      </div>
    </div>

    <div v-else class="inspector-scroll">
      <pre class="langchain-json">{{ langchainStateSnapshot }}</pre>
    </div>
  </aside>
</template>

<style scoped>
.inspector-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: #0f172a;
  color: #e2e8f0;
  border-left: 1px solid #1e293b;
  min-width: 0;
}

.inspector-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 12px;
  border-bottom: 1px solid #1e293b;
  gap: 8px;
}

.inspector-tabs {
  display: flex;
  gap: 6px;
}

.tab-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid transparent;
  background: transparent;
  color: #94a3b8;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.tab-btn:hover {
  color: #f8fafc;
  background: #1e293b;
}

.tab-btn.active {
  color: #f8fafc;
  background: #1e293b;
  border-color: #334155;
}

.tab-count {
  font-family: var(--font-mono);
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 999px;
  background: #334155;
  color: #e2e8f0;
}

.icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 7px;
  border: 1px solid #334155;
  background: #1e293b;
  color: #94a3b8;
  cursor: pointer;
}

.icon-btn:hover {
  color: #f8fafc;
  border-color: #475569;
}

.run-summary-card {
  margin: 10px 12px 0;
  padding: 10px 12px;
  border-radius: 10px;
  background: #1e293b;
  border: 1px solid #334155;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.summary-row {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.summary-label {
  font-size: 10.5px;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: #94a3b8;
}

.summary-url {
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: #93c5fd;
  word-break: break-all;
}

.summary-auth {
  font-family: var(--font-mono);
  font-size: 11px;
  color: #86efac;
  word-break: break-all;
}

.summary-auth.missing {
  color: #fca5a5;
}

.summary-metrics {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 11.5px;
}

.metric-pill {
  font-family: var(--font-mono);
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 999px;
  font-weight: 600;
  background: #334155;
  color: #f8fafc;
}

.metric-pill.state-streaming {
  background: rgba(37, 99, 235, 0.25);
  color: #93c5fd;
}

.metric-pill.state-reconnecting {
  background: rgba(245, 158, 11, 0.25);
  color: #fcd34d;
}

.metric-pill.state-completed {
  background: rgba(22, 163, 74, 0.25);
  color: #86efac;
}

.metric-pill.state-interrupted {
  background: rgba(245, 158, 11, 0.25);
  color: #fcd34d;
}

.metric-pill.state-error {
  background: rgba(220, 38, 38, 0.25);
  color: #fca5a5;
}

.metric-pill.state-aborted {
  background: rgba(148, 163, 184, 0.25);
  color: #cbd5e1;
}

.metric-pill.mode-pill {
  background: rgba(56, 189, 248, 0.16);
  color: #7dd3fc;
}

.metric-pill.http-err-pill {
  background: rgba(239, 68, 68, 0.22);
  color: #fca5a5;
}

.metric-text {
  color: #cbd5e1;
}

.keepalive-text {
  color: #86efac;
}

.inspector-toolbar {
  padding: 9px 12px 6px;
}

.checkbox-label {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  color: #cbd5e1;
  cursor: pointer;
}

.checkbox-label code {
  font-family: var(--font-mono);
  color: #93c5fd;
}

.inspector-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 8px 12px 14px;
}

.empty-inspector {
  margin-top: 48px;
  padding: 0 18px;
  text-align: center;
  color: #94a3b8;
  font-size: 13px;
  line-height: 1.6;
}

.empty-inspector code {
  font-family: var(--font-mono);
  color: #93c5fd;
}

.event-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.event-item {
  padding: 8px 10px;
  border-radius: 8px;
  background: #1e293b;
  border: 1px solid #334155;
}

.event-item.evt-tool_start {
  border-left: 3px solid #f59e0b;
}

.event-item.evt-tool_end {
  border-left: 3px solid #22c55e;
}

.event-item.evt-text_delta {
  border-left: 3px solid #3b82f6;
}

.event-item.evt-content_block {
  border-left: 3px solid #06b6d4;
}

.event-item.evt-done {
  border-left: 3px solid #a855f7;
}

.event-item.evt-interrupted,
.event-item.evt-interrupt {
  border-left: 3px solid #f97316;
}

.event-item.evt-message_meta,
.event-item.evt-usage {
  border-left: 3px solid #10b981;
}

.event-item.evt-error {
  border-left: 3px solid #ef4444;
}

.event-item-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 5px;
}

.event-badges {
  display: flex;
  align-items: center;
  gap: 6px;
}

.event-seq {
  font-family: var(--font-mono);
  font-size: 11px;
  color: #94a3b8;
}

.event-type-badge {
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 4px;
  background: #0f172a;
  color: #e2e8f0;
}

.merged-badge {
  font-family: var(--font-mono);
  font-size: 10.5px;
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(59, 130, 246, 0.2);
  color: #93c5fd;
}

.event-time {
  font-family: var(--font-mono);
  font-size: 11px;
  color: #64748b;
}

.event-data {
  margin: 0;
  font-family: var(--font-mono);
  font-size: 11.5px;
  line-height: 1.45;
  color: #cbd5e1;
  white-space: pre-wrap;
  word-break: break-all;
}

.langchain-json {
  margin: 0;
  padding: 12px;
  border-radius: 10px;
  background: #020617;
  border: 1px solid #1e293b;
  font-family: var(--font-mono);
  font-size: 11.5px;
  line-height: 1.5;
  color: #cbd5e1;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
