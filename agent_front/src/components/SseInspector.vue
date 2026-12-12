<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Activity, Radio, Trash2, X } from 'lucide-vue-next'
import type {
  ChatTransportChannel,
  RawSseLogItem,
  RawWsLogItem,
  StreamRunSummary,
  WsMonitorSummary,
} from '../types/stream'

const props = defineProps<{
  rawEvents: RawSseLogItem[]
  runSummary: StreamRunSummary | null
  wsEvents: RawWsLogItem[]
  wsSummary: WsMonitorSummary | null
  activeChannel: ChatTransportChannel
  isLoading: boolean
}>()

const emit = defineEmits<{
  clearSseLogs: []
  clearWsLogs: []
  close: []
}>()

const activeTab = ref<ChatTransportChannel>(props.activeChannel)
const mergeTextDeltas = ref(false)

watch(
  () => props.activeChannel,
  (next) => {
    activeTab.value = next
  },
)

interface DisplayLogItem {
  id: string
  eventId?: string
  seqLabel: string
  event: RawSseLogItem['event']
  elapsedMs: number
  mergedCount: number
  dataPreview: string
}

interface DisplayWsItem {
  id: string
  seqLabel: string
  direction: RawWsLogItem['direction']
  directionBadge: string
  event: string
  elapsedMs: number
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
      eventId: item.eventId,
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
      prev.eventId = item.eventId ?? prev.eventId
      prev.elapsedMs = item.elapsedMs
      prev.dataPreview = safeJsonStringify({
        delta: `${prevObj.delta ?? ''}${currDelta}`,
      })
      continue
    }

    grouped.push({
      id: item.id,
      eventId: item.eventId,
      seqLabel: `#${item.seq}`,
      event: item.event,
      elapsedMs: item.elapsedMs,
      mergedCount: 1,
      dataPreview: safeJsonStringify(item.data),
    })
  }
  return grouped
})

const displayWsEvents = computed<DisplayWsItem[]>(() =>
  props.wsEvents.map((item) => ({
    id: item.id,
    seqLabel: `#${item.seq}`,
    direction: item.direction,
    directionBadge:
      item.direction === 'send' ? '↑ SEND' : item.direction === 'recv' ? '↓ RECV' : '● STATE',
    event: item.event,
    elapsedMs: item.elapsedMs,
    dataPreview: safeJsonStringify(item.data),
  })),
)
</script>

