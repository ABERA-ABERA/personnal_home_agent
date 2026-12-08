<script setup lang="ts">
import { computed, ref } from 'vue'
import type { AssembledToolCall } from '@langchain/vue'
import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Loader2,
  Wrench,
} from 'lucide-vue-next'

const props = defineProps<{
  toolCall: AssembledToolCall
}>()

const expanded = ref(false)

const durationMs = computed(() => {
  const out = props.toolCall.output
  if (out && typeof out === 'object' && 'duration_ms' in out) {
    const val = (out as { duration_ms?: unknown }).duration_ms
    return typeof val === 'number' ? val : null
  }
  return null
})

const statusLabel = computed(() => {
  switch (props.toolCall.status) {
    case 'running':
      return '执行中...'
    case 'finished':
      return '已完成'
    case 'error':
      return '调用失败'
    default:
      return props.toolCall.status
  }
})

const formattedPayload = computed(() => {
  return JSON.stringify(
    {
      id: props.toolCall.callId,
      name: props.toolCall.name,
      status: props.toolCall.status,
      input: props.toolCall.input,
      output: props.toolCall.output,
      ...(props.toolCall.error ? { error: props.toolCall.error } : {}),
    },
    null,
    2,
  )
})
</script>

<template>
  <div class="tool-card" :class="`status-${toolCall.status}`">
    <button type="button" class="tool-card-header" @click="expanded = !expanded">
      <div class="tool-card-left">
        <span class="tool-icon-wrap">
          <Loader2 v-if="toolCall.status === 'running'" :size="14" class="spin" />
          <CheckCircle2 v-else-if="toolCall.status === 'finished'" :size="14" />
          <AlertCircle v-else :size="14" />
        </span>
        <Wrench :size="13" class="tool-wrench" />
        <span class="tool-name">{{ toolCall.name }}</span>
        <span class="tool-status-badge">{{ statusLabel }}</span>
      </div>

      <div class="tool-card-right">
        <span v-if="durationMs !== null" class="tool-duration">
          <Clock :size="12" />
          {{ durationMs }} ms
        </span>
        <span class="tool-id" :title="toolCall.callId">
          {{ toolCall.callId.slice(0, 14) }}{{ toolCall.callId.length > 14 ? '…' : '' }}
        </span>
        <ChevronDown v-if="expanded" :size="15" class="chevron" />
        <ChevronRight v-else :size="15" class="chevron" />
      </div>
    </button>

    <div v-if="expanded" class="tool-card-body">
      <div class="tool-section-label">LangChain AssembledToolCall Payload</div>
      <pre class="tool-json">{{ formattedPayload }}</pre>
    </div>
  </div>
</template>

<style scoped>
.tool-card {
  border: 1px solid var(--border-subtle);
  border-radius: 10px;
  background: #f8fafc;
  overflow: hidden;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.tool-card.status-running {
  border-color: #93c5fd;
  background: #eff6ff;
}

.tool-card.status-finished {
  border-color: #bbf7d0;
  background: #f0fdf4;
}

.tool-card.status-error {
  border-color: #fecaca;
  background: #fef2f2;
}

.tool-card-header {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 9px 12px;
  background: transparent;
  border: none;
  cursor: pointer;
  text-align: left;
  color: var(--text-primary);
}

.tool-card-header:hover {
  background: rgba(15, 23, 42, 0.03);
}

.tool-card-left {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}

.tool-icon-wrap {
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.status-running .tool-icon-wrap {
  color: var(--brand-primary);
}

.status-finished .tool-icon-wrap {
  color: var(--success);
}

.status-error .tool-icon-wrap {
  color: var(--danger);
}

.tool-wrench {
  color: var(--text-muted);
  flex-shrink: 0;
}

.tool-name {
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-primary);
}

.tool-status-badge {
  font-size: 11px;
  font-weight: 500;
  padding: 2px 7px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.85);
  border: 1px solid rgba(15, 23, 42, 0.08);
  color: var(--text-secondary);
}

.tool-card-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.tool-duration {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--success);
  font-weight: 600;
}

.tool-id {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-muted);
}

.chevron {
  color: var(--text-muted);
}

.tool-card-body {
  border-top: 1px solid rgba(15, 23, 42, 0.08);
  padding: 10px 12px;
  background: #ffffff;
}

.tool-section-label {
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
  margin-bottom: 6px;
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.tool-json {
  margin: 0;
  padding: 10px;
  border-radius: 8px;
  background: #0f172a;
  color: #e2e8f0;
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.5;
  overflow-x: auto;
}
</style>