<template>
  <aside class="monitor-panel">
    <div class="monitor-header">
      <div class="monitor-tabs">
        <button
          type="button"
          class="tab-btn"
          :class="{ active: activeTab === 'sse' }"
          @click="activeTab = 'sse'"
        >
          <Activity :size="13" />
          <span>SSE 监控</span>
          <span class="tab-count">{{ rawEvents.length }}</span>
        </button>
        <button
          type="button"
          class="tab-btn"
          :class="{ active: activeTab === 'ws' }"
          @click="activeTab = 'ws'"
        >
          <Radio :size="13" />
          <span>WebSocket 监控</span>
          <span class="tab-count">{{ wsEvents.length }}</span>
        </button>
      </div>

      <div class="header-actions">
        <button
          v-if="activeTab === 'sse' && rawEvents.length > 0"
          type="button"
          class="icon-btn"
          title="清空 SSE 日志"
          @click="emit('clearSseLogs')"
        >
          <Trash2 :size="13" />
        </button>
        <button
          v-else-if="activeTab === 'ws' && wsEvents.length > 0"
          type="button"
          class="icon-btn"
          title="清空 WebSocket 日志"
          @click="emit('clearWsLogs')"
        >
          <Trash2 :size="13" />
        </button>
        <button
          type="button"
          class="icon-btn"
          title="收起监控面板"
          @click="emit('close')"
        >
          <X :size="14" />
        </button>
      </div>
    </div>

    <!-- SSE Monitor Tab -->
    <template v-if="activeTab === 'sse'">
      <div v-if="runSummary" class="summary-card">
        <div class="summary-metrics">
          <span class="metric-pill mode-pill">{{ runModeLabel }}</span>
          <span class="metric-pill" :class="`state-${runSummary.status}`">
            {{ runSummary.status }}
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
          <span v-if="runSummary.reconnectAttempt" class="metric-text keepalive-text">
            自动重连 {{ runSummary.reconnectAttempt }} 次
          </span>
          <span class="metric-text">文本 {{ runSummary.textChunkCount }}</span>
          <span v-if="runSummary.imageCount > 0" class="metric-text">图片 {{ runSummary.imageCount }}</span>
          <span class="metric-text">工具 {{ runSummary.toolCallCount }}</span>
        </div>

        <div v-if="runSummary.lastEventId" class="cursor-row">
          <span class="cursor-label">游标</span>
          <code class="cursor-val" :title="runSummary.lastEventId">{{ runSummary.lastEventId }}</code>
        </div>
      </div>

      <div class="monitor-toolbar">
        <label class="checkbox-label">
          <input v-model="mergeTextDeltas" type="checkbox" />
          <span>合并连续 <code>text_delta</code> 分片</span>
        </label>
      </div>

      <div class="monitor-scroll">
        <div v-if="displayEvents.length === 0" class="empty-monitor">
          <Activity :size="22" />
          <p>暂无 SSE 实时事件。发送消息后，这里将实时显示文本分片、保活心跳与游标状态。</p>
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
    </template>

    <!-- WebSocket Monitor Tab -->
    <template v-else>
      <div class="summary-card">
        <div class="summary-metrics">
          <span class="metric-pill mode-pill">/ws/chat</span>
          <span class="metric-pill" :class="`state-${wsSummary?.status ?? 'idle'}`">
            {{ wsSummary?.status ?? 'idle' }}
          </span>
          <span v-if="wsSummary?.closeCode" class="metric-pill">
            code {{ wsSummary.closeCode }}
          </span>
          <span class="metric-text">发送 {{ wsSummary?.sentCount ?? 0 }}</span>
          <span class="metric-text">接收 {{ wsSummary?.receivedCount ?? 0 }}</span>
        </div>
        <div v-if="wsSummary?.errorMessage || wsSummary?.closeReason" class="ws-reason">
          {{ wsSummary.errorMessage || wsSummary.closeReason }}
        </div>
      </div>

      <div class="monitor-scroll">
        <div v-if="displayWsEvents.length === 0" class="empty-monitor">
          <Radio :size="22" />
          <p>暂无 WebSocket 帧日志。可在输入框左下角切换为 WebSocket 通道进行测试与观测。</p>
        </div>

        <div v-else class="event-list">
          <div
            v-for="item in displayWsEvents"
            :key="item.id"
            class="event-item"
            :class="`ws-${item.direction}`"
          >
            <div class="event-item-top">
              <div class="event-badges">
                <span class="event-seq">{{ item.seqLabel }}</span>
                <span class="ws-dir-badge" :class="`dir-${item.direction}`">
                  {{ item.directionBadge }}
                </span>
                <span class="event-type-badge">{{ item.event }}</span>
              </div>
              <span class="event-time">+{{ item.elapsedMs }}ms</span>
            </div>
            <pre class="event-data">{{ item.dataPreview }}</pre>
          </div>
        </div>
      </div>
    </template>
  </aside>
</template>

<style scoped>
.monitor-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: var(--bg-sidebar);
  color: var(--text-primary);
  border-left: 1px solid var(--border-subtle);
  min-width: 0;
}

.monitor-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border-subtle);
  background: var(--bg-surface);
}

.monitor-tabs {
  display: flex;
  gap: 4px;
}

.tab-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 9px;
  border-radius: 8px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.tab-btn:hover {
  color: var(--text-primary);
  background: var(--bg-muted);
}

.tab-btn.active {
  color: var(--text-primary);
  background: var(--bg-muted);
  border-color: var(--border-subtle);
  font-weight: 600;
}

.tab-count {
  font-family: var(--font-mono);
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  color: var(--text-muted);
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}

.icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: 7px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
}

.icon-btn:hover {
  background: var(--bg-muted);
  color: var(--text-primary);
}

.summary-card {
  margin: 10px 12px 0;
  padding: 10px 12px;
  border-radius: 11px;
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.summary-metrics {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 11.5px;
}

.metric-pill {
  font-family: var(--font-mono);
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 999px;
  font-weight: 600;
  background: var(--bg-muted);
  color: var(--text-secondary);
}

.metric-pill.mode-pill {
  background: var(--brand-soft);
  color: var(--brand-hover);
}

.metric-pill.state-streaming,
.metric-pill.state-connecting,
.metric-pill.state-open {
  background: #fdf4e3;
  color: #b4690e;
}

.metric-pill.state-reconnecting {
  background: #fdf4e3;
  color: #b4690e;
}

.metric-pill.state-completed,
.metric-pill.state-closed {
  background: var(--success-soft);
  color: var(--success);
}

.metric-pill.state-interrupted {
  background: var(--brand-soft);
  color: var(--brand-hover);
}

.metric-pill.state-error,
.metric-pill.http-err-pill {
  background: var(--danger-soft);
  color: var(--danger);
}

.metric-text {
  font-size: 11.5px;
  color: var(--text-secondary);
}

.keepalive-text {
  color: var(--success);
  font-weight: 500;
}

.cursor-row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding-top: 6px;
  border-top: 1px dashed var(--border-subtle);
}

.cursor-label {
  font-size: 11px;
  color: var(--text-muted);
  flex-shrink: 0;
}

.cursor-val {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ws-reason {
  padding-top: 6px;
  border-top: 1px dashed var(--border-subtle);
  font-size: 11.5px;
  color: var(--danger);
  line-height: 1.45;
}

.monitor-toolbar {
  padding: 8px 12px 4px;
}

.checkbox-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-secondary);
  cursor: pointer;
}

.checkbox-label code {
  font-family: var(--font-mono);
  font-size: 11px;
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  padding: 1px 4px;
  border-radius: 4px;
}

.monitor-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 8px 12px 14px;
}

.empty-monitor {
  padding: 40px 18px;
  text-align: center;
  color: var(--text-muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.empty-monitor p {
  margin: 10px 0 0;
}

.event-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.event-item {
  border-radius: 10px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
  padding: 7px 9px;
}

.event-item.evt-tool_start,
.event-item.evt-tool_end {
  border-left: 3px solid var(--warning);
}

.event-item.evt-done {
  border-left: 3px solid var(--success);
}

.event-item.evt-error {
  border-left: 3px solid var(--danger);
}

.event-item.evt-interrupted,
.event-item.evt-interrupt {
  border-left: 3px solid var(--brand-primary);
}

.event-item.ws-send {
  border-left: 3px solid var(--brand-primary);
}

.event-item.ws-recv {
  border-left: 3px solid var(--success);
}

.event-item.ws-state {
  border-left: 3px solid var(--text-muted);
}

.event-item-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 5px;
}

.event-badges {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}

.event-seq {
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--text-muted);
}

.event-type-badge {
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 600;
  color: var(--text-primary);
}

.ws-dir-badge {
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 5px;
}

.dir-send {
  background: var(--brand-soft);
  color: var(--brand-hover);
}

.dir-recv {
  background: var(--success-soft);
  color: var(--success);
}

.dir-state {
  background: var(--bg-muted);
  color: var(--text-secondary);
}

.merged-badge {
  font-family: var(--font-mono);
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 999px;
  background: var(--brand-soft);
  color: var(--brand-hover);
}

.event-time {
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--text-muted);
  flex-shrink: 0;
}

.event-data {
  margin: 0;
  padding: 6px 8px;
  border-radius: 7px;
  background: var(--code-bg);
  color: #edece6;
  font-family: var(--font-mono);
  font-size: 11px;
  line-height: 1.45;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
